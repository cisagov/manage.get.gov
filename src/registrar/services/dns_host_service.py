from collections import Counter
import logging
import random
from typing import List

from django.conf import settings
from registrar.models.dns.dns_account_vendor_dns_account import DnsAccount_VendorDnsAccount
from registrar.models.domain import Domain
from registrar.services.cloudflare_service import CloudflareService, CloudflareDnsSettingsUpdateResponse
from registrar.services.dns_http_client import build_dns_client
from registrar.logging_context import set_dns_log_context
from registrar.models import (
    DnsVendor,
    DnsAccount,
    DnsZone,
    DnsRecord,
    VendorDnsAccount,
    VendorDnsZone,
    DnsAccount_VendorDnsAccount as AccountsJoin,
    DnsZone_VendorDnsZone as ZonesJoin,
)
from registrar.utility.constants import CURRENT_DNS_VENDOR
from django.db import transaction
from registrar.services.utility.dns_helper import get_dns_zone_name_from_account_name, make_dns_account_name
from epplibwrapper.errors import RegistryError

logger = logging.getLogger(__name__)


class DnsHostService:
    """Orchestrates DNS hosting operations for domains by coordinating between
    the registrar database and the external DNS vendor (Cloudflare).

    Handles account and zone provisioning, DNS record creation/updates, and
    keeps vendor data in sync with the local DB models (DnsAccount, DnsZone, DnsRecord).
    """

    def __init__(self, client=None):
        self.client = client or build_dns_client()
        self.dns_vendor_service = CloudflareService(self.client)

    def update_account_dns_settings(self, x_account_id: str) -> CloudflareDnsSettingsUpdateResponse:
        """Ensure required Cloudflare DNS settings are applied for an account."""
        return self.dns_vendor_service.update_account_dns_settings(x_account_id)

    def update_zone_dns_settings(self, x_zone_id: str) -> CloudflareDnsSettingsUpdateResponse:
        """Ensure required Cloudflare DNS settings are applied for a zone."""
        if settings.DNS_NS_SET_RANGE:
            ns_set = random.randint(1, settings.DNS_NS_SET_RANGE)  # nosec
            return self.dns_vendor_service.update_zone_dns_settings(x_zone_id, ns_set=ns_set)
        return self.dns_vendor_service.update_zone_dns_settings(x_zone_id)

    def _find_account_tag_by_pubname(self, items, name):
        """Find an item by name in a list of dictionaries."""
        return next((item.get("account_tag") for item in items if item.get("account_pubname") == name), None)

    def _find_account_json_by_pubname(self, items, name):
        return next((item for item in items if item.get("account_pubname") == name), None)

    def _find_zone_json_by_name(self, items, name):
        return next((item for item in items if item.get("name") == name), None)

    def _find_id_by_name(self, items, name):
        """Find an item by name in a list of dictionaries."""
        return next((item.get("id") for item in items if item.get("name") == name), None)

    def _find_nameservers_by_zone_id(self, items, x_zone_id):
        """Find an item by name in a list of dictionaries."""
        return next((item.get("name_servers") for item in items if item.get("id") == x_zone_id), None)

    def dns_account_setup(self, domain_name: str):
        """
        Ensure a DNS Vendor account exists for this domain and is saved to the database.
        Returns x_account_id.
        """
        with set_dns_log_context(domain_name):
            logger.info(
                "Setting up DNS hosting account for domain %s",
                domain_name,
            )
            account_name = make_dns_account_name(domain_name)
            logger.info(
                "Derived account name %s from domain name %s",
                account_name,
                domain_name,
                extra={"account_name": account_name},
            )

            # Check if account exists in DB
            x_account_id = self._find_existing_account_in_db(account_name)
            if x_account_id:
                logger.info(
                    "Domain %s already has an existing vendor account %s in our database",
                    domain_name,
                    account_name,
                    extra={"account_name": account_name},
                )
                return x_account_id

            # If not in DB, check if account exists in vendor (CF) service
            cf_account_response = self._find_existing_account_in_cf(account_name)
            if cf_account_response:
                logger.info(
                    "Domain %s has an existing account in Cloudflare: %s",
                    domain_name,
                    account_name,
                    extra={"account_name": account_name},
                )
                normalized_account = self._normalize_cf_account_response(cf_account_response)
                return self.create_db_account({"result": normalized_account})

            # Create new vendor account
            logger.info("No existing account found. Creating new account for %s", domain_name)
            return self.create_and_save_account(account_name)

    def _normalize_cf_account_response(self, cf_account_response: dict) -> dict:
        """
        Normalize a Cloudflare account response to the internal structure expected by create_db_account.
        Handles both raw CF responses (with account_tag) and already-normalized data (e.g. mocks).
        """
        if "account_tag" in cf_account_response:
            return {
                "id": cf_account_response["account_tag"],
                "name": cf_account_response["account_pubname"],
                "created_on": cf_account_response["created_on"],
            }
        return cf_account_response

    def dns_zone_setup(self, domain_name, x_account_id):
        """
        Ensure a DNS Vendor zone exists for this domain and is saved to the database.
        """
        with set_dns_log_context(domain_name):
            has_zone = DnsZone.objects.filter(name=domain_name).exists()
            if has_zone:
                logger.info(
                    "Already has an existing zone and nameservers for %s",
                    domain_name,
                )
                return

            zone_data = self._find_existing_zone_in_cf(domain_name, x_account_id)

            if zone_data:
                self.create_db_zone({"result": zone_data}, domain_name)
            else:
                self.create_and_save_zone(domain_name, x_account_id)

            logger.info(
                "Zone setup completed successfully for domain %s",
                domain_name,
            )
            return

    def create_and_save_account(self, account_name) -> str:

        account_data = self.dns_vendor_service.create_cf_account(account_name)
        logger.info(
            "Successfully created account %s at vendor",
            account_name,
            extra={"account_name": account_name},
        )
        x_account_id = account_data["result"]["id"]

        self._configure_new_account_dns_settings(x_account_id, account_name)

        try:
            self.create_db_account(account_data)
            logger.info(
                "Successfully saved account '%s' to database",
                account_name,
                extra={"account_name": account_name},
            )
        except Exception:
            logger.error(
                "Failed to save %s to database",
                account_name,
                extra={"account_name": account_name},
                exc_info=True,
            )
            raise

        return x_account_id

    def delete_account(self, x_account_id) -> str:
        """
        For now, we only delete an account on Cloudflare and handle db DNS data deletion separately.
        Consider refactoring if we scope db DNS data deletion beyond EPP deletion.
        If we do introduce dns db deletion in DnsHostService, consider:
        1. moving db cleanup logic from EPP deletion to Domain model class method.
        2. changing params from account to domain/zone.
        3. adding/modifying tests to verify DnsHostService deletes DNS data in db.
        """
        account_data = self.dns_vendor_service.delete_cf_account(x_account_id)
        x_account_id = account_data["result"]["id"]
        return x_account_id

    def _configure_new_account_dns_settings(self, x_account_id: str, account_name: str):
        """Apply required DNS settings to a newly created account.

        Sets zone_mode to dns_only and nameservers type to custom.tenant.
        Must be called after account creation and before zone creation.
        """
        self.update_account_dns_settings(x_account_id)

    def get_all_accounts(self) -> List[dict]:
        """Calls the vendor service's list accounts method"""
        per_page_max = 50
        return self.dns_vendor_service.get_tenant_accounts(per_page_max)

    def get_all_zones(self) -> List[dict]:
        """Calls the vendor service's list zones method"""
        per_page_max = 50
        return self.dns_vendor_service.get_all_zones(per_page_max)

    def create_and_save_zone(self, domain_name, x_account_id):
        # Create zone in vendor service
        zone_data = self.dns_vendor_service.create_cf_zone(domain_name, x_account_id)
        zone_name = zone_data["result"].get("name")
        logger.info(
            "Successfully created zone %s",
            zone_name,
            extra={"zone_name": zone_name, "x_account_id": x_account_id},
        )
        x_zone_id = zone_data["result"]["id"]

        # Update zone to use and assign custom nameservers
        self._configure_new_zone_dns_settings(x_zone_id, zone_name)
        # Get updated zone data with custom nameservers
        zone_data = self.dns_vendor_service.get_zone_by_id(x_zone_id)

        # Create and save zone in registrar db
        self.create_db_zone(zone_data, domain_name)
        logger.info("Successfully saved zone '%s' to database", domain_name)

        return zone_data

    def _configure_new_zone_dns_settings(self, x_zone_id: str, zone_name: str):
        """Apply required DNS settings to a newly created zone.

        Sets nameservers type to custom.tenant and assigns nameserver set to zone.
        """
        self.update_zone_dns_settings(x_zone_id)

    def create_dns_record(self, x_zone_id, form_record_data) -> "DnsRecord | None":
        """Calls create method of vendor service to create a DNS record.

        Returns the newly created DnsRecord instance, or None if the lookup fails.
        """
        # Create record in vendor service
        vendor_record_data = self.dns_vendor_service.create_dns_record(x_zone_id, form_record_data)
        x_record_id = vendor_record_data["result"].get("id")

        # Create and save dns record in registrar db
        try:
            DnsRecord.create_from_vendor_data(x_zone_id, vendor_record_data)
        except Exception:
            logger.error(
                "Failed to save record %s in database.",
                form_record_data,
                extra={"form_record_data": form_record_data, "x_zone_id": x_zone_id, "x_record_id": x_record_id},
                exc_info=True,
            )
            raise

        return DnsRecord.get_by_x_record_id(x_record_id) if x_record_id else None

    def update_dns_record(self, x_zone_id: str, dns_record: DnsRecord, form_record_data: dict) -> DnsRecord:
        """Update the DNSRecord via the vendor service.

        Returns the updated DnsRecord.
        Raises ValueError if the record or its vendor id cannot be resolved.
        """

        x_record_id = dns_record.get_active_x_record_id()
        if not x_record_id:
            raise ValueError("This DNS record is missing an external record id and cannot be updated.")

        self.update_and_save_dns_record(x_zone_id, x_record_id, form_record_data)
        return dns_record

    def update_and_save_dns_record(self, x_zone_id, x_record_id, form_record_data) -> dict:
        """Push updated record data to the vendor and persist the changes in the local database."""
        # Update record in vendor service

        vendor_record_data = self.dns_vendor_service.update_dns_record(x_zone_id, x_record_id, form_record_data)

        # Update and save dns record in registrar db
        try:
            DnsRecord.update_from_vendor_data(x_zone_id, x_record_id, vendor_record_data)
        except Exception:
            logger.error(
                "Failed to save record %s in database.",
                form_record_data,
                extra={"form_record_data": form_record_data, "x_zone_id": x_zone_id, "x_record_id": x_record_id},
                exc_info=True,
            )
            raise
        return vendor_record_data

    def delete_dns_record(self, x_zone_id: str, dns_record: DnsRecord) -> str:
        """Delete the DnsRecord via the vendor service.

        Returns the deleted DnsRecord's vendor id.
        Raises ValueError if the record or its vendor id cannot be resolved.
        """
        x_record_id = dns_record.get_active_x_record_id()
        if not x_record_id:
            raise ValueError("This DNS record is missing an external record id and cannot be deleted.")

        with transaction.atomic():
            DnsRecord.delete_by_record(dns_record=dns_record)
            self.dns_vendor_service.delete_dns_record(x_zone_id, x_record_id)

        return x_record_id

    def get_records_for_zone(self, x_zone_id) -> List[dict]:
        """Calls the vendor service's list zone records method"""
        return self.dns_vendor_service.get_zone_records(x_zone_id)

    def _find_existing_account_in_cf(self, account_name) -> dict | None:
        return self.dns_vendor_service.get_account_by_name(account_name)

    def _find_existing_account_in_db(self, account_name) -> str | None:
        try:
            dns_account = DnsAccount.objects.get(name=account_name)
        except DnsAccount.DoesNotExist:
            logger.debug(
                "No db account found by name %s",
                account_name,
                extra={"account_name": account_name},
            )
            return None

        return dns_account.get_active_x_account_id()

    def _find_existing_zone_in_cf(self, zone_name, x_account_id) -> dict | None:
        """Finds zone within an account by zone (domain) name"""
        all_zones_data = self.dns_vendor_service.get_account_zones(x_account_id)
        zones = all_zones_data["result"]
        zone_data = self._find_zone_json_by_name(zones, zone_name)

        return zone_data

    def get_x_zone_id_if_zone_exists(self, domain_name) -> str | None:
        with set_dns_log_context(domain_name):
            try:
                zone = DnsZone.objects.get(name=domain_name)
            except DnsZone.DoesNotExist:
                logger.debug(
                    "Zone for domain %s does not exist",
                    domain_name,
                )
                return None

        x_zone_id = zone.get_active_x_zone_id()

        return x_zone_id

    def get_nameservers_from_zone(self, domain_name) -> list[str] | None:
        with set_dns_log_context(domain_name):
            try:
                zone = DnsZone.objects.get(name=domain_name)
            except DnsZone.DoesNotExist:
                logger.debug(
                    "Zone for domain %s does not exist",
                    domain_name,
                )
                raise
            return zone.nameservers or []

    def register_nameservers(self, domain_name, nameservers):
        with set_dns_log_context(domain_name):
            domain = Domain.objects.get(name=domain_name)
            nameserver_tups = [tuple([n]) for n in nameservers]

            try:
                logger.info(
                    "Attempting to register nameservers for domain %s",
                    domain_name,
                    extra={"nameservers": nameservers},
                )
                domain.nameservers = nameserver_tups  # calls EPP service to post nameservers to registry
            except RegistryError as e:
                logger.error(
                    "Registry Error: an error occurred when registering nameservers for %s",
                    domain_name,
                    extra={"nameservers": nameservers, "exc_class": type(e).__name__},
                )
                raise

    def create_db_account(self, vendor_account_data):
        """
        Create a DNS vendor account in the database.

        Expected input structure:

            vendor_account_data: dict
                {
                    "result": {
                        "id": str,              # Vendor account identifier (e.g Cloudflare: account_tag)
                        "name": str,            # Account name (Cloudflare: account_pubname)
                        "created_on": str,      # timestamp from vendor
                        # Optional / additional vendor fields may be present...
                    }
                }

        Notes:
        - The structure must match the normalized internal format used by DnsHostService.
        - This function assumes the vendor response has already been normalized
        (e.g. account_tag = id, account_pubname = name).
        - Raises if required keys are missing.
        """

        result = vendor_account_data["result"]
        x_account_id = result["id"]
        dns_vendor = DnsVendor.objects.get(name=CURRENT_DNS_VENDOR)

        try:
            with transaction.atomic():
                vendor_acc = VendorDnsAccount.objects.create(
                    x_account_id=x_account_id,
                    dns_vendor=dns_vendor,
                    x_created_at=result["created_on"],
                    x_updated_at=result["created_on"],
                )

                dns_acc = DnsAccount.objects.create(name=result["name"])

                AccountsJoin.objects.create(
                    dns_account=dns_acc,
                    vendor_dns_account=vendor_acc,
                )
                return x_account_id

        except Exception:
            logger.error(
                "Failed to create and save account to database.",
                extra={"x_account_id": x_account_id},
                exc_info=True,
            )
            raise

    def create_db_zone(self, vendor_zone_data, domain_name):
        zone_data = vendor_zone_data["result"]
        x_zone_id = zone_data["id"]
        zone_name = zone_data["name"]
        zone_account_name = zone_data["account"]["name"]
        nameservers = zone_data["vanity_name_servers"] or zone_data["name_servers"]

        try:
            with transaction.atomic():
                vendor_dns_zone = VendorDnsZone.objects.create(
                    x_zone_id=x_zone_id,
                    x_created_at=zone_data["created_on"],
                    x_updated_at=zone_data["created_on"],
                )

                dns_account = DnsAccount.objects.get(name=zone_account_name)
                dns_domain = Domain.objects.get(name=domain_name)

                dns_zone = DnsZone.objects.create(
                    dns_account=dns_account,
                    domain=dns_domain,
                    name=zone_name,
                    nameservers=nameservers,
                    zone_mode=DnsZone.ZoneModes.DNS_ONLY,
                )

                ZonesJoin.objects.create(dns_zone=dns_zone, vendor_dns_zone=vendor_dns_zone)
        except Exception:
            logger.error(
                "Failed to create and save zone for domain %s to database.",
                domain_name,
                exc_info=True,
            )
            raise

    def enroll_domain(self, domain: Domain):
        """
        Enroll a domain in DNS hosting.

        This will:
        1. Ensure a vendor account exists
        2. Ensure a zone exists
        3. Register nameservers with the registry
        4. Mark the domain as enrolled (only if all above succeed)

        The enrollment flag is only set if the entire operation succeeds.
        """
        domain_name = domain.name
        with set_dns_log_context(domain_name):
            if domain.is_enrolled_in_dns_hosting:
                logger.info("Domain %s already enrolled in DNS hosting.", domain_name)
                return

            try:
                with transaction.atomic():
                    # Save Account
                    x_account_id = self.dns_account_setup(domain_name)

                    # Save Zone
                    self.dns_zone_setup(domain_name, x_account_id)

                    # Fetch nameservers from DB zone
                    nameservers = self.get_nameservers_from_zone(domain_name)
                    if not nameservers:
                        raise RuntimeError("Zone exists but nameservers not found")

                    # Register nameservers with registry
                    if not settings.IS_LOCAL:
                        self.register_nameservers(domain_name, nameservers)

                    # Mark domain as enrolled
                    domain.is_enrolled_in_dns_hosting = True
                    domain.ready()
                    domain.save()

            except Exception:
                logger.exception(
                    "DNS enrollment failed for %s",
                    domain_name,
                )
                # Domain remains unenrolled because transaction rolls back
                raise
            logger.info(
                "Successfully enrolled %s in DNS hosting",
                domain_name,
            )

    def compare_vendor_and_db_accounts(self):
        # get all the CF accounts and convert data to tuples (name, id). Used for sync status report.
        all_vendor_accounts = self.get_all_accounts()

        # Accounts with no name can't be matched to a DB account or domain, and break the sorting below
        unnamed_account_tags = [a["account_tag"] for a in all_vendor_accounts if not a.get("account_pubname")]
        if unnamed_account_tags:
            logger.warning(
                "Skipping %s Cloudflare account(s) with no name: %s", len(unnamed_account_tags), unnamed_account_tags
            )

        vendor_accounts = [a for a in all_vendor_accounts if a.get("account_pubname")]
        vendor_accounts_data = [(a["account_pubname"], a["account_tag"]) for a in vendor_accounts]

        duplicate_account_names = self._get_duplicate_account_names(vendor_accounts)

        # Get all the db DNS accounts (name and x_account_id)
        # Only get db accounts for the current active vendor
        db_accounts_data = list(
            DnsAccount_VendorDnsAccount.objects.filter(is_active=True).values_list(
                "dns_account__name", "vendor_dns_account__x_account_id"
            )
        )

        # Compare vendor and db data by (name, x_account_id). Duplicate vendor names will show up as vendor_only
        # since the db account name must be unique, so can't be duplicated.
        vendor_only = set(vendor_accounts_data) - set(db_accounts_data)
        db_only = set(db_accounts_data) - set(vendor_accounts_data)

        synced_accounts = set(vendor_accounts_data).intersection(set(db_accounts_data))

        # which vendor-only accounts have corresponding zone
        vendor_accounts_with_zone = self._get_vendor_accounts_with_zone(vendor_only)

        # Return each as a sorted list
        return {
            "duplicate_account_names": sorted(duplicate_account_names),
            "vendor_only": sorted(vendor_only),
            "db_only": sorted(db_only),
            "vendor_accounts_with_zone_no_db": sorted(vendor_accounts_with_zone),
            "synced_accounts": sorted(synced_accounts),
        }

    def _get_duplicate_account_names(self, vendor_accounts) -> List[str]:
        """Returns a list of names of vendor accounts that are duplicated"""
        vendor_account_names = [a["account_pubname"] for a in vendor_accounts]
        name_counts = Counter(vendor_account_names)
        duplicate_account_names = [name for name, count in name_counts.items() if count > 1]
        return duplicate_account_names

    def _get_vendor_accounts_with_zone(self, vendor_only) -> set[tuple[str, str]]:
        """Returns the vendor-only accounts (name, x_account_id) that have a matching vendor zone.

        Because the account and zone creation are inside of a transaction, failures would result
        in rolling back db account/zone, but not the vendor account/zone.

        Zones are fetched once for all accounts, and matched on both account id and zone name.
        """
        # Zone name each vendor-only account should own. Skip names that don't follow our naming convention.
        expected_zone_names = {}
        for name, x_account_id in vendor_only:
            try:
                expected_zone_names[(name, x_account_id)] = get_dns_zone_name_from_account_name(name)
            except ValueError:
                logger.error("Cannot extract domain name from the account name %s", name, extra={"account_name": name})

        if not expected_zone_names:
            return set()

        vendor_zones = set()
        for zone in self.get_all_zones():
            account = zone.get("account")
            # A zone without an account id can't be matched to an account, so it is left out
            if isinstance(account, dict) and account.get("id") and zone.get("name"):
                vendor_zones.add((account["id"], zone["name"]))

        return {
            (name, x_account_id)
            for (name, x_account_id), zone_name in expected_zone_names.items()
            if (x_account_id, zone_name) in vendor_zones
        }
