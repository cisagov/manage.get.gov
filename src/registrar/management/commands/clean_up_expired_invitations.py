"""

This command is intended to clean up any expired domain or portfolio invitations

- In dry-run mode (default), only logs what would be changed
- With --no-dry-run, deletes all portfolio and domain invitations older than 30 days
"""

import logging
import argparse
from django.core.management import BaseCommand
from registrar.models import UserPortfolioPermission, UserDomainRole, DomainInvitation, PortfolioInvitation
from django.utils import timezone

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Updates registrant contact info for any domains which are missing the info"

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            "--dry_run",
            action=argparse.BooleanOptionalAction,
            default=True,
            help=(
                "When enabled (which is the default), does not call the registry; only reports what would be updated. "
                "Disable with --no-dry-run to perform updates."
                "For dry run: ./manage.py update_missing_registrant_contacts"
                "For not dry run: ./manage.py update_missing_registrant_contacts --no-dry-run"
            ),
        )
        parser.add_argument(
            "--target-type",
            "--target_type",
            required=False,
            help="Only delete invitations of a specific type ['portfolio', 'domain'].",
        )

    def handle(self, *args, **options):
        logger.debug("Running invitation clean up script")
        dry_run = bool(options.get("dry_run", True))
        target_type = options.get("target_type", None)

        if dry_run:
            logger.info("BEGINNING DRY RUN")

        if not target_type:
            self.clean_up_expired_domain_invitations(dry_run)
            self.clean_up_expired_portfolio_invitations(dry_run)

        else:
            if target_type == "domain":
                self.clean_up_expired_domain_invitations(dry_run)
            elif target_type == "portfolio":
                self.clean_up_expired_portfolio_invitations(dry_run)

    def clean_up_expired_domain_invitations(self, dry_run):
        expired_user_domain_roles = UserDomainRole.objects.filter(
            status=UserDomainRole.Status.INVITED, expire_at__lte=timezone.now()
        )

        expired_domain_invitations = DomainInvitation.objects.filter(
            status=DomainInvitation.DomainInvitationStatus.INVITED, expire_at__lte=timezone.now()
        )

        logger.info(
            f"Found {expired_user_domain_roles.count() + expired_domain_invitations.count()} expired Domain invitations"
        )
        if expired_user_domain_roles:
            if not dry_run:
                for invitation in expired_user_domain_roles:
                    invitation.status = UserDomainRole.Status.EXPIRED
                UserDomainRole.objects.bulk_update(expired_user_domain_roles, ["status"])
                logger.info(
                    f"Updated {expired_user_domain_roles.count()} UserDomainRole invitation(s) to expired status"
                )
            else:
                logger.info(f"DRY RUN: Expired UserDomainRole Invitations count: {expired_user_domain_roles.count()}")

        if expired_domain_invitations:
            if not dry_run:
                for invitation in expired_domain_invitations:
                    invitation.update_expired_status()
                DomainInvitation.objects.bulk_update(expired_domain_invitations, ["status"])
                logger.info(
                    f"Updated {expired_domain_invitations.count()} legacy Domain invitation(s) to expired status"
                )
            else:
                logger.info(f"DRY RUN: Expired legacy Domain Invitations count: {expired_domain_invitations.count()}")

    def clean_up_expired_portfolio_invitations(self, dry_run):
        expired_user_portfolio_permissions = UserPortfolioPermission.objects.filter(
            status=UserPortfolioPermission.Status.INVITED, expire_at__lte=timezone.now()
        )

        expired_portfolio_invitations = PortfolioInvitation.objects.filter(
            status=PortfolioInvitation.PortfolioInvitationStatus.INVITED, expire_at__lte=timezone.now()
        )

        logger.info(f"Found {expired_user_portfolio_permissions.count() +
                    expired_portfolio_invitations.count()} expired Portfolio invitations")

        if expired_user_portfolio_permissions:
            if not dry_run:
                for invitation in expired_user_portfolio_permissions:
                    invitation.status = UserPortfolioPermission.Status.EXPIRED
                UserPortfolioPermission.objects.bulk_update(expired_user_portfolio_permissions, ["status"])
                logger.info(
                    f"Updated {expired_user_portfolio_permissions.count()} "
                    + "UserPortfolioPermissions invitation(s) to expired status"
                )
            else:
                logger.info(
                    "DRY RUN: Expired UserPortfolioPermissions Invitations count: "
                    + f"{expired_user_portfolio_permissions.count()}"
                )

        if expired_portfolio_invitations:
            if not dry_run:
                for invitation in expired_portfolio_invitations:
                    invitation.update_expired_status()
                PortfolioInvitation.objects.bulk_update(expired_portfolio_invitations, ["status"])
                logger.info(
                    f"Updated {expired_portfolio_invitations.count()} legacy Portfolio invitation(s) to expired status"
                )
            else:
                logger.info(
                    "DRY RUN: Expired legacy Portfolio Invitations count: " + f"{expired_portfolio_invitations.count()}"
                )
