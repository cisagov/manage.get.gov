from datetime import date
import logging
import copy
from typing import Optional

from auditlog.models import LogEntry  # type: ignore
from auditlog.admin import LogEntryAdmin  # type: ignore

from django import forms
from django_admin_multiple_choice_list_filter.list_filters import MultipleChoiceListFilter
from django.conf import settings
from django.contrib.messages import get_messages
from django.contrib.admin.helpers import AdminForm
from django.contrib import admin, messages
from django.contrib.admin.views.main import IGNORED_PARAMS, ChangeList
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.forms import UserChangeForm, UsernameField
from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType
from django.contrib.admin.widgets import FilteredSelectMultiple
from django.contrib.admin.views.main import ORDER_VAR
from django.core.exceptions import ValidationError, ObjectDoesNotExist
from django.db import transaction
from django.db.models import (
    Case,
    CharField,
    F,
    Q,
    Value,
    When,
    Exists,
    OuterRef,
    Subquery,
)
from django.db.models.functions import Concat, Coalesce, Cast
from django.db.models.fields import DateField

from django_fsm import get_available_FIELD_transitions, FSMField
from django_fsm import TransitionNotAllowed  # type: ignore

from django.http import HttpResponseRedirect
from django.shortcuts import redirect, get_object_or_404
from django.urls import reverse
from django.utils.safestring import mark_safe
from django.utils.html import format_html, escape
from django.utils.translation import gettext_lazy as _
from django.utils.dateparse import parse_datetime

from epplibwrapper.errors import ErrorCode, RegistryError

from registrar.models import (
    Contact,
    Domain,
    DomainInformation,
    DomainInvitation,
    DomainRequest,
    DraftDomain,
    FederalTribe,
    Portfolio,
    StateTribe,
    SeniorOfficial,
    User,
    UserPortfolioPermission,
    Website,
)
from registrar.models.federal_agency import FederalAgency
from registrar.models.portfolio_invitation import PortfolioInvitation
from registrar.models.user_domain_role import UserDomainRole
from registrar.models.utility.portfolio_helper import UserPortfolioPermissionChoices, UserPortfolioRoleChoices
from registrar.services.invitation_service import (
    create_domain_role_or_invitation,
    create_portfolio_permission_or_invitation,
    get_domain_role_status,
    get_requested_user,
    get_portfolio_permission_status,
    validate_domain_role_or_invitation,
    validate_portfolio_permission_or_invitation,
)
from registrar.services.dns_host_service import DnsHostService
from registrar.utility.admin_helpers import (
    AutocompleteSelectWithPlaceholder,
    get_action_needed_reason_default_email,
    get_rejection_reason_default_email,
    get_field_links_as_list,
    get_tribal_mailing_address,
    get_tribe_choices,
    set_tribe_related_widgets,
)
from registrar.utility.constants import BranchChoices
from registrar.utility.enums import DNSRecordTypes
from registrar.utility.errors import (
    FSMDomainRequestError,
    FSMErrorCodes,
    DnsHostingError,
    MultipleUsersWithEmailError,
)
from registrar.utility.email_invitations import (
    send_domain_invitation_email,
    send_portfolio_admin_addition_emails,
    send_portfolio_invitation_email,
    send_domain_deleted_email_to_managers_and_admins,
    send_domain_on_hold_admin_email_to_managers_and_admins,
)
from registrar.views.utility.invitation_helper import (
    get_org_membership,
    handle_invitation_exceptions,
)
from registrar.views.utility.mixins import OrderableFieldsMixin
from registrar.utility.waffle import flag_is_active_for_user
from registrar.widgets import NoAutocompleteFilteredSelectMultiple, AdminTribeSelect

from . import models
from import_export import resources
from import_export.admin import ImportExportModelAdmin
from .models import DnsRecord
from waffle.decorators import flag_is_active
from waffle.admin import FlagAdmin
from waffle.models import Sample, Switch

logger = logging.getLogger(__name__)


class ImportExportRegistrarModelAdmin(ImportExportModelAdmin):

    def has_import_permission(self, request):
        return request.user.has_perm("registrar.analyst_access_permission") or request.user.has_perm(
            "registrar.full_access_permission"
        )

    def has_export_permission(self, request):
        return request.user.has_perm("registrar.analyst_access_permission") or request.user.has_perm(
            "registrar.full_access_permission"
        )


class FsmModelResource(resources.ModelResource):
    """ModelResource is extended to support importing of tables which
    have FSMFields.  ModelResource is extended with the following changes
    to existing behavior:
    When new objects are to be imported, FSMFields are initialized before
    the object is initialized.  This is because FSMFields do not allow
    direct modification.
    When objects, which are to be imported, are updated, the FSMFields
    are skipped."""

    def init_instance(self, row=None):
        """Overrides the init_instance method of ModelResource.  Returns
        an instance of the model, with the FSMFields already initialized
        from data in the row."""

        # Get fields which are fsm fields
        fsm_fields = {}

        for f in self._meta.model._meta.fields:
            if isinstance(f, FSMField):
                if row and f.name in row:
                    fsm_fields[f.name] = row[f.name]

        # Initialize model instance with fsm_fields
        return self._meta.model(**fsm_fields)

    def import_field(self, field, obj, data, is_m2m=False, **kwargs):
        """Overrides the import_field method of ModelResource.  If the
        field being imported is an FSMField, it is not imported."""

        is_fsm = False

        # check each field in the object
        for f in obj._meta.fields:
            # if the field is an instance of FSMField
            if field.attribute == f.name and isinstance(f, FSMField):
                is_fsm = True
        if not is_fsm:
            super().import_field(field, obj, data, is_m2m, **kwargs)


class UserResource(resources.ModelResource):
    """defines how each field in the referenced model should be mapped to the corresponding fields in the
    import/export file"""

    class Meta:
        model = models.User


class FilteredSelectMultipleArrayWidget(FilteredSelectMultiple):
    """Custom widget to allow for editing an ArrayField in a widget similar to filter_horizontal widget"""

    def __init__(self, verbose_name, is_stacked=False, choices=(), **kwargs):
        super().__init__(verbose_name, is_stacked, **kwargs)
        self.choices = choices

    def value_from_datadict(self, data, files, name):
        values = super().value_from_datadict(data, files, name)
        return values or []

    def get_context(self, name, value, attrs):
        if value is None:
            value = []
        elif isinstance(value, str):
            value = value.split(",")
        # alter self.choices to be a list of selected and unselected choices, based on value;
        # order such that selected choices come before unselected choices
        self.choices = [(choice, label) for choice, label in self.choices if choice in value] + [
            (choice, label) for choice, label in self.choices if choice not in value
        ]
        context = super().get_context(name, value, attrs)
        return context


class MyUserAdminForm(UserChangeForm):
    """This form utilizes the custom widget for its class's ManyToMany UIs.

    It inherits from UserChangeForm which has special handling for the password and username fields."""

    class Meta:
        model = models.User
        fields = "__all__"
        field_classes = {"username": UsernameField}
        widgets = {
            "groups": NoAutocompleteFilteredSelectMultiple("groups", False),
            "user_permissions": NoAutocompleteFilteredSelectMultiple("user_permissions", False),
        }

    # Loads "tabtitle" for this admin page so that on render the <title>
    # element will only have the model name instead of
    # the default string loaded by native Django admin code.
    # (Eg. instead of "Select contact to change", display "Contacts")
    # see "base_site.html" for the <title> code.
    def changelist_view(self, request, extra_context=None):
        if extra_context is None:
            extra_context = {}
        extra_context["tabtitle"] = str(self.opts.verbose_name_plural).title()
        # Get the filtered values
        return super().changelist_view(request, extra_context=extra_context)

    def __init__(self, *args, **kwargs):
        """Custom init to modify the user form"""
        super(MyUserAdminForm, self).__init__(*args, **kwargs)
        self._override_base_help_texts()

    def _override_base_help_texts(self):
        """
        Used to override pre-existing help texts in AbstractUser.
        This is done to avoid modifying the base AbstractUser class.
        """
        is_superuser = self.fields.get("is_superuser")
        is_staff = self.fields.get("is_staff")
        password = self.fields.get("password")

        if is_superuser is not None:
            is_superuser.help_text = "For development purposes only; provides superuser access on the database level."

        if is_staff is not None:
            is_staff.help_text = "Designates whether the user can log in to this admin site."

        if password is not None:
            # Link is copied from the base implementation of UserChangeForm.
            link = f"../../{self.instance.pk}/password/"
            password.help_text = (
                "Raw passwords are not stored, so they will not display here. "
                f'You can change the password using <a href="{link}">this form</a>.'
            )


class PortfolioPermissionsForm(forms.ModelForm):
    """
    Form for managing portfolio permissions in Django admin. This form class is used
    for both UserPortfolioPermission and PortfolioInvitation models.

    Allows selecting a portfolio, assigning a role, and managing specific permissions
    related to requests, domains, and members.
    """

    # Define available permissions for requests, domains, and members
    REQUEST_PERMISSIONS = [
        UserPortfolioPermissionChoices.VIEW_ALL_REQUESTS,
        UserPortfolioPermissionChoices.EDIT_REQUESTS,
    ]

    DOMAIN_PERMISSIONS = [
        UserPortfolioPermissionChoices.VIEW_MANAGED_DOMAINS,
        UserPortfolioPermissionChoices.VIEW_ALL_DOMAINS,
    ]

    MEMBER_PERMISSIONS = [
        UserPortfolioPermissionChoices.VIEW_MEMBERS,
    ]

    # Dropdown to select a portfolio
    portfolio = forms.ModelChoiceField(
        queryset=models.Portfolio.objects.all(),
        label="Portfolio",
        widget=AutocompleteSelectWithPlaceholder(
            models.PortfolioInvitation._meta.get_field("portfolio"),
            admin.site,
            attrs={"data-placeholder": "---------"},  # Customize placeholder
        ),
    )

    # Dropdown for selecting the user role (e.g., Admin or Basic)
    role = forms.ChoiceField(
        choices=[("", "---------")] + UserPortfolioRoleChoices.choices,
        required=True,
        widget=forms.Select(attrs={"class": "admin-dropdown"}),
        label="Member role",
        help_text="Only admins can manage member permissions and organization metadata.",
    )

    # Dropdown for selecting request permissions, with a default "No access" option
    request_permissions = forms.ChoiceField(
        choices=[(None, "No access")] + [(perm.value, perm.label) for perm in REQUEST_PERMISSIONS],
        required=False,
        widget=forms.Select(attrs={"class": "admin-dropdown"}),
        label="Domain requests",
    )

    # Dropdown for selecting domain permissions
    domain_permissions = forms.ChoiceField(
        choices=[(perm.value, perm.label) for perm in DOMAIN_PERMISSIONS],
        required=False,
        widget=forms.Select(attrs={"class": "admin-dropdown"}),
        label="Domains",
    )

    # Dropdown for selecting member permissions, with a default "No access" option
    member_permissions = forms.ChoiceField(
        choices=[(None, "No access")] + [(perm.value, perm.label) for perm in MEMBER_PERMISSIONS],
        required=False,
        widget=forms.Select(attrs={"class": "admin-dropdown"}),
        label="Members",
    )

    def __init__(self, *args, **kwargs):
        """
        Initialize the form and set default values based on the existing instance.
        """
        super().__init__(*args, **kwargs)

        # If an instance exists, populate the form fields with existing data
        if self.instance and self.instance.pk:
            # Set the initial value for the role field
            if self.instance.roles:
                self.fields["role"].initial = self.instance.roles[0]  # Assuming a single role per user

            # Set the initial values for permissions based on the instance data
            if self.instance.additional_permissions:
                for perm in self.instance.additional_permissions:
                    if perm in self.REQUEST_PERMISSIONS:
                        self.fields["request_permissions"].initial = perm
                    elif perm in self.DOMAIN_PERMISSIONS:
                        self.fields["domain_permissions"].initial = perm
                    elif perm in self.MEMBER_PERMISSIONS:
                        self.fields["member_permissions"].initial = perm

    def clean(self):
        """
        Custom validation and processing of form data before saving.
        """
        cleaned_data = super().clean()

        # Store the selected role as a list (assuming single role assignment)
        self.instance.roles = [cleaned_data.get("role")] if cleaned_data.get("role") else []
        cleaned_data["roles"] = self.instance.roles

        # If the selected role is "organization_member," store additional permissions
        if self.instance.roles == [UserPortfolioRoleChoices.ORGANIZATION_MEMBER]:
            self.instance.additional_permissions = list(
                filter(
                    None,
                    [
                        cleaned_data.get("request_permissions"),
                        cleaned_data.get("domain_permissions"),
                        cleaned_data.get("member_permissions"),
                    ],
                )
            )
        else:
            # If the user is an admin, clear any additional permissions
            self.instance.additional_permissions = []
        cleaned_data["additional_permissions"] = self.instance.additional_permissions

        return cleaned_data


class UserOrEmailChoiceField(forms.ModelChoiceField):
    """Select an existing user via email address, or send an invitation to a new user if no user exists."""

    def __init__(self, *args, **kwargs):
        self.resolved_email = None
        super().__init__(*args, **kwargs)

    def clean(self, value):
        self.resolved_email = None
        if value in self.empty_values:
            return super().clean(value)

        user = self._clean_user_choice(value)
        if user is not None:
            self._set_resolved_email_from_user(user)
            return user

        return self._clean_email_value(value)

    def _clean_user_choice(self, value):
        try:
            return super().clean(value)
        except (TypeError, ValueError, ValidationError):
            # Tagged email values are not user ids, so let email validation handle them.
            return None

    def _set_resolved_email_from_user(self, user):
        if user:
            if user.email:
                self.resolved_email = user.email.lower()
                self._validate_unique_user_email()

    def _validate_unique_user_email(self):
        try:
            return get_requested_user(self.resolved_email)
        except MultipleUsersWithEmailError as error:
            raise ValidationError(str(error)) from error

    def _clean_email_value(self, value):
        email_field = forms.EmailField(
            error_messages={
                "invalid": "Enter an email address in the required format, like name@example.gov.",
            }
        )
        email = email_field.clean(value)
        self.resolved_email = email.lower()
        return self._validate_unique_user_email()


class UserOrEmailAutocompleteSelect(AutocompleteSelectWithPlaceholder):
    """Select an existing User from Select2 AJAX results or accept a typed email tag.

    Django's autocomplete widget normally submits only model IDs. Select2's
    tagging support lets this widget also submit a new email address, but its
    AJAX results can lag behind the text being typed. The data attribute enables
    the client-side code that commits the live email on Enter, Tab, or close
    instead of selecting an older rendered AJAX tag.
    """

    def __init__(self, field, admin_site, attrs=None, choices=(), using=None):
        super().__init__(field, admin_site, attrs, choices, using)
        self.attrs["data-user-or-email-autocomplete"] = "true"

    def optgroups(self, name, value, attr=None):
        # Autocomplete assumes selected values for this field are
        # User.id values. It can also contain typed email addresses.
        user_id_values = []
        email_values = []

        for selected_value in self._get_selected_values(value):
            if self._is_user_id_value(selected_value):
                user_id_values.append(selected_value)
            else:
                email_values.append(selected_value)

        groups = super().optgroups(name, user_id_values, attr)
        self._add_email_options(name, groups, email_values)
        return groups

    def _get_selected_values(self, value):
        # Django can pass one value or a list of values. Convert all
        # possibilities to a list.
        if value is None:
            return []

        if isinstance(value, (list, tuple, set)):
            selected_values = value
        else:
            selected_values = [value]

        values = []
        for selected_value in selected_values:
            value_as_text = str(selected_value)
            if value_as_text not in self.choices.field.empty_values:
                values.append(value_as_text)

        return values

    def _is_user_id_value(self, value):
        # The normal admin autocomplete render path looks up selected values as
        # User.id. Values that cannot be converted to an integer are typed
        # emails.
        try:
            int(value)
        except (TypeError, ValueError):
            return False

        return True

    def _add_email_options(self, name, groups, email_values):
        # Add typed email as selected option values after django has
        # rendered the User options.
        if not email_values:
            return

        options = groups[0][1]
        for email in email_values:
            options.append(self.create_option(name, email, email, True, len(options)))


class UserPortfolioPermissionsLegacyForm(PortfolioPermissionsForm):
    """Original UserPortfolioPermission admin form for direct user assignments."""

    class Meta:
        """
        Meta class defining the model and the ordered list of form fields.
        """

        model = models.UserPortfolioPermission
        fields = [
            "user",
            "portfolio",
            "role",
            "domain_permissions",
            "request_permissions",
            "member_permissions",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "user" in self.fields:
            self.fields["user"].required = True


class UserPortfolioPermissionsForm(PortfolioPermissionsForm):
    """
    Form for managing user portfolio permissions in Django admin.

    Extends PortfolioPermissionsForm to include a user field, allowing administrators
    to assign roles and permissions to specific users within a portfolio.
    """

    user = UserOrEmailChoiceField(
        queryset=models.User.objects.all(),
        label="User",
        help_text="Search for an existing user by email address, or enter a new email address to send an invitation.",
        widget=UserOrEmailAutocompleteSelect(
            models.UserPortfolioPermission._meta.get_field("user"),
            admin.site,
            attrs={
                "data-placeholder": "Search by email address",
                "data-tags": "true",
            },
        ),
    )

    send_email = forms.BooleanField(
        required=False,
        initial=True,
        label="Send invitation email",
        help_text=(
            "Existing users can be added without sending an email. " "New users are always sent an invitation email."
        ),
    )

    class Meta:
        """
        Meta class defining the model and the ordered list of form fields.
        """

        model = models.UserPortfolioPermission
        fields = [
            "user",
            "portfolio",
            "role",
            "domain_permissions",
            "request_permissions",
            "member_permissions",
            "send_email",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._allow_empty_user_for_pending_invitation()

    def _allow_empty_user_for_pending_invitation(self):
        if not self.instance.pk:
            return

        if self.instance.status != UserPortfolioPermission.Status.INVITED:
            return

        if self.instance.user_id:
            return

        if "user" not in self.fields:
            return

        self.fields["user"].required = False

    def clean(self):
        cleaned_data = super().clean()

        user = cleaned_data.get("user")
        email = self._get_email(user)

        self._set_user(user)
        self._set_email(cleaned_data, email)
        self._set_status_for_new_permission(user, email)
        self._validate_new_invitation(cleaned_data, user, email)
        self._validate_invitation_email_can_be_sent(cleaned_data, user, email)

        return cleaned_data

    def _get_email(self, user):
        user_field = self.fields.get("user")
        email = getattr(user_field, "resolved_email", None)

        if not email:
            if user:
                if user.email:
                    email = user.email.lower()

        if not email:
            if self.instance.email:
                email = self.instance.email.lower()

        return email

    def _set_user(self, user):
        if user is not None:
            self.instance.user = user

    def _set_email(self, cleaned_data, email):
        if email:
            self.instance.email = email
            cleaned_data["email"] = email

    def _set_status_for_new_permission(self, user, email):
        if self.instance.pk:
            return

        # Model validation requires a user for accepted permissions, so the form
        # sets the invitation status before model clean runs.
        self.instance.status = get_portfolio_permission_status(user)

    def _validate_new_invitation(self, cleaned_data, user, email):
        if self.instance.pk:
            return

        portfolio = cleaned_data.get("portfolio")
        if not portfolio:
            return

        if not email:
            return

        try:
            validate_portfolio_permission_or_invitation(
                email=email,
                portfolio=portfolio,
            )
        except ValidationError as error:
            self.add_error("user", error)

    def _validate_invitation_email_can_be_sent(self, cleaned_data, user, email):
        if settings.IS_PRODUCTION:
            return

        if not self._will_send_invitation_email(cleaned_data, user):
            return

        if not email:
            return

        if models.AllowedEmail.is_allowed_email(email):
            return

        self.add_error(
            "user", "Can't send invitation email because this email doesn't exist in the allowed emails list."
        )

    def _will_send_invitation_email(self, cleaned_data, user):
        if user is None:
            return True

        if cleaned_data.get("send_email"):
            return True

        return False


class UserDomainRoleLegacyForm(forms.ModelForm):
    """Original UserDomainRole admin form for direct user assignments."""

    class Meta:
        model = models.UserDomainRole
        fields = [
            "user",
            "domain",
            "role",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "user" in self.fields:
            self.fields["user"].required = True


class UserDomainRoleForm(forms.ModelForm):
    """Invitation-aware UserDomainRole admin form."""

    user = UserOrEmailChoiceField(
        queryset=models.User.objects.all(),
        label="User",
        help_text="Search for an existing user by email address, or enter a new email address to send an invitation.",
        widget=UserOrEmailAutocompleteSelect(
            models.UserDomainRole._meta.get_field("user"),
            admin.site,
            attrs={
                "data-placeholder": "Search by email address",
                "data-tags": "true",
            },
        ),
    )

    send_email = forms.BooleanField(
        required=False,
        initial=True,
        label="Send invitation email",
        help_text=(
            "Existing users can be added without sending an email. " "New users are always sent an invitation email."
        ),
    )

    class Meta:
        model = models.UserDomainRole
        fields = [
            "user",
            "domain",
            "send_email",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._allow_empty_user_for_pending_invitation()

    def _allow_empty_user_for_pending_invitation(self):
        if not self.instance.pk:
            return

        if self.instance.status != UserDomainRole.Status.INVITED:
            return

        if self.instance.user_id:
            return

        if "user" not in self.fields:
            return

        self.fields["user"].required = False

    def clean(self):
        cleaned_data = super().clean()

        user = cleaned_data.get("user")
        email = self._get_email(user)

        self._set_user(user)
        self._set_email(cleaned_data, email)
        self._set_role(cleaned_data)
        self._set_status_for_new_role(user, email)
        self._validate_new_invitation(cleaned_data, email)
        self._validate_invitation_email_can_be_sent(cleaned_data, user, email)

        return cleaned_data

    def _get_email(self, user):
        user_field = self.fields.get("user")
        email = getattr(user_field, "resolved_email", None)

        if not email:
            if user:
                if user.email:
                    email = user.email.lower()

        if not email:
            if self.instance.email:
                email = self.instance.email.lower()

        return email

    def _set_user(self, user):
        if user is not None:
            self.instance.user = user

    def _set_email(self, cleaned_data, email):
        if email:
            self.instance.email = email
            cleaned_data["email"] = email

    def _set_role(self, cleaned_data):
        self.instance.role = UserDomainRole.Roles.MANAGER
        cleaned_data["role"] = self.instance.role

    def _set_status_for_new_role(self, user, email):
        if self.instance.pk:
            return

        # Model validation requires a user for accepted roles, so the form sets
        # the invitation status before model clean runs.
        self.instance.status = get_domain_role_status(user)

    def _validate_new_invitation(self, cleaned_data, email):
        if self.instance.pk:
            return

        domain = cleaned_data.get("domain")
        if not domain:
            return

        if not email:
            return

        try:
            validate_domain_role_or_invitation(
                email=email,
                domain=domain,
            )
        except ValidationError as error:
            self.add_error("user", error)

    def _validate_invitation_email_can_be_sent(self, cleaned_data, user, email):
        if settings.IS_PRODUCTION:
            return

        if not self._will_send_invitation_email(cleaned_data, user):
            return

        if not email:
            return

        if models.AllowedEmail.is_allowed_email(email):
            return

        self.add_error(
            "user", "Can't send invitation email because this user doesn't exist in the allowed emails list."
        )

    def _will_send_invitation_email(self, cleaned_data, user):
        if user is None:
            return True

        if cleaned_data.get("send_email"):
            return True

        return False


class PortfolioInvitationForm(PortfolioPermissionsForm):
    """
    Form for sending portfolio invitations in Django admin.

    Extends PortfolioPermissionsForm to include an email field for inviting users,
    allowing them to be assigned a role and permissions within a portfolio before they join.
    """

    class Meta:
        """
        Meta class defining the model and fields to be used in the form.
        """

        model = models.PortfolioInvitation  # Uses the PortfolioInvitation model
        fields = [
            "email",
            "portfolio",
            "role",
            "domain_permissions",
            "request_permissions",
            "member_permissions",
            "status",
        ]


class DomainInformationAdminForm(forms.ModelForm):
    """This form utilizes the custom widget for its class's ManyToMany UIs."""

    class Meta:
        model = models.DomainInformation
        fields = "__all__"
        widgets = {
            "other_contacts": NoAutocompleteFilteredSelectMultiple("other_contacts", False),
            "portfolio": AutocompleteSelectWithPlaceholder(
                DomainInformation._meta.get_field("portfolio"), admin.site, attrs={"data-placeholder": "---------"}
            ),
            "sub_organization": AutocompleteSelectWithPlaceholder(
                DomainInformation._meta.get_field("sub_organization"),
                admin.site,
                attrs={
                    "data-placeholder": "---------",
                    "ajax-url": "get-suborganization-list-json",
                    "data-allow-clear": "true",
                },
            ),
        }


class DomainInformationInlineForm(forms.ModelForm):
    """This form utilizes the custom widget for its class's ManyToMany UIs."""

    class Meta:
        model = models.DomainInformation
        fields = "__all__"
        widgets = {
            "other_contacts": NoAutocompleteFilteredSelectMultiple("other_contacts", False),
            "portfolio": AutocompleteSelectWithPlaceholder(
                DomainInformation._meta.get_field("portfolio"), admin.site, attrs={"data-placeholder": "---------"}
            ),
            "sub_organization": AutocompleteSelectWithPlaceholder(
                DomainInformation._meta.get_field("sub_organization"),
                admin.site,
                attrs={
                    "data-placeholder": "---------",
                    "ajax-url": "get-suborganization-list-json",
                    "data-allow-clear": "true",
                },
            ),
        }


class DomainRequestAdminForm(forms.ModelForm):
    """Custom form to limit transitions to available transitions.
    This form utilizes the custom widget for its class's ManyToMany UIs."""

    class Meta:
        model = models.DomainRequest
        fields = "__all__"
        # Tribe selection is managed by the combined fed/state selection in TribalDomainRequestAdminForm
        exclude = (
            "state_tribe",
            "federal_tribe",
        )
        widgets = {
            "current_websites": NoAutocompleteFilteredSelectMultiple("current_websites", False),
            "alternative_domains": NoAutocompleteFilteredSelectMultiple("alternative_domains", False),
            "other_contacts": NoAutocompleteFilteredSelectMultiple("other_contacts", False),
            "portfolio": AutocompleteSelectWithPlaceholder(
                DomainRequest._meta.get_field("portfolio"), admin.site, attrs={"data-placeholder": "---------"}
            ),
            "sub_organization": AutocompleteSelectWithPlaceholder(
                DomainRequest._meta.get_field("sub_organization"),
                admin.site,
                attrs={
                    "data-placeholder": "---------",
                    "ajax-url": "get-suborganization-list-json",
                    "data-allow-clear": "true",
                },
            ),
        }
        labels = {
            "action_needed_reason_email": "Email",
            "rejection_reason_email": "Email",
            "investigator": "Analyst",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        domain_request = kwargs.get("instance")
        if domain_request and domain_request.pk:
            current_state = domain_request.status

            # first option in status transitions is current state
            available_transitions = [(current_state, domain_request.get_status_display())]

            if domain_request.investigator is not None:
                transitions = get_available_FIELD_transitions(
                    domain_request, models.DomainRequest._meta.get_field("status")
                )
            else:
                transitions = self.get_custom_field_transitions(
                    domain_request, models.DomainRequest._meta.get_field("status")
                )

            for transition in transitions:
                available_transitions.append((transition.target, transition.target.label))

            # only set the available transitions if the user is not restricted
            # from editing the domain request; otherwise, the form will be
            # readonly and the status field will not have a widget
            if not domain_request.requester.is_restricted() and "status" in self.fields:
                self.fields["status"].widget.choices = available_transitions

    def get_custom_field_transitions(self, instance, field):
        """Custom implementation of get_available_FIELD_transitions
        in the FSM. Allows us to still display fields filtered out by a condition."""
        curr_state = field.get_state(instance)
        transitions = field.transitions[instance.__class__]
        is_feb_request = instance.is_feb() or instance.federal_type == BranchChoices.EXECUTIVE

        for name, transition in transitions.items():
            meta = transition._django_fsm
            if meta.has_transition(curr_state):
                transition_data = meta.get_transition(curr_state)

                # exclude in review - omb as a status for non feb requests
                if not is_feb_request and transition_data.target == DomainRequest.DomainRequestStatus.IN_REVIEW_OMB:
                    continue

                yield meta.get_transition(curr_state)

    def clean(self):
        """
        Override of the default clean on the form.
        This is so we can inject custom form-level error messages.
        """
        # clean is called from clean_forms, which is called from is_valid
        # after clean_fields.  it is used to determine form level errors.
        # is_valid is typically called from view during a post
        cleaned_data = super().clean()
        status = cleaned_data.get("status")
        investigator = cleaned_data.get("investigator")
        rejection_reason = cleaned_data.get("rejection_reason")
        action_needed_reason = cleaned_data.get("action_needed_reason")

        # Get the old status
        initial_status = self.initial.get("status", None)

        # We only care about investigator when in these statuses
        checked_statuses = [
            DomainRequest.DomainRequestStatus.APPROVED,
            DomainRequest.DomainRequestStatus.IN_REVIEW,
            DomainRequest.DomainRequestStatus.ACTION_NEEDED,
            DomainRequest.DomainRequestStatus.REJECTED,
            DomainRequest.DomainRequestStatus.INELIGIBLE,
            DomainRequest.DomainRequestStatus.IN_REVIEW_OMB,
        ]

        # If a status change occured, check for validity
        if status != initial_status and status in checked_statuses:
            # Checks the "investigators" field for validity.
            # That field must obey certain conditions when an domain request is approved.
            # Will call "add_error" if any issues are found.
            self._check_for_valid_investigator(investigator)

        # If the status is rejected, a rejection reason must exist
        if status == DomainRequest.DomainRequestStatus.REJECTED:
            self._check_for_valid_rejection_reason(rejection_reason)
        elif status == DomainRequest.DomainRequestStatus.ACTION_NEEDED:
            self._check_for_valid_action_needed_reason(action_needed_reason)

        return cleaned_data

    def _check_for_valid_rejection_reason(self, rejection_reason) -> bool:
        """
        Checks if the rejection_reason field is not none.
        Adds form errors on failure.
        """
        is_valid = False

        # Check if a rejection reason exists. Rejection is not possible without one.
        error_message = None
        if rejection_reason is None or rejection_reason == "":
            # Lets grab the error message from a common location
            error_message = FSMDomainRequestError.get_error_message(FSMErrorCodes.NO_REJECTION_REASON)
        else:
            is_valid = True

        if error_message is not None:
            self.add_error("rejection_reason", error_message)

        return is_valid

    def _check_for_valid_action_needed_reason(self, action_needed_reason) -> bool:
        """
        Checks if the action_needed_reason field is not none.
        Adds form errors on failure.
        """
        is_valid = action_needed_reason is not None and action_needed_reason != ""
        if not is_valid:
            error_message = FSMDomainRequestError.get_error_message(FSMErrorCodes.NO_ACTION_NEEDED_REASON)
            self.add_error("action_needed_reason", error_message)

        return is_valid

    def _check_for_valid_investigator(self, investigator) -> bool:
        """
        Checks if the investigator field is not none, and is staff.
        Adds form errors on failure.
        """

        is_valid = False

        # Check if an investigator is assigned. No approval is possible without one.
        error_message = None
        if investigator is None:
            # Lets grab the error message from a common location
            error_message = FSMDomainRequestError.get_error_message(FSMErrorCodes.NO_INVESTIGATOR)
        elif not investigator.is_staff:
            error_message = FSMDomainRequestError.get_error_message(FSMErrorCodes.INVESTIGATOR_NOT_STAFF)
        else:
            is_valid = True

        if error_message is not None:
            self.add_error("investigator", error_message)

        return is_valid


class TribalDomainRequestAdminForm(DomainRequestAdminForm):
    """Supports is_embd_tribal waffle flag.  Adds the combined fed/state tribe selection to the domain request"""

    tribe = forms.ChoiceField(label="Tribe name", required=False, widget=AdminTribeSelect)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # For read-only display, Django verifies the fieldlist before calling __init__, so we have to declare tribe
        # up top and then remove it here (Django will build the read-only text)
        if self._meta.exclude and "tribe" in self._meta.exclude:
            self.fields.pop("tribe", None)

        domain_request = kwargs.get("instance")
        if "tribe" in self.fields:
            self._initialize_tribe_field(domain_request)
        self._initialize_tribe_recognition(domain_request)

    def clean(self):
        cleaned_data = super().clean()
        if "tribe" in self.fields and "tribe" in cleaned_data:
            self._clean_tribe(cleaned_data)
        return cleaned_data

    def _initialize_tribe_field(self, domain_request):
        """Build the tribe selector that combines federal and state choices"""
        self.fields["tribe"].choices = get_tribe_choices()
        self.fields["tribe"].widget.attrs["data-has-saved-tribe"] = "false"
        # Set tribe value on the form if the request already has one stored
        if domain_request:
            if domain_request.federal_tribe_id:
                self.initial["tribe"] = f"federal:{domain_request.federal_tribe_id}"
                self.fields["tribe"].widget.attrs["data-has-saved-tribe"] = "true"
            elif domain_request.state_tribe_id:
                self.initial["tribe"] = f"state:{domain_request.state_tribe_id}"
                self.fields["tribe"].widget.attrs["data-has-saved-tribe"] = "true"

    def _initialize_tribe_recognition(self, domain_request):
        """Prep the "Federally recognized/State recognized and "Yes" based on the selection"""
        self._initialize_tribe_to_fed_or_state(domain_request)
        self.tribe_recognition_label = "Federally recognized tribe"
        self.tribe_recognition_value = ""

        if self.selected_tribe_type == "state":
            self.tribe_recognition_label = "State recognized tribe"

        if self.selected_tribe_type:
            self.tribe_recognition_value = "Yes"
        # Currently only "Federally recognized" and "State recognized" with "Yes" or blank

    def _initialize_tribe_to_fed_or_state(self, domain_request):
        """Set the selected tribe to federal or state"""
        self.selected_tribe_type = None
        if "tribe" in self.fields:
            selection = self["tribe"].value()
            if selection:
                # First part is tribe type, second is key
                tribe_type = selection.split(":", 1)[0]
                if tribe_type in ("federal", "state"):
                    self.selected_tribe_type = tribe_type
        elif domain_request:
            if domain_request.federal_tribe_id:
                self.selected_tribe_type = "federal"
            elif domain_request.state_tribe_id:
                self.selected_tribe_type = "state"
            # Avoid tribe_name legacy field

    def _clean_tribe(self, cleaned_data):
        """Validation for FederalTribe or StateTribe"""
        organization_type = cleaned_data.get("organization_type", self.instance.organization_type)
        # Only applies for tribal requests
        if organization_type != DomainRequest.OrganizationChoices.TRIBAL:
            return
        selection = cleaned_data["tribe"]
        tribe = None
        tribe_type = None
        if selection:
            # Split around the first colon, into tribe type and key ("federal:12 or state:34 for example")
            tribe_type, pk = selection.split(":", 1)
            if tribe_type == "state":
                model = StateTribe
            else:
                model = FederalTribe
            try:
                tribe = model.objects.get(pk=pk)
            except model.DoesNotExist:
                self.add_error("tribe", "The selected tribe doesn't exist. Please select another tribe.")
                return
        self._set_tribe(tribe, tribe_type, cleaned_data)

    def _set_tribe(self, tribe, tribe_type, cleaned_data):
        """Keep the Domain Request tribe links, organization name, and recognition flags consistent."""
        previous_tribe = self.instance.federal_tribe_id or self.instance.state_tribe_id
        # If state, otherwise federal
        if tribe_type == "state":
            self.instance.state_tribe = tribe
            self.instance.federal_tribe = None
        else:
            self.instance.state_tribe = None
            self.instance.federal_tribe = tribe

        # Don't handle previous free text tribe entries (just selected tribes)
        if tribe or previous_tribe:
            if tribe:
                selected_tribe_name = str(tribe)
                self.instance.organization_name = selected_tribe_name
                self.instance.federally_recognized_tribe = tribe_type == "federal"
                self.instance.state_recognized_tribe = tribe_type == "state"
            else:
                self.instance.organization_name = ""
                self.instance.federally_recognized_tribe = None
                self.instance.state_recognized_tribe = None

            if "organization_name" in self.fields:
                cleaned_data["organization_name"] = self.instance.organization_name


class TribalPortfolioAdminForm(forms.ModelForm):
    """Used by is_embd_tribal waffle flag."""

    tribe = forms.ChoiceField(label="Tribe name", required=False, widget=AdminTribeSelect)

    class Meta:
        model = Portfolio
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.tribal_mailing_address = {}
        self.tribal_state_territory_display = ""
        self.use_tribal_mailing_address = False

        # Remove if read-only
        if self._meta.exclude and "tribe" in self._meta.exclude:
            self.fields.pop("tribe", None)
        # If it exists, then lets initialize to the linked tribe
        if "tribe" in self.fields:
            self._initialize_tribe_field()
        self._initialize_tribe_recognition(self.instance)

        # Check if we have a linked tribe, if not then we are in a non-tribal portfolio or legacy
        tribe = self._get_portfolio_tribe()
        if not tribe:
            return

        self.tribal_mailing_address = get_tribal_mailing_address(tribe)
        # Could be blank
        if tribe.state_territory:
            self.tribal_state_territory_display = tribe.get_state_territory_display()

        # If portfolio is tribal, we will use its address
        organization_type = self.instance.organization_type
        if "organization_type" in self.fields:
            organization_type = self["organization_type"].value()
        if organization_type == Portfolio.OrganizationChoices.TRIBAL:
            self.use_tribal_mailing_address = True

        if self.use_tribal_mailing_address:
            self._set_tribal_address_field("state_territory", tribe.state_territory)
            self._set_tribal_address_field("address_line1", tribe.address_line1)
            self._set_tribal_address_field("address_line2", tribe.address_line2)
            self._set_tribal_address_field("city", tribe.city)
            self._set_tribal_address_field("zipcode", tribe.zipcode)
            self._set_tribal_address_field("urbanization", tribe.urbanization)

    def clean(self):
        cleaned_data = super().clean()
        if "tribe" in self.fields and "tribe" in cleaned_data:
            self._clean_tribe(cleaned_data)
        return cleaned_data

    def _clean_tribe(self, cleaned_data):
        """Validation for FederalTribe or StateTribe"""
        organization_type = cleaned_data.get("organization_type", self.instance.organization_type)
        # Only applies for tribal portfolios
        if organization_type != Portfolio.OrganizationChoices.TRIBAL:
            self.instance.federal_tribe = None
            self.instance.state_tribe = None
            return

        selection = cleaned_data["tribe"]
        tribe = self._get_portfolio_tribe()
        if selection and tribe is None:
            self.add_error("tribe", "The selected tribe doesn't exist. Please select another tribe.")
            return

        existing_portfolio = False
        if self.selected_tribe_type == "state" and tribe:
            existing_portfolio = Portfolio.objects.exclude(pk=self.instance.pk).filter(state_tribe=tribe).exists()
        elif self.selected_tribe_type == "federal" and tribe:
            existing_portfolio = Portfolio.objects.exclude(pk=self.instance.pk).filter(federal_tribe=tribe).exists()
        if existing_portfolio:
            self.add_error("tribe", "A portfolio for this tribe already exists. Please select another tribe.")
            return

        self._set_tribe(tribe, self.selected_tribe_type, cleaned_data)

    def _set_tribe(self, tribe, tribe_type, cleaned_data):
        """Keep the portfolio's tribe links and organization name consistent."""
        previous_tribe = self.instance.federal_tribe_id or self.instance.state_tribe_id
        # If state, otherwise federal
        if tribe_type == "state":
            self.instance.state_tribe = tribe
            self.instance.federal_tribe = None
        else:
            self.instance.state_tribe = None
            self.instance.federal_tribe = tribe

        # Preserve legacy organization names when there was no tribe link.
        if tribe or previous_tribe:
            if tribe:
                selected_tribe_name = str(tribe)
                self.instance.organization_name = selected_tribe_name
            else:
                self.instance.organization_name = None

            if "organization_name" in self.fields:
                cleaned_data["organization_name"] = self.instance.organization_name

    def _initialize_tribe_field(self):
        """Build the tribe selector that combines federal and state options"""
        self.fields["tribe"].choices = get_tribe_choices()
        self.fields["tribe"].widget.attrs["data-has-saved-tribe"] = "false"
        # Set tribe value on the form if the portfolio already has one stored
        if self.instance.federal_tribe_id:
            self.initial["tribe"] = f"federal:{self.instance.federal_tribe_id}"
            self.fields["tribe"].widget.attrs["data-has-saved-tribe"] = "true"
        elif self.instance.state_tribe_id:
            self.initial["tribe"] = f"state:{self.instance.state_tribe_id}"
            self.fields["tribe"].widget.attrs["data-has-saved-tribe"] = "true"

    def _initialize_tribe_recognition(self, portfolio):
        """Prep the "Federally recognized/State recognized and "Yes" based on the selection"""
        self._initialize_tribe_to_fed_or_state(portfolio)
        self.tribe_recognition_label = "Federally recognized tribe"
        self.tribe_recognition_value = ""

        if self.selected_tribe_type == "state":
            self.tribe_recognition_label = "State recognized tribe"

        if self.selected_tribe_type:
            self.tribe_recognition_value = "Yes"
        # Currently only "Federally recognized" and "State recognized" with "Yes" or blank

    def _initialize_tribe_to_fed_or_state(self, portfolio):
        """Set the selected tribe to federal or state"""
        self.selected_tribe_type = None
        if "tribe" in self.fields:
            selection = self["tribe"].value()
            if selection:
                # First part is tribe type, second is key
                tribe_type = selection.split(":", 1)[0]
                if tribe_type in ("federal", "state"):
                    self.selected_tribe_type = tribe_type
        elif portfolio:
            if portfolio.federal_tribe_id:
                self.selected_tribe_type = "federal"
            elif portfolio.state_tribe_id:
                self.selected_tribe_type = "state"

    def _set_tribal_address_field(self, field_name, value):
        # Check that the field exists
        if field_name not in self.fields:
            return

        # Disallow manual edits
        self.fields[field_name].disabled = True

        # Set a default empty value
        if value is None:
            value = ""

        self.initial[field_name] = value

    def _get_portfolio_tribe(self):
        tribe = None
        if "tribe" in self.fields:
            selection = self["tribe"].value()
            if selection:
                try:
                    tribe_type, tribe_id = selection.split(":", 1)
                    tribe_id = int(tribe_id)
                except ValueError:
                    return None
                if tribe_type == "federal":
                    tribe = FederalTribe.objects.filter(pk=tribe_id).first()
                elif tribe_type == "state":
                    tribe = StateTribe.objects.filter(pk=tribe_id).first()
        else:
            if self.instance.federal_tribe:
                tribe = self.instance.federal_tribe
            elif self.instance.state_tribe:
                tribe = self.instance.state_tribe
        return tribe


# Based off of this excellent example: https://djangosnippets.org/snippets/10471/
class MultiFieldSortableChangeList(ChangeList):
    """
    This class overrides the behavior of column sorting in django admin tables in order
    to allow for multi field sorting on admin_order_field.  It also overrides behavior
    of getting the filter params to allow portfolio filters to be executed without
    displaying on the right side of the ChangeList view.


    Usage:

    class MyCustomAdmin(admin.ModelAdmin):

        ...

        def get_changelist(self, request, **kwargs):
            return MultiFieldSortableChangeList

        ...

    """

    def get_ordering(self, request, queryset):
        """
        Returns the list of ordering fields for the change list.

        Mostly identical to the base implementation, except that now it can return
        a list of order_field objects rather than just one.
        """
        params = self.filter_params
        ordering = list(self.model_admin.get_ordering(request) or self._get_default_ordering())

        if ORDER_VAR in params:
            # Clear ordering and used params
            ordering = []

            order_value = params[ORDER_VAR]
            if isinstance(order_value, list) and len(order_value) >= 1:
                order_value = order_value[0]

            order_params = order_value.split(".")

            for p in order_params:
                try:
                    none, pfx, idx = p.rpartition("-")
                    field_name = self.list_display[int(idx)]

                    order_fields = self.get_ordering_field(field_name)

                    if isinstance(order_fields, list):
                        for order_field in order_fields:
                            if order_field:
                                ordering.append(pfx + order_field)
                    else:
                        ordering.append(pfx + order_fields)

                except (IndexError, ValueError):
                    continue  # Invalid ordering specified, skip it.

        # Add the given query's ordering fields, if any.
        ordering.extend(queryset.query.order_by)

        # Ensure that the primary key is systematically present in the list of
        # ordering fields so we can guarantee a deterministic order across all
        # database backends.
        pk_name = self.lookup_opts.pk.name
        if not (set(ordering) & set(["pk", "-pk", pk_name, "-" + pk_name])):
            # The two sets do not intersect, meaning the pk isn't present. So
            # we add it.
            ordering.append("-pk")

        return ordering

    def get_filters_params(self, params=None):
        """
        Add hidden admin link params to ignored params so they can be applied in
        the model admin queryset without displaying as filter options or causing
        invalid lookup redirects on the changelist.
        """
        params = params or self.filter_params
        lookup_params = params.copy()  # a dictionary of the query string
        # Remove all the parameters that are globally and systematically
        # ignored.
        # Remove hidden params so they do not error as invalid filter params.
        ignored_params = list(IGNORED_PARAMS) + ["portfolio", "member_type"]
        for ignored in ignored_params:
            if ignored in lookup_params:
                del lookup_params[ignored]
        return lookup_params


class CustomLogEntryAdmin(LogEntryAdmin):
    """Overwrite the generated LogEntry admin class"""

    list_display = [
        "created",
        "resource",
        "action",
        "msg_short",
        "user_url",
    ]

    # Explicity set search field for common searches
    search_fields = [
        "object_repr",
        "changes_text",
        "actor__first_name",
        "actor__last_name",
        "actor__username",
    ]

    # Gives approximation instead of exact count
    show_full_result_count = False

    # Eager loading "actors" all at once
    list_select_related = ("actor",)

    # Loads "tabtitle" for this admin page so that on render the <title>
    # element will only have the model name instead of
    # the default string loaded by native Django admin code.
    # (Eg. instead of "Select contact to change", display "Contacts")
    # see "base_site.html" for the <title> code.
    def changelist_view(self, request, extra_context=None):
        if extra_context is None:
            extra_context = {}
        extra_context["tabtitle"] = str(self.opts.verbose_name_plural).title()
        # Get the filtered values
        return super().changelist_view(request, extra_context=extra_context)

    # We name the custom prop 'resource' because linter
    # is not allowing a short_description attr on it
    # This gets around the linter limitation, for now.
    def resource(self, obj):
        # Return the field value without a link
        return f"{obj.content_type} - {obj.object_repr}"

    # We name the custom prop 'created_at' because linter
    # is not allowing a short_description attr on it
    # This gets around the linter limitation, for now.
    @admin.display(description=_("Created at"))
    def created(self, obj):
        return obj.timestamp

    search_help_text = "Search by resource, changes, or user."

    change_form_template = "admin/change_form_no_submit.html"
    add_form_template = "admin/change_form_no_submit.html"

    # #786: Skipping on updating audit log tab titles for now
    # def change_view(self, request, object_id, form_url="", extra_context=None):
    #     if extra_context is None:
    #         extra_context = {}

    #     log_entry = self.get_object(request, object_id)

    #     if log_entry:
    #         # Reset title to empty string
    #         extra_context["subtitle"] = ""
    #         extra_context["tabtitle"] = ""

    #         object_repr = log_entry.object_repr  # Hold name of the object
    #         changes = log_entry.changes

    #         # Check if this is a log entry for an addition and related to the contact model
    #         # Created [name] -> Created [name] contact | Change log entry
    #         if (
    #             all(new_value != "None" for field, (old_value, new_value) in changes.items())
    #             and log_entry.content_type.model == "contact"
    #         ):
    #             extra_context["subtitle"] = f"Created {object_repr} contact"
    #             extra_context["tabtitle"] = "Change log entry"

    #     return super().change_view(request, object_id, form_url, extra_context=extra_context)


# TODO #2571 - this should be refactored. This is shared among every class that inherits this,
# and it breaks the senior_official field because it exists both as model "Contact" and "SeniorOfficial".
class AdminSortFields:
    _name_sort = ["first_name", "last_name", "email"]

    # Define a mapping of field names to model querysets and sort expressions.
    # A dictionary is used for specificity, but the downside is some degree of repetition.
    # To eliminate this, this list can be generated dynamically but the readability of that
    # is impacted.
    sort_mapping = {
        # == Contact == #
        "other_contacts": (Contact, _name_sort),
        # == Senior Official == #
        "senior_official": (SeniorOfficial, _name_sort),
        # == User == #
        "requester": (User, _name_sort),
        "user": (User, _name_sort),
        "investigator": (User, _name_sort),
        # == Website == #
        "current_websites": (Website, "website"),
        "alternative_domains": (Website, "website"),
        # == DraftDomain == #
        "requested_domain": (DraftDomain, "name"),
        # == DomainRequest == #
        "domain_request": (DomainRequest, "requested_domain__name"),
        # == Domain == #
        "domain": (Domain, "name"),
        "approved_domain": (Domain, "name"),
    }

    @classmethod
    def get_queryset(cls, db_field):
        """This is a helper function for formfield_for_manytomany and formfield_for_foreignkey"""
        queryset_info = cls.sort_mapping.get(db_field.name, None)
        if queryset_info is None:
            return None

        # Grab the model we want to order, and grab how we want to order it
        model, order_by = queryset_info
        match db_field.name:
            case "investigator":
                # We should only return users who are staff.
                return model.objects.filter(is_staff=True).order_by(*order_by)
            case _:
                if isinstance(order_by, list) or isinstance(order_by, tuple):
                    return model.objects.order_by(*order_by)
                else:
                    return model.objects.order_by(order_by)


class AuditedAdmin(admin.ModelAdmin):
    """Custom admin to make auditing easier."""

    # Loads "tabtitle" for this admin page so that on render the <title>
    # element will only have the model name instead of
    # the default string loaded by native Django admin code.
    # (Eg. instead of "Select contact to change", display "Contacts")
    # see "base_site.html" for the <title> code.
    def changelist_view(self, request, extra_context=None):
        if extra_context is None:
            extra_context = {}
        extra_context["tabtitle"] = str(self.opts.verbose_name_plural).title()
        # Get the filtered values
        return super().changelist_view(request, extra_context=extra_context)

    def history_view(self, request, object_id, extra_context=None):
        """On clicking 'History', take admin to the auditlog view for an object."""
        return HttpResponseRedirect(
            "{url}?resource_type={content_type}&object_id={object_id}".format(
                url=reverse("admin:auditlog_logentry_changelist", args=()),
                content_type=ContentType.objects.get_for_model(self.model).pk,
                object_id=object_id,
            )
        )

    def formfield_for_manytomany(self, db_field, request, use_admin_sort_fields=True, **kwargs):
        """customize the behavior of formfields with manytomany relationships.  the customized
        behavior includes sorting of objects in lists as well as customizing helper text"""

        # Define a queryset. Note that in the super of this,
        # a new queryset will only be generated if one does not exist.
        # Thus, the order in which we define queryset matters.

        queryset = AdminSortFields.get_queryset(db_field)
        if queryset and use_admin_sort_fields:
            kwargs["queryset"] = queryset

        formfield = super().formfield_for_manytomany(db_field, request, **kwargs)
        # customize the help text for all formfields for manytomany
        formfield.help_text = (
            formfield.help_text
            + " If more than one value is selected, the change/delete/view actions will be disabled."
        )
        return formfield

    def formfield_for_foreignkey(self, db_field, request, use_admin_sort_fields=True, **kwargs):
        """Customize the behavior of formfields with foreign key relationships. This will customize
        the behavior of selects. Customized behavior includes sorting of objects in list."""

        # Define a queryset. Note that in the super of this,
        # a new queryset will only be generated if one does not exist.
        # Thus, the order in which we define queryset matters.
        queryset = AdminSortFields.get_queryset(db_field)
        if queryset and use_admin_sort_fields:
            kwargs["queryset"] = queryset

        return super().formfield_for_foreignkey(db_field, request, **kwargs)


class ListHeaderAdmin(AuditedAdmin, OrderableFieldsMixin):
    """Custom admin to add a descriptive subheader to list views
    and custom table sort behaviour"""

    def get_changelist(self, request, **kwargs):
        """Returns a custom ChangeList class, as opposed to the default.
        This is so we can override the behaviour of the `admin_order_field` field.
        By default, django does not support ordering by multiple fields for this
        particular field (i.e. self.admin_order_field=["first_name", "last_name"] is invalid).

        Reference: https://code.djangoproject.com/ticket/31975
        """
        return MultiFieldSortableChangeList

    def changelist_view(self, request, extra_context=None):
        if extra_context is None:
            extra_context = {}
        # Get the filtered values
        filters = self.get_filters(request)
        # Pass the filtered values to the template context
        extra_context["filters"] = filters
        extra_context["search_query"] = request.GET.get("q", "")  # Assuming the search query parameter is 'q'
        return super().changelist_view(request, extra_context=extra_context)

    def get_filters(self, request):
        """Retrieve the current set of parameters being used to filter the table
        Returns:
            dictionary objects in the format {parameter_name: string,
            parameter_value: string}
        TODO: convert investigator id to investigator username
        """
        filters = []
        # Retrieve the filter parameters
        for param in request.GET.keys():
            # Exclude the default search parameter 'q'
            if param != "q" and param != "o":
                parameter_name = param.replace("__exact", "").replace("_type", "").replace("__id", " id")

                if parameter_name == "investigator id":
                    # Retrieves the corresponding contact from Users
                    id_value = request.GET.get(param)
                    try:
                        contact = models.User.objects.get(id=id_value)
                        investigator_name = contact.first_name + " " + contact.last_name

                        filters.append(
                            {
                                "parameter_name": "investigator",
                                "parameter_value": investigator_name,
                            }
                        )
                    except models.User.DoesNotExist:
                        pass
                elif parameter_name == "portfolio":
                    # Retrieves the corresponding portfolio from Portfolio
                    id_value = request.GET.get(param)
                    try:
                        portfolio = models.Portfolio.objects.get(id=id_value)
                        filters.append(
                            {
                                "parameter_name": "portfolio",
                                "parameter_value": portfolio.organization_name,
                            }
                        )
                    except models.Portfolio.DoesNotExist:
                        pass
                else:
                    # For other parameter names, append a dictionary with the original
                    # parameter_name and the corresponding parameter_value
                    filters.append(
                        {
                            "parameter_name": parameter_name,
                            "parameter_value": request.GET.get(param),
                        }
                    )
        return filters


class MyUserAdmin(BaseUserAdmin, ImportExportRegistrarModelAdmin):
    """Custom user admin class to use our inlines."""

    resource_classes = [UserResource]

    form = MyUserAdminForm
    change_form_template = "django/admin/user_change_form.html"

    class Meta:
        """Contains meta information about this class"""

        model = models.User
        fields = "__all__"

    _meta = Meta()

    list_display = (
        "username",
        "overridden_email_field",
        "first_name",
        "last_name",
        # Group is a custom property defined within this file,
        # rather than in a model like the other properties
        "group",
        "status",
    )

    # Renames inherited AbstractUser label 'email_address to 'email'
    def formfield_for_dbfield(self, dbfield, **kwargs):
        field = super().formfield_for_dbfield(dbfield, **kwargs)
        if dbfield.name == "email":
            field.label = "Email"
        return field

    # Renames inherited AbstractUser column name 'email_address to 'email'
    @admin.display(description=_("Email"))
    def overridden_email_field(self, obj):
        return obj.email

    fieldsets = (
        (
            None,
            {"fields": ("username", "password", "status", "verification_type")},
        ),
        ("User profile", {"fields": ("first_name", "middle_name", "last_name", "title", "email", "phone")}),
        (
            "Permissions",
            {
                "fields": (
                    "is_active",
                    "is_staff",
                    "is_superuser",
                    "groups",
                    "user_permissions",
                )
            },
        ),
        ("Important dates", {"fields": ("last_login", "date_joined")}),
    )

    readonly_fields = ("verification_type", "portfolios")

    analyst_fieldsets = (
        (
            None,
            {
                "fields": (
                    "status",
                    "verification_type",
                )
            },
        ),
        ("User profile", {"fields": ("first_name", "middle_name", "last_name", "title", "email", "phone")}),
        (
            "Permissions",
            {
                "fields": (
                    "is_active",
                    "groups",
                )
            },
        ),
        ("Important dates", {"fields": ("last_login", "date_joined")}),
    )

    # TODO: delete after we merge organization feature
    analyst_fieldsets_no_portfolio = (
        (
            None,
            {
                "fields": (
                    "status",
                    "verification_type",
                )
            },
        ),
        ("User profile", {"fields": ("first_name", "middle_name", "last_name", "title", "email", "phone")}),
        (
            "Permissions",
            {
                "fields": (
                    "is_active",
                    "groups",
                )
            },
        ),
        ("Important dates", {"fields": ("last_login", "date_joined")}),
    )

    analyst_list_display = [
        "email",
        "first_name",
        "last_name",
        "group",
        "status",
    ]

    # NOT all fields are readonly for admin, otherwise we would have
    # set this at the permissions level. The exception is 'status'
    analyst_readonly_fields = [
        "User profile",
        "first_name",
        "middle_name",
        "last_name",
        "title",
        "email",
        "phone",
        "Permissions",
        "is_active",
        "groups",
        "Important dates",
        "last_login",
        "date_joined",
        "portfolios",
    ]

    # TODO: delete after we merge organization feature
    analyst_readonly_fields_no_portfolio = [
        "User profile",
        "first_name",
        "middle_name",
        "last_name",
        "title",
        "email",
        "phone",
        "Permissions",
        "is_active",
        "groups",
        "Important dates",
        "last_login",
        "date_joined",
    ]

    list_filter = (
        "is_active",
        "groups",
    )

    # this ordering effects the ordering of results
    # in autocomplete_fields for user
    ordering = ["first_name", "last_name", "email"]
    search_help_text = "Search by first name, last name, or email."

    def portfolios(self, obj: models.User):
        """Returns a list of links for each related suborg"""
        portfolio_ids = obj.get_portfolios().values_list("portfolio", flat=True)
        queryset = models.Portfolio.objects.filter(id__in=portfolio_ids)
        return get_field_links_as_list(queryset, "portfolio", msg_for_none="No portfolios.")

    portfolios.short_description = "Portfolios"  # type: ignore

    def get_search_results(self, request, queryset, search_term):
        """
        Override for get_search_results. This affects any upstream model using autocomplete_fields,
        such as DomainRequest. This is because autocomplete_fields uses an API call to fetch data,
        and this fetch comes from this method.
        """
        # Custom filtering logic
        queryset, use_distinct = super().get_search_results(request, queryset, search_term)

        # If we aren't given a request to modify, we shouldn't try to
        if request is None or not hasattr(request, "GET"):
            return queryset, use_distinct

        # Otherwise, lets modify it!
        request_get = request.GET

        # The request defines model name and field name.
        # For instance, model_name could be "DomainRequest"
        # and field_name could be "investigator".
        model_name = request_get.get("model_name", None)
        field_name = request_get.get("field_name", None)

        # Make sure we're only modifying requests from these models.
        models_to_target = {"domainrequest"}
        if model_name in models_to_target:
            # Define rules per field
            match field_name:
                case "investigator":
                    # We should not display investigators who don't have a staff role
                    queryset = queryset.filter(is_staff=True)
                case _:
                    # In the default case, do nothing
                    pass

        return queryset, use_distinct

    # Let's define First group
    # (which should in theory be the ONLY group)
    def group(self, obj):
        if obj.groups.filter(name="full_access_group").exists():
            return "full_access_group"
        elif obj.groups.filter(name="cisa_analysts_group").exists():
            return "cisa_analysts_group"
        return ""

    def get_list_display(self, request):
        # The full_access_permission perm will load onto the full_access_group
        # which is equivalent to superuser. The other group we use to manage
        # perms is cisa_analysts_group. cisa_analysts_group will never contain
        # full_access_permission
        if request.user.has_perm("registrar.full_access_permission"):
            # Use the default list display for all access users
            return super().get_list_display(request)

        # Customize the list display for analysts
        return self.analyst_list_display

    def get_fieldsets(self, request, obj=None):
        if request.user.has_perm("registrar.full_access_permission"):
            # Show all fields for all access users
            return super().get_fieldsets(request, obj)
        elif request.user.has_perm("registrar.analyst_access_permission"):
            if request.user.is_org_user(request):
                # show analyst_fieldsets for analysts
                return self.analyst_fieldsets
            return self.analyst_fieldsets_no_portfolio
        else:
            # any admin user should belong to either full_access_group
            # or cisa_analyst_group
            return []

    def get_readonly_fields(self, request, obj=None):
        readonly_fields = list(self.readonly_fields)

        if request.user.has_perm("registrar.full_access_permission"):
            return readonly_fields
        else:
            # Return restrictive Read-only fields for analysts and
            # users who might not belong to groups
            if request.user.is_org_user(request):
                return self.analyst_readonly_fields
            return self.analyst_readonly_fields_no_portfolio

    def get_domain_and_requests_organized_by_portfolio(self, obj):
        # Get domain request and domains by portfolio,
        # and pending portfolio invitations
        # Returns a list with multiple dicts

        domain_requests = (
            DomainRequest.objects.filter(requester=obj)
            .exclude(
                Q(status=DomainRequest.DomainRequestStatus.STARTED)
                | Q(status=DomainRequest.DomainRequestStatus.WITHDRAWN),
            )
            .select_related("portfolio")
            .order_by("status", "requested_domain__name")
        )

        user_domain_roles = UserDomainRole.objects.filter(user=obj)
        domain_ids = user_domain_roles.values_list("domain_id", flat=True)

        domain_info_objects = (
            DomainInformation.objects.filter(domain_id__in=domain_ids)
            .exclude(domain__state=Domain.State.DELETED)
            .select_related("domain", "portfolio")
            .order_by("domain__state", "domain__name")
        )

        portfolio_ids = obj.get_portfolios().values_list("portfolio", flat=True)
        portfolios = models.Portfolio.objects.filter(id__in=portfolio_ids)

        # Group domains and requests by portfolio to avoid O(n*m) runtime filtering
        # when building the formatted table data

        # Organize domains by portfolio
        domains_by_portfolio = {}
        for domain_info in domain_info_objects:
            portfolio_id = domain_info.portfolio.id if domain_info.portfolio else None
            if portfolio_id not in domains_by_portfolio:
                domains_by_portfolio[portfolio_id] = []
            domains_by_portfolio[portfolio_id].append(domain_info)

        # Organize requests by portfolio
        requests_by_portfolio = {}
        for domain_request in domain_requests:
            portfolio_id = domain_request.portfolio.id if domain_request.portfolio else None
            if portfolio_id not in requests_by_portfolio:
                requests_by_portfolio[portfolio_id] = []
            requests_by_portfolio[portfolio_id].append(domain_request)

        # Get pending portfolio invitations
        portfolio_invitations = PortfolioInvitation.objects.filter(
            email=obj.email, status=PortfolioInvitation.PortfolioInvitationStatus.INVITED
        ).select_related("portfolio")

        organized_by_portfolio_data = []

        for portfolio in portfolios:
            organized_by_portfolio_data.append(
                {
                    "portfolio": portfolio,
                    "portfolio_domains": domains_by_portfolio.get(portfolio.id, []),
                    "portfolio_domain_requests": requests_by_portfolio.get(portfolio.id, []),
                }
            )

        if domains_by_portfolio.get(None) or requests_by_portfolio.get(None):
            organized_by_portfolio_data.append(
                {
                    "portfolio": None,
                    "portfolio_domains": domains_by_portfolio.get(None),
                    "portfolio_domain_requests": requests_by_portfolio.get(None),
                }
            )

        # TODO 4169: update this code when invitation tables are updated

        for portfolio_invitation in portfolio_invitations:
            portfolio = portfolio_invitation.portfolio
            organized_by_portfolio_data.append(
                {
                    "portfolio": portfolio,
                    "pending_invitation": True,
                    "portfolio_domains": domains_by_portfolio.get(portfolio.id, []),
                }
            )

        return organized_by_portfolio_data

    def change_view(self, request, object_id, form_url="", extra_context=None):
        """Add user's related domains and requests to context"""
        obj = self.get_object(request, object_id)

        formatted_table_data = self.get_domain_and_requests_organized_by_portfolio(obj)
        extra_context = {"formatted_table_data": formatted_table_data}
        return super().change_view(request, object_id, form_url, extra_context)

    # Loads "tabtitle" for this admin page so that on render the <title>
    # element will only have the model name instead of
    # the default string loaded by native Django admin code.
    # (Eg. instead of "Select contact to change", display "Contacts")
    # see "base_site.html" for the <title> code.
    def changelist_view(self, request, extra_context=None):
        if extra_context is None:
            extra_context = {}
        extra_context["tabtitle"] = str(self.opts.verbose_name_plural).title()
        # Get the filtered values
        return super().changelist_view(request, extra_context=extra_context)


class HostIPInline(admin.StackedInline):
    """Edit an ip address on the host page."""

    model = models.HostIP


class HostResource(resources.ModelResource):
    """defines how each field in the referenced model should be mapped to the corresponding fields in the
    import/export file"""

    class Meta:
        model = models.Host


class MyHostAdmin(AuditedAdmin, ImportExportRegistrarModelAdmin):
    """Custom host admin class to use our inlines."""

    resource_classes = [HostResource]

    search_fields = ["name", "domain__name"]
    search_help_text = "Search by domain or host name."
    inlines = [HostIPInline]


class HostIpResource(resources.ModelResource):
    """defines how each field in the referenced model should be mapped to the corresponding fields in the
    import/export file"""

    class Meta:
        model = models.HostIP


class HostIpAdmin(AuditedAdmin, ImportExportRegistrarModelAdmin):
    """Custom host ip admin class"""

    resource_classes = [HostIpResource]
    model = models.HostIP

    search_fields = ["host__name", "address"]
    search_help_text = "Search by host name or address."
    list_display = (
        "host",
        "address",
    )


class ContactResource(resources.ModelResource):
    """defines how each field in the referenced model should be mapped to the corresponding fields in the
    import/export file"""

    class Meta:
        model = models.Contact


class ContactAdmin(ListHeaderAdmin, ImportExportRegistrarModelAdmin):
    """Custom contact admin class to add search."""

    resource_classes = [ContactResource]

    search_fields = ["email", "first_name", "last_name"]
    search_help_text = "Search by first name, last name or email."
    list_display = [
        "name",
        "email",
    ]
    # this ordering effects the ordering of results
    # in autocomplete_fields
    ordering = ["first_name", "last_name", "email"]

    fieldsets = [
        (
            None,
            {"fields": ["first_name", "middle_name", "last_name", "title", "email", "phone"]},
        )
    ]

    change_form_template = "django/admin/email_clipboard_change_form.html"

    # We name the custom prop 'contact' because linter
    # is not allowing a short_description attr on it
    # This gets around the linter limitation, for now.
    def name(self, obj: models.Contact):
        """Duplicate the contact _str_"""
        if obj.first_name or obj.last_name:
            return obj.get_formatted_name()
        elif obj.email:
            return obj.email
        elif obj.pk:
            return str(obj.pk)
        else:
            return ""

    name.admin_order_field = "first_name"  # type: ignore

    # Read only that we'll leverage for CISA Analysts
    analyst_readonly_fields: list[str] = ["email"]

    def get_readonly_fields(self, request, obj=None):
        """Set the read-only state on form elements.
        We have 1 conditions that determine which fields are read-only:
        admin user permissions.
        """

        readonly_fields = list(self.readonly_fields)

        if request.user.has_perm("registrar.full_access_permission"):
            return readonly_fields
        # Return restrictive Read-only fields for analysts and
        # users who might not belong to groups
        readonly_fields.extend([field for field in self.analyst_readonly_fields])
        return readonly_fields  # Read-only fields for analysts

    def change_view(self, request, object_id, form_url="", extra_context=None):
        """Extend the change_view for Contact objects in django admin.
        Customize to display related objects to the Contact. These will be passed
        through the messages construct to the template for display to the user."""

        # Fetch the Contact instance
        contact = models.Contact.objects.get(pk=object_id)

        # initialize related_objects array
        related_objects = []
        # for all defined fields in the model
        for related_field in contact._meta.get_fields():
            # if the field is a relation to another object
            if related_field.is_relation:
                # Check if the related field is not None
                related_manager = getattr(contact, related_field.name)
                if related_manager is not None:
                    # Check if it's a ManyToManyField/reverse ForeignKey or a OneToOneField
                    # Do this by checking for get_queryset method on the related_manager
                    if hasattr(related_manager, "get_queryset"):
                        # Handles ManyToManyRel and ManyToOneRel
                        queryset = related_manager.get_queryset()
                    else:
                        # Handles OneToOne rels, ie. User
                        queryset = [related_manager]

                    for obj in queryset:
                        # for each object, build the edit url in this view and add as tuple
                        # to the related_objects array
                        app_label = obj._meta.app_label
                        model_name = obj._meta.model_name
                        obj_id = obj.id
                        change_url = reverse("admin:%s_%s_change" % (app_label, model_name), args=[obj_id])
                        related_objects.append((change_url, obj))

        if related_objects:
            message = "<ul class='messagelist_content-list--unstyled'>"
            for i, (url, obj) in enumerate(related_objects):
                if i < 5:
                    escaped_obj = escape(obj)
                    message += f"<li>Joined to {obj.__class__.__name__}: <a href='{url}'>{escaped_obj}</a></li>"
            message += "</ul>"
            if len(related_objects) > 5:
                related_objects_over_five = len(related_objects) - 5
                message += f"<p class='font-sans-3xs'>And {related_objects_over_five} more...</p>"

            message_html = mark_safe(message)  # nosec
            messages.warning(
                request,
                message_html,
            )

        return super().change_view(request, object_id, form_url, extra_context=extra_context)

    def save_model(self, request, obj, form, change):
        # Clear warning messages before saving
        storage = messages.get_messages(request)
        storage.used = False
        for message in storage:
            if message.level == messages.WARNING:
                storage.used = True

        return super().save_model(request, obj, form, change)


class SeniorOfficialAdmin(ListHeaderAdmin):
    """Custom Senior Official Admin class."""

    search_fields = ["first_name", "last_name", "email", "federal_agency__agency"]
    search_help_text = "Search by first name, last name or email."
    list_display = ["federal_agency", "first_name", "last_name", "email"]

    # this ordering effects the ordering of results
    # in autocomplete_fields for Senior Official
    ordering = ["first_name", "last_name"]

    readonly_fields = []

    # Even though this is empty, I will leave it as a stub for easy changes in the future
    # rather than strip it out of our logic.
    analyst_readonly_fields = []  # type: ignore

    omb_analyst_readonly_fields = [
        "first_name",
        "last_name",
        "title",
        "phone",
        "email",
        "federal_agency",
    ]

    def get_readonly_fields(self, request, obj=None):
        """Set the read-only state on form elements.
        We have conditions that determine which fields are read-only:
        admin user permissions and analyst (cisa or omb) status, so
        we'll use the baseline readonly_fields and extend it as needed.
        """
        readonly_fields = list(self.readonly_fields)

        if obj:
            if obj.federal_tribe_id or obj.state_tribe_id:
                # If the senior official is linked to a tribe, make the information
                # non-editable. It can be edited in tribal leader and will be updated via trigger.
                readonly_fields.extend(
                    [
                        "first_name",
                        "last_name",
                        "title",
                        "phone",
                        "email",
                        "federal_agency",
                        "state_tribe",
                        "federal_tribe",
                        "suffix",
                        "tribal_leader_updated_at",
                    ]
                )
                return readonly_fields

        if request.user.has_perm("registrar.full_access_permission"):
            return readonly_fields
        # Return restrictive Read-only fields for OMB analysts
        if request.user.groups.filter(name="omb_analysts_group").exists():
            readonly_fields.extend([field for field in self.omb_analyst_readonly_fields])
            return readonly_fields
        # Return restrictive Read-only fields for analysts and
        # users who might not belong to groups
        readonly_fields.extend([field for field in self.analyst_readonly_fields])
        return readonly_fields

    def get_queryset(self, request):
        """Restrict queryset based on user permissions."""
        qs = super().get_queryset(request)

        # Check if user is in OMB analysts group
        if request.user.groups.filter(name="omb_analysts_group").exists():
            return qs.filter(federal_agency__federal_type=BranchChoices.EXECUTIVE)

        return qs  # Return full queryset if the user doesn't have the restriction

    def has_view_permission(self, request, obj=None):
        """Restrict view permissions based on group membership and model attributes."""
        if request.user.has_perm("registrar.full_access_permission"):
            return True
        if obj:
            if request.user.groups.filter(name="omb_analysts_group").exists():
                return obj.federal_agency and obj.federal_agency.federal_type == BranchChoices.EXECUTIVE
        return super().has_view_permission(request, obj)


class WebsiteResource(resources.ModelResource):
    """defines how each field in the referenced model should be mapped to the corresponding fields in the
    import/export file"""

    class Meta:
        model = models.Website


class WebsiteAdmin(ListHeaderAdmin, ImportExportRegistrarModelAdmin):
    """Custom website admin class."""

    resource_classes = [WebsiteResource]

    # Search
    search_fields = [
        "website",
    ]
    search_help_text = "Search by website."

    def get_model_perms(self, request):
        """
        Return empty perms dict thus hiding the model from admin index.
        """
        superuser_perm = request.user.has_perm("registrar.full_access_permission")
        analyst_perm = request.user.has_perm("registrar.analyst_access_permission")
        if analyst_perm and not superuser_perm:
            return {}
        return super().get_model_perms(request)

    def has_change_permission(self, request, obj=None):
        """
        Allow analysts to access the change form directly via URL.
        """
        superuser_perm = request.user.has_perm("registrar.full_access_permission")
        analyst_perm = request.user.has_perm("registrar.analyst_access_permission")
        if analyst_perm and not superuser_perm:
            return True
        return super().has_change_permission(request, obj)

    def response_change(self, request, obj):
        """
        Override to redirect users back to the previous page after saving.
        """
        superuser_perm = request.user.has_perm("registrar.full_access_permission")
        analyst_perm = request.user.has_perm("registrar.analyst_access_permission")
        return_path = request.GET.get("return_path")

        # First, call the super method to perform the standard operations and capture the response
        response = super().response_change(request, obj)

        # Don't redirect to the website page on save if the user is an analyst.
        # Rather, just redirect back to the originating page.
        if (analyst_perm and not superuser_perm) and return_path:
            # Redirect to the return path if it exists
            return HttpResponseRedirect(return_path)

        # If no redirection is needed, return the original response
        return response


class UserDomainRoleResource(resources.ModelResource):
    """defines how each field in the referenced model should be mapped to the corresponding fields in the
    import/export file"""

    class Meta:
        model = models.UserDomainRole


class UserPortfolioPermissionAdmin(ListHeaderAdmin):
    form = UserPortfolioPermissionsLegacyForm
    invitation_form = UserPortfolioPermissionsForm
    MEMBER_TYPE_ADMIN = "admin"
    MEMBER_TYPE_BASIC = "basic"

    class Meta:
        """Contains meta information about this class"""

        model = models.UserPortfolioPermission
        fields = "__all__"

    _meta = Meta()

    # Columns
    list_display = [
        "user_or_email",
        "portfolio",
        "get_roles",
        "status",
    ]

    autocomplete_fields = ["user", "portfolio"]
    search_fields = ["user__first_name", "user__last_name", "user__email", "email", "portfolio__organization_name"]
    search_help_text = "Search by first name, last name, email, or portfolio."
    list_filter = ("status",)

    change_form_template = "django/admin/user_portfolio_permission_change_form.html"
    delete_confirmation_template = "django/admin/user_portfolio_permission_delete_confirmation.html"
    delete_selected_confirmation_template = "django/admin/user_portfolio_permission_delete_selected_confirmation.html"

    @admin.display(description="User")
    def user_or_email(self, obj):
        if obj.user:
            return obj.user
        return obj.email

    def get_roles(self, obj):
        readable_roles = obj.get_readable_roles()
        return ", ".join(readable_roles)

    get_roles.short_description = "Member role"  # type: ignore

    def get_queryset(self, request):
        """Support hidden portfolio/member filters used by related admin links."""
        qs = super().get_queryset(request)

        portfolio_id = request.GET.get("portfolio")
        if portfolio_id:
            qs = qs.filter(portfolio=portfolio_id)

        member_type = request.GET.get("member_type")
        if member_type == self.MEMBER_TYPE_ADMIN:
            qs = qs.filter(roles__contains=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN])
        elif member_type == self.MEMBER_TYPE_BASIC:
            qs = qs.exclude(roles__contains=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN])

        return qs

    def _use_invitation_admin(self, request):
        return flag_is_active(request, "user_portfolio_permission_invitations")

    def message_user(self, request, message, level=messages.INFO, extra_tags="", fail_silently=False):
        # Suppress Django's duplicate success message when adding invitations.
        # Confirm this message text still matches after any Django upgrade.
        if (
            self._use_invitation_admin(request)
            and level == messages.SUCCESS
            and "was added successfully" in str(message)
        ):
            return

        super().message_user(request, message, level, extra_tags, fail_silently)

    def get_form(self, request, obj=None, **kwargs):
        if self._use_invitation_admin(request):
            kwargs["form"] = self.invitation_form

        return super().get_form(request, obj, **kwargs)

    @admin.display(description="Invitation status")
    def invitation_status(self, obj):
        if not obj:
            return "Set on save"

        if obj.status:
            return obj.get_status_display()

        return "Set on save"

    def get_readonly_fields(self, request, obj=None):
        if not self._use_invitation_admin(request):
            return super().get_readonly_fields(request, obj)

        if obj:
            return [
                "email",
                "status",
                "invited_by",
                "invited_at",
                "accepted_at",
                "revoked_at",
                "revocation_reason",
            ]
        return ["invitation_status"]

    def get_fieldsets(self, request, obj=None):
        if not self._use_invitation_admin(request):
            return self._get_direct_permission_fieldsets()

        if obj:
            return (
                (None, {"fields": ("user", "email", "portfolio", "status")}),
                (
                    "Permissions",
                    {
                        "fields": (
                            "role",
                            "domain_permissions",
                            "request_permissions",
                            "member_permissions",
                        )
                    },
                ),
                (
                    "Invitation details",
                    {
                        "fields": (
                            "invited_by",
                            "invited_at",
                            "accepted_at",
                            "revoked_at",
                            "revocation_reason",
                        )
                    },
                ),
            )
        return (
            (None, {"fields": ("user", "portfolio", "invitation_status", "send_email")}),
            (
                "Permissions",
                {
                    "fields": (
                        "role",
                        "domain_permissions",
                        "request_permissions",
                        "member_permissions",
                    )
                },
            ),
        )

    def _get_direct_permission_fieldsets(self):
        return (
            (None, {"fields": ("user", "portfolio")}),
            (
                "Permissions",
                {
                    "fields": (
                        "role",
                        "domain_permissions",
                        "request_permissions",
                        "member_permissions",
                    )
                },
            ),
        )

    def save_model(self, request, obj, form, change):
        if change or not self._use_invitation_admin(request):
            super().save_model(request, obj, form, change)
            return

        created_permission_and_email_status = self._create_new_permission(request, obj, form)
        if created_permission_and_email_status is None:
            return

        permission, email_was_sent = created_permission_and_email_status
        self._show_portfolio_email_warning(request, email_was_sent)
        self._add_new_permission_success_message(request, permission)

    def _create_new_permission(self, request, obj, form):
        requested_email = self._get_requested_email(obj, form)

        try:
            return create_portfolio_permission_or_invitation(
                email=requested_email,
                portfolio=obj.portfolio,
                requestor=request.user,
                roles=obj.roles,
                additional_permissions=obj.additional_permissions,
                send_email=self._should_send_invitation_email(form),
                permission=obj,
            )
        except Exception as e:
            handle_invitation_exceptions(request, e, requested_email)

        return None

    def _get_requested_email(self, obj, form):
        requested_email = None

        if form:
            requested_email = form.cleaned_data.get("email")

        if not requested_email:
            if obj.user:
                if obj.user.email:
                    requested_email = obj.user.email

        if requested_email:
            requested_email = requested_email.lower()

        return requested_email

    def _should_send_invitation_email(self, form):
        if not form:
            return False

        return bool(form.cleaned_data.get("send_email"))

    def _show_portfolio_email_warning(self, request, email_was_sent):
        if email_was_sent:
            return

        messages.warning(request, "Could not send email notification to existing organization admins.")

    def _add_new_permission_success_message(self, request, obj):
        if not obj.email:
            return

        email = obj.email.lower()
        member_role = ", ".join(obj.get_readable_roles())

        if obj.status == UserPortfolioPermission.Status.INVITED:
            messages.success(request, f"{email} has been invited to {obj.portfolio}. Member role: {member_role}.")
        else:
            messages.success(request, f"{email} has been added to {obj.portfolio}. Member role: {member_role}.")

    def delete_queryset(self, request, queryset):
        """We override the delete method in the model.
        When deleting in DJA, if you select multiple items in a table using checkboxes and apply a delete action
        the model delete does not get called. This method gets called instead.
        This override makes sure our code in the model gets executed in these situations."""
        for obj in queryset:
            obj.delete()  # Calls the overridden delete method on each instance


class UserDomainRoleAdmin(ListHeaderAdmin, ImportExportRegistrarModelAdmin):
    """Custom user domain role admin class."""

    form = UserDomainRoleLegacyForm
    invitation_form = UserDomainRoleForm
    resource_classes = [UserDomainRoleResource]

    class Meta:
        """Contains meta information about this class"""

        model = models.UserDomainRole
        fields = "__all__"

    _meta = Meta()

    # Columns
    list_display = [
        "user_or_email",
        "domain",
        "role",
        "status",
    ]

    orderable_fk_fields = [
        ("domain", "name"),
    ]

    # Search
    search_fields = [
        "user__first_name",
        "user__last_name",
        "user__email",
        "email",
        "domain__name",
        "role",
    ]
    search_help_text = "Search by first name, last name, email, or domain."
    list_filter = ("status",)

    autocomplete_fields = ["user", "domain"]

    change_form_template = "django/admin/user_domain_role_change_form.html"

    # Override for the delete confirmation page on the domain table (bulk delete action)
    delete_selected_confirmation_template = "django/admin/user_domain_role_delete_selected_confirmation.html"

    @admin.display(description="User")
    def user_or_email(self, obj):
        if obj.user:
            return obj.user
        return obj.email

    user_or_email.admin_order_field = ["user__first_name", "user__last_name", "user__email"]  # type: ignore

    def _use_invitation_admin(self, request):
        return flag_is_active(request, "user_domain_role_invitations")

    def message_user(self, request, message, level=messages.INFO, extra_tags="", fail_silently=False):
        # Suppress Django's duplicate success message when adding invitations.
        # Confirm this message text still matches after any Django upgrade.
        if (
            self._use_invitation_admin(request)
            and level == messages.SUCCESS
            and "was added successfully" in str(message)
        ):
            return

        super().message_user(request, message, level, extra_tags, fail_silently)

    def get_form(self, request, obj=None, **kwargs):
        if self._use_invitation_admin(request):
            kwargs["form"] = self.invitation_form

        return super().get_form(request, obj, **kwargs)

    @admin.display(description="Invitation status")
    def invitation_status(self, obj):
        if not obj:
            return "Set on save"

        if obj.status:
            return obj.get_status_display()

        return "Set on save"

    def get_readonly_fields(self, request, obj=None):
        if not self._use_invitation_admin(request):
            return super().get_readonly_fields(request, obj)

        if obj:
            return [
                "email",
                "role",
                "status",
                "invited_by",
                "invited_at",
                "accepted_at",
                "revoked_at",
                "revocation_reason",
            ]
        return ["invitation_status"]

    def get_fieldsets(self, request, obj=None):
        if not self._use_invitation_admin(request):
            return self._get_direct_role_fieldsets()

        if obj:
            return (
                (None, {"fields": ("user", "email", "domain", "role", "status")}),
                (
                    "Invitation details",
                    {
                        "fields": (
                            "invited_by",
                            "invited_at",
                            "accepted_at",
                            "revoked_at",
                            "revocation_reason",
                        )
                    },
                ),
            )
        return ((None, {"fields": ("user", "domain", "invitation_status", "send_email")}),)

    def _get_direct_role_fieldsets(self):
        return ((None, {"fields": ("user", "domain", "role")}),)

    def response_add(self, request, obj, post_url_continue=None):
        storage = get_messages(request)
        has_errors = any(message.level_tag in ["error"] for message in storage)

        if has_errors:
            ModelForm = self.get_form(request, obj=obj)
            form = ModelForm(instance=obj)
            admin_form = AdminForm(
                form,
                list(self.get_fieldsets(request, obj)),
                self.get_prepopulated_fields(request, obj),
                self.get_readonly_fields(request, obj),
                model_admin=self,
            )
            media = self.media + form.media

            opts = obj._meta
            change_form_context = {
                **self.admin_site.each_context(request),
                "title": f"Add {opts.verbose_name}",
                "opts": opts,
                "original": obj,
                "save_as": self.save_as,
                "has_change_permission": self.has_change_permission(request, obj),
                "add": True,
                "change": False,
                "is_popup": False,
                "inline_admin_formsets": [],
                "save_on_top": self.save_on_top,
                "show_delete": self.has_delete_permission(request, obj),
                "obj": obj,
                "adminform": admin_form,
                "media": media,
                "errors": None,
            }
            return self.render_change_form(
                request,
                context=change_form_context,
                add=True,
                change=False,
                obj=obj,
            )

        response = super().response_add(request, obj, post_url_continue)

        for message in storage:
            messages.add_message(request, message.level, message.message)

        return response

    def save_model(self, request, obj, form, change):
        if change or not self._use_invitation_admin(request):
            super().save_model(request, obj, form, change)
            return

        created_role_and_email_status = self._create_new_role(request, obj, form)
        if created_role_and_email_status is None:
            return

        role, email_was_sent = created_role_and_email_status
        self._show_domain_email_warning(request, email_was_sent)
        self._add_new_role_success_message(request, role)

    def _create_new_role(self, request, obj, form):
        requested_email = self._get_requested_email(obj, form)

        try:
            requested_user = get_requested_user(requested_email) if requested_email else None
            member_of_a_different_org = self._save_portfolio_membership(
                request,
                obj.domain,
                requested_email,
                requested_user,
                form,
            )

            return create_domain_role_or_invitation(
                email=requested_email,
                domain=obj.domain,
                requestor=request.user,
                role=obj.role,
                send_email=self._should_send_invitation_email(form),
                is_member_of_different_org=member_of_a_different_org,
                domain_role=obj,
            )
        except Exception as e:
            handle_invitation_exceptions(request, e, requested_email)

        return None

    def _save_portfolio_membership(self, request, domain, requested_email, requested_user, form):
        try:
            domain_org = getattr(domain.domain_info, "portfolio", None)
        except ObjectDoesNotExist:
            domain_org = None
        member_of_a_different_org = None
        member_of_this_org = None

        if domain_org is not None:
            member_of_a_different_org, member_of_this_org = get_org_membership(
                domain_org,
                requested_email,
                requested_user,
            )

        if not self._should_create_portfolio_membership(
            request,
            domain_org,
            member_of_a_different_org,
            member_of_this_org,
        ):
            return member_of_a_different_org

        send_email = self._will_send_invitation_email(form, requested_user)
        if self._use_portfolio_permission_invitation_admin(request):
            create_portfolio_permission_or_invitation(
                email=requested_email,
                portfolio=domain_org,
                requestor=request.user,
                roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER],
                send_email=send_email,
            )
        else:
            if send_email:
                send_portfolio_invitation_email(
                    email=requested_email,
                    requestor=request.user,
                    portfolio=domain_org,
                    is_admin_invitation=False,
                )
            portfolio_invitation, _ = PortfolioInvitation.objects.get_or_create(
                email=requested_email,
                portfolio=domain_org,
                roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER],
            )
            if requested_user is not None:
                portfolio_invitation.retrieve()
                portfolio_invitation.save()
        messages.success(request, f"{requested_email} has been invited to become a member of {domain_org}")

        return member_of_a_different_org

    def _use_portfolio_permission_invitation_admin(self, request):
        return flag_is_active(request, "user_portfolio_permission_invitations")

    def _should_create_portfolio_membership(
        self,
        request,
        domain_org,
        member_of_a_different_org,
        member_of_this_org,
    ):
        if domain_org is None:
            return False

        if member_of_this_org:
            return False

        if member_of_a_different_org and not flag_is_active(request, "multiple_portfolios"):
            return False

        return True

    def _get_requested_email(self, obj, form):
        requested_email = None

        if form:
            requested_email = form.cleaned_data.get("email")

        if not requested_email:
            if obj.user:
                if obj.user.email:
                    requested_email = obj.user.email

        if requested_email:
            requested_email = requested_email.lower()

        return requested_email

    def _should_send_invitation_email(self, form):
        if not form:
            return False

        return bool(form.cleaned_data.get("send_email"))

    def _will_send_invitation_email(self, form, user):
        if user is None:
            return True

        return self._should_send_invitation_email(form)

    def _show_domain_email_warning(self, request, email_was_sent):
        if email_was_sent:
            return

        messages.warning(request, "Could not send email notification to existing domain managers.")

    def _add_new_role_success_message(self, request, obj):
        if not obj.email:
            return

        email = obj.email.lower()

        if obj.status == UserDomainRole.Status.INVITED:
            messages.success(request, f"{email} has been invited to the domain: {obj.domain}")
        else:
            messages.success(request, f"{email} has been added to the domain: {obj.domain}")

    # Fixes a bug where non-superusers are redirected to the main page
    def delete_view(self, request, object_id, extra_context=None):
        """Custom delete_view implementation that specifies redirect behaviour"""
        self.delete_confirmation_template = "django/admin/user_domain_role_delete_confirmation.html"
        response = super().delete_view(request, object_id, extra_context)

        if isinstance(response, HttpResponseRedirect) and not request.user.has_perm("registrar.full_access_permission"):
            url = reverse("admin:registrar_userdomainrole_changelist")
            return redirect(url)
        else:
            return response

    # User Domain manager [email] is manager on domain [domain name] ->
    # Domain manager [email] on [domain name]
    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        if extra_context is None:
            extra_context = {}

        if object_id:
            obj = self.get_object(request, object_id)
            if obj:
                email = obj.user.email if obj.user else obj.email
                domain_name = obj.domain.name
                extra_context["subtitle"] = f"Domain manager {email} on {domain_name}"

        return super().changeform_view(request, object_id, form_url, extra_context=extra_context)


class BaseInvitationAdmin(ListHeaderAdmin):
    """Base class for admin classes which will customize save_model and send email invitations
    on model adds, and require custom handling of forms and form errors."""

    def response_add(self, request, obj, post_url_continue=None):
        """
        Override response_add to handle rendering when exceptions are raised during add model.

        Normal flow on successful save_model on add is to redirect to changelist_view.
        If there are errors, flow is modified to instead render change form.
        """
        # store current messages from request in storage so that they are preserved throughout the
        # method, as some flows remove and replace all messages, and so we store here to retrieve
        # later
        storage = get_messages(request)
        # Check if there are any error messages in the `messages` framework
        # error messages stop the workflow; other message levels allow flow to continue as normal
        has_errors = any(message.level_tag in ["error"] for message in storage)

        if has_errors:
            # Re-render the change form if there are errors or warnings
            # Prepare context for rendering the change form

            # Get the model form
            ModelForm = self.get_form(request, obj=obj)
            form = ModelForm(instance=obj)

            # Create an AdminForm instance
            admin_form = AdminForm(
                form,
                list(self.get_fieldsets(request, obj)),
                self.get_prepopulated_fields(request, obj),
                self.get_readonly_fields(request, obj),
                model_admin=self,
            )
            media = self.media + form.media

            opts = obj._meta
            change_form_context = {
                **self.admin_site.each_context(request),  # Add admin context
                "title": f"Add {opts.verbose_name}",
                "opts": opts,
                "original": obj,
                "save_as": self.save_as,
                "has_change_permission": self.has_change_permission(request, obj),
                "add": True,  # Indicate this is an "Add" form
                "change": False,  # Indicate this is not a "Change" form
                "is_popup": False,
                "inline_admin_formsets": [],
                "save_on_top": self.save_on_top,
                "show_delete": self.has_delete_permission(request, obj),
                "obj": obj,
                "adminform": admin_form,  # Pass the AdminForm instance
                "media": media,
                "errors": None,
            }
            return self.render_change_form(
                request,
                context=change_form_context,
                add=True,
                change=False,
                obj=obj,
            )

        response = super().response_add(request, obj, post_url_continue)

        # Re-add all messages from storage after `super().response_add`
        # as super().response_add resets the success messages in request
        for message in storage:
            messages.add_message(request, message.level, message.message)

        return response


class DomainInvitationForm(forms.ModelForm):
    class Meta:
        model = models.DomainInvitation
        fields = ["email", "domain", "status"]  # only show these


class DomainInvitationAdmin(BaseInvitationAdmin):
    """Custom domain invitation admin class."""

    class Meta:
        model = models.DomainInvitation
        fields = "__all__"

    _meta = Meta()

    form = DomainInvitationForm

    # Columns
    list_display = [
        "email",
        "domain",
        "status",
    ]

    # Search
    search_fields = [
        "email",
        "domain__name",
    ]

    # Filters
    list_filter = ("status",)

    search_help_text = "Search by email or domain."

    # Mark the FSM field 'status' as readonly
    # to allow admin users to create Domain Invitations
    # without triggering the FSM Transition Not Allowed
    # error.
    readonly_fields = ["status"]

    autocomplete_fields = ["domain"]

    change_form_template = "django/admin/domain_invitation_change_form.html"
    # Override for the delete confirmation page on the domain table (bulk delete action)
    delete_selected_confirmation_template = "django/admin/domain_invitation_delete_selected_confirmation.html"

    def get_annotated_queryset(self, queryset):
        return queryset.annotate(
            converted_organization_type=Case(
                # When portfolio is present, use its value instead
                When(
                    domain__domain_info__portfolio__isnull=False,
                    then=F("domain__domain_info__portfolio__organization_type"),
                ),
                # Otherwise, return the natively assigned value
                default=F("domain__domain_info__organization_type"),
            ),
            converted_federal_type=Case(
                # When portfolio is present, use its value instead
                When(
                    Q(domain__domain_info__portfolio__isnull=False)
                    & Q(domain__domain_info__portfolio__federal_agency__isnull=False),
                    then=F("domain__domain_info__portfolio__federal_agency__federal_type"),
                ),
                # Otherwise, return the federal agency's federal_type
                default=F("domain__domain_info__federal_agency__federal_type"),
            ),
        )

    def get_queryset(self, request):
        """Restrict queryset based on user permissions."""
        qs = super().get_queryset(request)

        # Check if user is in OMB analysts group
        if request.user.groups.filter(name="omb_analysts_group").exists():
            annotated_qs = self.get_annotated_queryset(qs)
            return annotated_qs.filter(
                converted_organization_type=DomainRequest.OrganizationChoices.FEDERAL,
                converted_federal_type=BranchChoices.EXECUTIVE,
            )

        return qs  # Return full queryset if the user doesn't have the restriction

    def has_view_permission(self, request, obj=None):
        """Restrict view permissions based on group membership and model attributes."""
        if request.user.has_perm("registrar.full_access_permission"):
            return True
        if obj:
            if request.user.groups.filter(name="omb_analysts_group").exists():
                return (
                    obj.domain.domain_info.converted_organization_type == DomainRequest.OrganizationChoices.FEDERAL
                    and obj.domain.domain_info.converted_federal_type == BranchChoices.EXECUTIVE
                )
        return super().has_view_permission(request, obj)

    # Select domain invitations to change -> Domain invitations
    def changelist_view(self, request, extra_context=None):
        if extra_context is None:
            extra_context = {}
        extra_context["tabtitle"] = "Domain invitations"
        # Get the filtered values
        return super().changelist_view(request, extra_context=extra_context)

    def change_view(self, request, object_id, form_url="", extra_context=None):
        """Override the change_view to add the invitation obj for the change_form_object_tools template"""

        if extra_context is None:
            extra_context = {}

        # Get the domain invitation object
        invitation = get_object_or_404(DomainInvitation, id=object_id)
        extra_context["invitation"] = invitation

        if request.method == "POST" and "cancel_invitation" in request.POST:
            if invitation.status == DomainInvitation.DomainInvitationStatus.INVITED:
                invitation.cancel_invitation()
                invitation.save(update_fields=["status"])
                messages.success(request, _("Invitation canceled successfully."))

                # Redirect back to the change view
                return redirect(reverse("admin:registrar_domaininvitation_change", args=[object_id]))

        return super().change_view(request, object_id, form_url, extra_context)

    def delete_view(self, request, object_id, extra_context=None):
        """
        Custom delete_view to perform additional actions or customize the template.
        """
        # Set the delete template to a custom one
        self.delete_confirmation_template = "django/admin/domain_invitation_delete_confirmation.html"
        response = super().delete_view(request, object_id, extra_context=extra_context)

        return response

    def save_model(self, request, obj, form, change):
        """
        Override the save_model method.

        On creation of a new domain invitation, attempt to retrieve the invitation,
        which will be successful if a single User exists for that email; otherwise, will
        just continue to create the invitation.
        """
        if not change:
            domain = obj.domain
            domain_org = getattr(domain.domain_info, "portfolio", None)
            obj.email = obj.email.lower()
            requested_email = obj.email
            requestor = request.user

            try:
                # Look up a user with that email
                requested_user = get_requested_user(requested_email)
                member_of_a_different_org, member_of_this_org = get_org_membership(
                    domain_org, requested_email, requested_user
                )

                if (
                    (flag_is_active(request, "multiple_portfolios") or not member_of_a_different_org)
                    and domain_org is not None
                    and not member_of_this_org
                ):
                    send_portfolio_invitation_email(
                        email=requested_email, requestor=requestor, portfolio=domain_org, is_admin_invitation=False
                    )
                    portfolio_invitation, _ = PortfolioInvitation.objects.get_or_create(
                        email=requested_email,
                        portfolio=domain_org,
                        roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER],
                    )
                    # if user exists for email, immediately retrieve portfolio invitation upon creation
                    if requested_user is not None:
                        portfolio_invitation.retrieve(user=requested_user)
                        portfolio_invitation.save()
                    messages.success(request, f"{requested_email} has been invited to become a member of {domain_org}")

                if not send_domain_invitation_email(
                    email=requested_email,
                    requestor=requestor,
                    domains=domain,
                    is_member_of_different_org=member_of_a_different_org,
                    requested_user=requested_user,
                ):
                    messages.warning(request, "Could not send email notification to existing domain managers.")
                if requested_user is not None:
                    # Domain Invitation creation for an existing User
                    obj.retrieve(user=requested_user)
                # Call the parent save method to save the object
                super().save_model(request, obj, form, change)
                messages.success(request, f"{requested_email} has been invited to the domain: {domain}")
            except Exception as e:
                handle_invitation_exceptions(request, e, requested_email)
                return
        else:
            # Call the parent save method to save the object
            super().save_model(request, obj, form, change)


class PortfolioInvitationAdmin(BaseInvitationAdmin):
    """Custom portfolio invitation admin class."""

    form = PortfolioInvitationForm

    class Meta:
        model = models.PortfolioInvitation
        fields = "__all__"

    _meta = Meta()

    # Columns
    list_display = [
        "email",
        "portfolio",
        "get_roles",
        "status",
    ]

    # Search
    search_fields = [
        "email",
        "portfolio__organization_name",
    ]

    # Filters
    list_filter = ("status",)

    search_help_text = "Search by email or portfolio."

    # Mark the FSM field 'status' as readonly
    # to allow admin users to create Domain Invitations
    # without triggering the FSM Transition Not Allowed
    # error.
    readonly_fields = ["status"]

    autocomplete_fields = ["portfolio"]

    change_form_template = "django/admin/portfolio_invitation_change_form.html"
    delete_confirmation_template = "django/admin/portfolio_invitation_delete_confirmation.html"
    delete_selected_confirmation_template = "django/admin/portfolio_invitation_delete_selected_confirmation.html"

    def get_roles(self, obj):
        readable_roles = obj.get_readable_roles()
        return ", ".join(readable_roles)

    get_roles.short_description = "Member role"  # type: ignore

    def display_error_msgs(self, request, email, permission_exists, invitation_exists):
        if permission_exists:
            messages.error(request, f"{email} is already a member of this organization.")
        elif invitation_exists:
            messages.error(request, f"{email} has an existing invitation.")

    def save_model(self, request, obj, form, change):
        """
        Override the save_model method.

        Only send email on creation of the PortfolioInvitation object. Not on updates.
        Emails sent to requested user / email.
        When exceptions are raised, return without saving model.
        """
        try:
            portfolio = obj.portfolio
            obj.email = obj.email.lower()
            requested_email = obj.email
            requestor = request.user
            is_admin_invitation = UserPortfolioRoleChoices.ORGANIZATION_ADMIN in obj.roles
            if not change:  # Only send email if this is a new PortfolioInvitation (creation)
                # Look up a user with that email
                requested_user = get_requested_user(requested_email)

                permission_exists = UserPortfolioPermission.objects.filter(
                    user__email__iexact=requested_email, portfolio=portfolio, user__email__isnull=False
                ).exists()

                invitation_exists = PortfolioInvitation.objects.filter(
                    email__iexact=requested_email,
                    portfolio=portfolio,
                    status=PortfolioInvitation.PortfolioInvitationStatus.INVITED,
                ).exists()
                if not permission_exists and not invitation_exists:
                    # if permission does not exist and invitation
                    # does not exist for a user with requested_email, send email
                    if not send_portfolio_invitation_email(
                        email=requested_email,
                        requestor=requestor,
                        portfolio=portfolio,
                        is_admin_invitation=is_admin_invitation,
                    ):
                        messages.warning(request, "Could not send email notification to existing organization admins.")
                    # if user exists for email, immediately retrieve portfolio invitation upon creation
                    if requested_user is not None:
                        obj.retrieve(user=requested_user)
                    messages.success(request, f"{requested_email} has been invited to this organization.")
                else:
                    return self.display_error_msgs(request, requested_email, permission_exists, invitation_exists)
            else:  # Handle the case when updating an existing PortfolioInvitation
                # Retrieve the existing object from the database
                existing_obj = PortfolioInvitation.objects.get(pk=obj.pk)

                # Check if the previous roles did NOT include ORGANIZATION_ADMIN
                # and the new roles DO include ORGANIZATION_ADMIN
                was_not_admin = UserPortfolioRoleChoices.ORGANIZATION_ADMIN not in existing_obj.roles
                # Check also if status is INVITED, ignore role changes for other statuses
                is_invited = obj.status == PortfolioInvitation.PortfolioInvitationStatus.INVITED

                if was_not_admin and is_admin_invitation and is_invited:
                    # send email to existing portfolio admins if new admin
                    if not send_portfolio_admin_addition_emails(
                        email=requested_email,
                        requestor=requestor,
                        portfolio=portfolio,
                    ):
                        messages.warning(request, "Could not send email notification to existing organization admins.")
        except Exception as e:
            # when exception is raised, handle and do not save the model
            handle_invitation_exceptions(request, e, requested_email)
            return
        # Call the parent save method to save the object
        super().save_model(request, obj, form, change)

    def delete_queryset(self, request, queryset):
        """We override the delete method in the model.
        When deleting in DJA, if you select multiple items in a table using checkboxes and apply a delete action,
        the model delete does not get called. This method gets called instead.
        This override makes sure our code in the model gets executed in these situations."""
        for obj in queryset:
            obj.delete()  # Calls the overridden delete method on each instance


class DomainInformationResource(resources.ModelResource):
    """defines how each field in the referenced model should be mapped to the corresponding fields in the
    import/export file"""

    class Meta:
        model = models.DomainInformation


class DomainInformationAdmin(ListHeaderAdmin, ImportExportRegistrarModelAdmin):
    """Customize domain information admin class."""

    class OrgTypeFilter(admin.SimpleListFilter):
        """Custom Generic Organization filter that accomodates portfolio feature.
        If we have a portfolio, use the portfolio's organization.  If not, use the
        organization in the Domain Information object."""

        title = "organization type"
        parameter_name = "converted_org_types"

        def lookups(self, request, model_admin):
            # Annotate the queryset to avoid Python-side iteration
            queryset = (
                DomainInformation.objects.annotate(
                    converted_org_type=Case(
                        When(portfolio__organization_type__isnull=False, then="portfolio__organization_type"),
                        When(portfolio__isnull=True, organization_type__isnull=False, then="organization_type"),
                        default=Value(""),
                        output_field=CharField(),
                    )
                )
                .values_list("converted_org_type", flat=True)
                .distinct()
            )

            # Filter out empty results and return sorted list of unique values
            return sorted([(org, DomainRequest.OrganizationChoices.get_org_label(org)) for org in queryset if org])

        def queryset(self, request, queryset):
            if self.value():
                return queryset.filter(
                    Q(portfolio__organization_type=self.value())
                    | Q(portfolio__isnull=True, organization_type=self.value())
                )
            return queryset

    resource_classes = [DomainInformationResource]

    form = DomainInformationAdminForm

    # Customize column header text
    @admin.display(description=_("Org Type"))
    def converted_organization_type(self, obj):
        return obj.converted_organization_type_display

    # Columns
    list_display = [
        "domain",
        "converted_organization_type",
        "created_at",
    ]

    orderable_fk_fields = [("domain", "name")]

    # Define methods to display fields from the related portfolio
    def portfolio_senior_official(self, obj) -> Optional[SeniorOfficial]:
        return obj.portfolio.senior_official if obj.portfolio and obj.portfolio.senior_official else None

    portfolio_senior_official.short_description = "Senior official"  # type: ignore

    def portfolio_organization_type(self, obj):
        return (
            DomainRequest.OrganizationChoices.get_org_label(obj.portfolio.organization_type)
            if obj.portfolio and obj.portfolio.organization_type
            else "-"
        )

    portfolio_organization_type.short_description = "Organization type"  # type: ignore

    def portfolio_federal_type(self, obj):
        return (
            BranchChoices.get_branch_label(obj.portfolio.federal_type)
            if obj.portfolio and obj.portfolio.federal_type
            else "-"
        )

    portfolio_federal_type.short_description = "Federal type"  # type: ignore

    def portfolio_organization_name(self, obj):
        return obj.portfolio.organization_name if obj.portfolio else ""

    portfolio_organization_name.short_description = "Organization name"  # type: ignore

    def portfolio_federal_agency(self, obj):
        return obj.portfolio.federal_agency if obj.portfolio else ""

    portfolio_federal_agency.short_description = "Federal agency"  # type: ignore

    def portfolio_state_territory(self, obj):
        return obj.portfolio.state_territory if obj.portfolio else ""

    portfolio_state_territory.short_description = "State, territory, or military post"  # type: ignore

    def portfolio_address_line1(self, obj):
        return obj.portfolio.address_line1 if obj.portfolio else ""

    portfolio_address_line1.short_description = "Address line 1"  # type: ignore

    def portfolio_address_line2(self, obj):
        return obj.portfolio.address_line2 if obj.portfolio else ""

    portfolio_address_line2.short_description = "Address line 2"  # type: ignore

    def portfolio_city(self, obj):
        return obj.portfolio.city if obj.portfolio else ""

    portfolio_city.short_description = "City"  # type: ignore

    def portfolio_zipcode(self, obj):
        return obj.portfolio.zipcode if obj.portfolio else ""

    portfolio_zipcode.short_description = "Zip code"  # type: ignore

    def portfolio_urbanization(self, obj):
        return obj.portfolio.urbanization if obj.portfolio else ""

    portfolio_urbanization.short_description = "Urbanization"  # type: ignore

    # Filters
    list_filter = [OrgTypeFilter]

    # Search
    search_fields = [
        "domain__name",
    ]
    search_help_text = "Search by domain."

    fieldsets = [
        (
            None,
            {
                "fields": [
                    "domain_request",
                    "notes",
                ]
            },
        ),
        (
            "Requested by",
            {
                "fields": [
                    "portfolio",
                    "sub_organization",
                    "requester",
                ]
            },
        ),
        (".gov domain", {"fields": ["domain"]}),
        (
            "Contacts",
            {
                "fields": [
                    "senior_official",
                    "portfolio_senior_official",
                    "other_contacts",
                    "no_other_contacts_rationale",
                    "cisa_representative_first_name",
                    "cisa_representative_last_name",
                    "cisa_representative_email",
                ]
            },
        ),
        ("Background info", {"fields": ["anything_else"]}),
        (
            "Type of organization",
            {
                "fields": [
                    "organization_type",
                ]
            },
        ),
        (
            "Show details",
            {
                "classes": ["collapse--dgfieldset"],
                "description": "Extends type of organization",
                "fields": [
                    "federal_type",
                    "federal_agency",
                    "tribe_name",
                    "federally_recognized_tribe",
                    "state_recognized_tribe",
                    "about_your_organization",
                ],
            },
        ),
        (
            "Organization name and mailing address",
            {
                "fields": [
                    "organization_name",
                    "state_territory",
                ]
            },
        ),
        (
            "Show details",
            {
                "classes": ["collapse--dgfieldset"],
                "description": "Extends organization name and mailing address",
                "fields": [
                    "address_line1",
                    "address_line2",
                    "city",
                    "zipcode",
                    "urbanization",
                ],
            },
        ),
        # the below three sections are for portfolio fields
        (
            "Type of organization",
            {
                "fields": [
                    "portfolio_organization_type",
                    "portfolio_federal_type",
                ]
            },
        ),
        (
            "Organization name and mailing address",
            {
                "fields": [
                    "portfolio_organization_name",
                    "portfolio_federal_agency",
                ]
            },
        ),
        (
            "Show details",
            {
                "classes": ["collapse--dgfieldset"],
                "description": "Extends organization name and mailing address",
                "fields": [
                    "portfolio_state_territory",
                    "portfolio_address_line1",
                    "portfolio_address_line2",
                    "portfolio_city",
                    "portfolio_zipcode",
                    "portfolio_urbanization",
                ],
            },
        ),
    ]

    # Readonly fields for analysts and superusers
    readonly_fields = (
        "portfolio_senior_official",
        "portfolio_organization_type",
        "portfolio_federal_type",
        "portfolio_organization_name",
        "portfolio_federal_agency",
        "portfolio_state_territory",
        "portfolio_address_line1",
        "portfolio_address_line2",
        "portfolio_city",
        "portfolio_zipcode",
        "portfolio_urbanization",
        "other_contacts",
    )

    # Read only that we'll leverage for CISA Analysts
    analyst_readonly_fields = [
        "federal_agency",
        "requester",
        "type_of_work",
        "more_organization_information",
        "domain",
        "domain_request",
        "no_other_contacts_rationale",
        "anything_else",
        "is_policy_acknowledged",
    ]

    # Read only that we'll leverage for OMB Analysts
    omb_analyst_readonly_fields = [
        "federal_agency",
        "requester",
        "about_your_organization",
        "anything_else",
        "cisa_representative_first_name",
        "cisa_representative_last_name",
        "cisa_representative_email",
        "domain_request",
        "notes",
        "senior_official",
        "organization_type",
        "organization_name",
        "state_territory",
        "address_line1",
        "address_line2",
        "city",
        "zipcode",
        "urbanization",
        "portfolio_organization_type",
        "portfolio_federal_type",
        "portfolio_organization_name",
        "portfolio_federal_agency",
        "portfolio_state_territory",
        "portfolio_address_line1",
        "portfolio_address_line2",
        "portfolio_city",
        "portfolio_zipcode",
        "portfolio_urbanization",
        "federal_type",
        "federal_agency",
        "tribe_name",
        "federally_recognized_tribe",
        "state_recognized_tribe",
        "about_your_organization",
        "portfolio",
        "sub_organization",
    ]

    # For each filter_horizontal, init in admin js initFilterHorizontalWidget
    # to activate the edit/delete/view buttons
    filter_horizontal = ("other_contacts",)

    autocomplete_fields = [
        "requester",
        "domain_request",
        "senior_official",
        "domain",
        "portfolio",
        "sub_organization",
    ]

    # Table ordering
    ordering = ["domain__name"]

    change_form_template = "django/admin/domain_information_change_form.html"

    def get_readonly_fields(self, request, obj=None):
        """Set the read-only state on form elements.
        We have 1 conditions that determine which fields are read-only:
        admin user permissions.
        """

        readonly_fields = list(self.readonly_fields)

        if request.user.has_perm("registrar.full_access_permission"):
            return readonly_fields
        # Return restrictive Read-only fields for OMB analysts
        if request.user.groups.filter(name="omb_analysts_group").exists():
            readonly_fields.extend([field for field in self.omb_analyst_readonly_fields])
            return readonly_fields
        # Return restrictive Read-only fields for analysts and
        # users who might not belong to groups
        readonly_fields.extend([field for field in self.analyst_readonly_fields])
        return readonly_fields  # Read-only fields for analysts

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        """Customize the behavior of formfields with foreign key relationships. This will customize
        the behavior of selects. Customized behavior includes sorting of objects in list."""
        # TODO #2571
        # Remove this check on senior_official if this underlying model changes from
        # "Contact" to "SeniorOfficial" or if we refactor AdminSortFields.
        # Removing this will cause the list on django admin to return SeniorOffical
        # objects rather than Contact objects.
        use_sort = db_field.name != "senior_official"
        return super().formfield_for_foreignkey(db_field, request, use_admin_sort_fields=use_sort, **kwargs)

    def get_annotated_queryset(self, queryset):
        return queryset.annotate(
            conv_organization_type=Case(
                # When portfolio is present, use its value instead
                When(portfolio__isnull=False, then=F("portfolio__organization_type")),
                # Otherwise, return the natively assigned value
                default=F("organization_type"),
            ),
            conv_federal_type=Case(
                # When portfolio is present, use its value instead
                When(
                    Q(portfolio__isnull=False) & Q(portfolio__federal_agency__isnull=False),
                    then=F("portfolio__federal_agency__federal_type"),
                ),
                # Otherwise, return the federal_type from federal agency
                default=F("federal_agency__federal_type"),
            ),
        )

    def get_queryset(self, request):
        """Custom get_queryset to filter by portfolio if portfolio is in the
        request params."""
        qs = super().get_queryset(request)
        # Check if user is in OMB analysts group
        if request.user.groups.filter(name="omb_analysts_group").exists():
            annotated_qs = self.get_annotated_queryset(qs)
            return annotated_qs.filter(
                conv_organization_type=DomainRequest.OrganizationChoices.FEDERAL,
                conv_federal_type=BranchChoices.EXECUTIVE,
            )
        return qs


class DomainRequestResource(FsmModelResource):
    """defines how each field in the referenced model should be mapped to the corresponding fields in the
    import/export file"""

    class Meta:
        model = models.DomainRequest


class DomainRequestAdmin(ListHeaderAdmin, ImportExportRegistrarModelAdmin):
    """Custom domain requests admin class."""

    resource_classes = [DomainRequestResource]

    form = DomainRequestAdminForm
    change_form_template = "django/admin/domain_request_change_form.html"

    # ------ Filters ------
    # Define custom filters
    class StatusListFilter(MultipleChoiceListFilter):
        """Custom status filter which is a multiple choice filter"""

        title = "status"
        parameter_name = "status__in"

        template = "django/admin/multiple_choice_list_filter.html"

        def lookups(self, request, model_admin):
            return DomainRequest.DomainRequestStatus.choices

    class OrgTypeFilter(admin.SimpleListFilter):
        """Custom Generic Organization filter that accomodates portfolio feature.
        If we have a portfolio, use the portfolio's organization.  If not, use the
        organization in the Domain Request object."""

        title = "organization type"
        parameter_name = "converted_org_types"

        def lookups(self, request, model_admin):
            # Annotate the queryset to avoid Python-side iteration
            queryset = (
                DomainRequest.objects.annotate(
                    converted_org_type=Case(
                        When(portfolio__organization_type__isnull=False, then="portfolio__organization_type"),
                        When(portfolio__isnull=True, organization_type__isnull=False, then="organization_type"),
                        default=Value(""),
                        output_field=CharField(),
                    )
                )
                .values_list("converted_org_type", flat=True)
                .distinct()
            )

            # Filter out empty results and return sorted list of unique values
            return sorted([(org, DomainRequest.OrganizationChoices.get_org_label(org)) for org in queryset if org])

        def queryset(self, request, queryset):
            if self.value():
                return queryset.filter(
                    Q(portfolio__organization_type=self.value())
                    | Q(portfolio__isnull=True, organization_type=self.value())
                )
            return queryset

    class FederalTypeFilter(admin.SimpleListFilter):
        """Custom Federal Type filter that accomodates portfolio feature.
        If we have a portfolio, use the portfolio's federal type.  If not, use the
        organization in the Domain Request object's federal agency."""

        title = "federal type"
        parameter_name = "converted_federal_types"

        def lookups(self, request, model_admin):
            """
            1. Search for existing federal type
            2. Then search for federal type from associated portfolio
            3. Then search for federal type from associated federal agency
            """
            queryset = (
                DomainRequest.objects.annotate(
                    converted_federal_type=Case(
                        When(federal_type__isnull=False, then=F("federal_type")),
                        When(
                            portfolio__federal_agency__federal_type__isnull=False,
                            then=F("portfolio__federal_agency__federal_type"),
                        ),
                        When(
                            federal_agency__federal_type__isnull=False,
                            then=F("federal_agency__federal_type"),
                        ),
                        default=Value(""),
                        output_field=CharField(),
                    )
                )
                .values_list("converted_federal_type", flat=True)
                .distinct()
            )

            return sorted(
                [
                    (federal_type, BranchChoices.get_branch_label(federal_type))
                    for federal_type in queryset
                    if federal_type
                ]
            )

        def queryset(self, request, queryset):
            if self.value():
                return queryset.filter(
                    Q(federal_type=self.value())
                    | Q(portfolio__federal_agency__federal_type=self.value())
                    | Q(federal_agency__federal_type=self.value())
                )
            return queryset

    class InvestigatorFilter(admin.SimpleListFilter):
        """Custom investigator filter that only displays users with the manager role"""

        title = "analyst"
        # Match the old param name to avoid unnecessary refactoring
        parameter_name = "investigator__id__exact"

        def lookups(self, request, model_admin):
            """Lookup reimplementation, gets users of is_staff.
            Returns a list of tuples consisting of (user.id, user)
            """
            # Select all investigators that are staff, then order by name and email
            privileged_users = (
                DomainRequest.objects.select_related("investigator")
                .filter(investigator__is_staff=True)
                .order_by("investigator__first_name", "investigator__last_name", "investigator__email")
            )

            # Annotate the full name and return a values list that lookups can use
            privileged_users_annotated = (
                privileged_users.annotate(
                    full_name=Coalesce(
                        Concat(
                            "investigator__first_name", Value(" "), "investigator__last_name", output_field=CharField()
                        ),
                        "investigator__email",
                        output_field=CharField(),
                    )
                )
                .values_list("investigator__id", "full_name")
                .distinct()
            )

            return privileged_users_annotated

        def queryset(self, request, queryset):
            """Custom queryset implementation, filters by investigator"""
            if self.value() is None:
                return queryset
            else:
                return queryset.filter(investigator__id__exact=self.value())

    class PortfolioFilter(admin.SimpleListFilter):
        """Define a custom filter for portfolio"""

        title = _("portfolio")
        parameter_name = "portfolio__isnull"

        def lookups(self, request, model_admin):
            return (
                ("1", _("Yes")),
                ("0", _("No")),
            )

        def queryset(self, request, queryset):
            if self.value() == "1":
                return queryset.filter(Q(portfolio__isnull=False))
            if self.value() == "0":
                return queryset.filter(Q(portfolio__isnull=True))

    @admin.display(description=_("Requested Domain"))
    def custom_requested_domain(self, obj):
        # Show different icons based on `status`
        text = obj.requested_domain
        if obj.portfolio:
            return format_html(
                f'<img class="padding-right-05" src="/public/admin/img/icon-yes.svg" aria-hidden="true">{escape(text)}'
            )
        return text

    custom_requested_domain.admin_order_field = "requested_domain__name"  # type: ignore

    # ------ Converted fields ------
    # These fields map to @Property methods and
    # require these custom definitions to work properly
    @admin.display(description=_("Org Type"))
    def converted_organization_type(self, obj):
        return obj.converted_organization_type_display

    @admin.display(description=_("Organization Name"))
    def converted_organization_name(self, obj):
        # Example: Show different icons based on `status`
        if obj.portfolio:
            url = reverse("admin:registrar_portfolio_change", args=[obj.portfolio.id])
            text = obj.converted_organization_name
            return format_html('<a href="{}">{}</a>', url, text)
        else:
            return obj.converted_organization_name

    @admin.display(description=_("Federal Agency"))
    def converted_federal_agency(self, obj):
        return obj.converted_federal_agency

    @admin.display(description=_("Federal Type"))
    def converted_federal_type(self, obj):
        return obj.converted_federal_type_display

    @admin.display(description=_("City"))
    def converted_city(self, obj):
        return obj.converted_city

    @admin.display(description=_("State/Territory"))
    def converted_state_territory(self, obj):
        return obj.converted_state_territory

    # ------ Portfolio fields ------
    # Define methods to display fields from the related portfolio
    def portfolio_senior_official(self, obj) -> Optional[SeniorOfficial]:
        return obj.portfolio.senior_official if obj.portfolio and obj.portfolio.senior_official else None

    portfolio_senior_official.short_description = "Senior official"  # type: ignore

    def portfolio_organization_type(self, obj):
        return (
            DomainRequest.OrganizationChoices.get_org_label(obj.portfolio.organization_type)
            if obj.portfolio and obj.portfolio.organization_type
            else "-"
        )

    portfolio_organization_type.short_description = "Organization type"  # type: ignore

    def portfolio_federal_type(self, obj):
        return (
            BranchChoices.get_branch_label(obj.portfolio.federal_type)
            if obj.portfolio and obj.portfolio.federal_type
            else "-"
        )

    portfolio_federal_type.short_description = "Federal type"  # type: ignore

    def portfolio_organization_name(self, obj):
        return obj.portfolio.organization_name if obj.portfolio else ""

    portfolio_organization_name.short_description = "Organization name"  # type: ignore

    def portfolio_federal_agency(self, obj):
        return obj.portfolio.federal_agency if obj.portfolio else ""

    portfolio_federal_agency.short_description = "Federal agency"  # type: ignore

    def portfolio_state_territory(self, obj):
        return obj.portfolio.state_territory if obj.portfolio else ""

    portfolio_state_territory.short_description = "State, territory, or military post"  # type: ignore

    def portfolio_address_line1(self, obj):
        return obj.portfolio.address_line1 if obj.portfolio else ""

    portfolio_address_line1.short_description = "Address line 1"  # type: ignore

    def portfolio_address_line2(self, obj):
        return obj.portfolio.address_line2 if obj.portfolio else ""

    portfolio_address_line2.short_description = "Address line 2"  # type: ignore

    def portfolio_city(self, obj):
        return obj.portfolio.city if obj.portfolio else ""

    portfolio_city.short_description = "City"  # type: ignore

    def portfolio_zipcode(self, obj):
        return obj.portfolio.zipcode if obj.portfolio else ""

    portfolio_zipcode.short_description = "Zip code"  # type: ignore

    def portfolio_urbanization(self, obj):
        return obj.portfolio.urbanization if obj.portfolio else ""

    portfolio_urbanization.short_description = "Urbanization"  # type: ignore

    # ------ FEB fields ------

    # This is just a placeholder. This field will be populated in the detail_table_fieldset view.
    # This is not a field that exists on the model.
    def status_history(self, obj):
        return "No changelog to display."

    status_history.short_description = "Status history"  # type: ignore

    # ------ model fields ------
    @admin.display(description=_("analyst"))
    def analyst_as_investigator(self, obj):
        return obj.investigator

    analyst_as_investigator.admin_order_field = ["investigator__first_name", "investigator__last_name"]  # type: ignore

    # Columns
    list_display = [
        "custom_requested_domain",
        "requester",
        "first_submitted_date",
        "last_submitted_date",
        "last_status_update",
        "status",
        "converted_organization_type",
        "converted_organization_name",
        "converted_federal_agency",
        "converted_federal_type",
        "converted_city",
        "converted_state_territory",
        "analyst_as_investigator",
    ]

    orderable_fk_fields = [
        ("requester", ["first_name", "last_name"]),
    ]

    # Filters
    list_filter = (
        PortfolioFilter,
        StatusListFilter,
        OrgTypeFilter,
        FederalTypeFilter,
        "rejection_reason",
        InvestigatorFilter,
    )

    # Search
    # NOTE: converted fields are included in the override for get_search_results
    search_fields = [
        "requested_domain__name",
        "requester__email",
        "requester__first_name",
        "requester__last_name",
    ]
    search_help_text = "Search by domain, requester, or organization name."

    fieldsets = [
        (
            None,
            {
                "fields": [
                    "status_history",
                    "status",
                    "rejection_reason",
                    "rejection_reason_email",
                    "action_needed_reason",
                    "action_needed_reason_email",
                    "approved_domain",
                    "investigator",
                    "notes",
                ]
            },
        ),
        (
            "Requested by",
            {
                "fields": [
                    "portfolio",
                    "sub_organization",
                    "requested_suborganization",
                    "suborganization_city",
                    "suborganization_state_territory",
                    "requester",
                ]
            },
        ),
        (
            ".gov domain",
            {
                "fields": [
                    "requested_domain",
                    "alternative_domains",
                    "feb_naming_requirements_details",
                ]
            },
        ),
        (
            "Contacts",
            {
                "fields": [
                    "senior_official",
                    "portfolio_senior_official",
                    "other_contacts",
                    "no_other_contacts_rationale",
                    "cisa_representative_first_name",
                    "cisa_representative_last_name",
                    "cisa_representative_email",
                ]
            },
        ),
        (
            "Background info",
            {
                "fields": [
                    "feb_purpose_choice",
                    "purpose",
                    "time_frame_details",
                    "interagency_initiative_details",
                    "anything_else",
                    "current_websites",
                ]
            },
        ),
        (
            "Type of organization",
            {
                "fields": [
                    "organization_type",
                ]
            },
        ),
        (
            "Show details",
            {
                "classes": ["collapse--dgfieldset"],
                "description": "Extends type of organization",
                "fields": [
                    "federal_type",
                    "federal_agency",
                    "tribe",
                    "tribe_recognition",
                    "tribe_name",
                    "federally_recognized_tribe",
                    "state_recognized_tribe",
                    "about_your_organization",
                ],
            },
        ),
        (
            "Organization name and mailing address",
            {
                "fields": [
                    "organization_name",
                    "state_territory",
                ]
            },
        ),
        (
            "Show details",
            {
                "classes": ["collapse--dgfieldset"],
                "description": "Extends organization name and mailing address",
                "fields": [
                    "address_line1",
                    "address_line2",
                    "city",
                    "zipcode",
                    "urbanization",
                ],
            },
        ),
        # the below three sections are for portfolio fields
        (
            "Type of organization",
            {
                "fields": [
                    "portfolio_organization_type",
                    "portfolio_federal_type",
                ]
            },
        ),
        (
            "Organization name and mailing address",
            {
                "fields": [
                    "portfolio_organization_name",
                    "portfolio_federal_agency",
                ]
            },
        ),
        (
            "Show details",
            {
                "classes": ["collapse--dgfieldset"],
                "description": "Extends organization name and mailing address",
                "fields": [
                    "portfolio_state_territory",
                    "portfolio_address_line1",
                    "portfolio_address_line2",
                    "portfolio_city",
                    "portfolio_zipcode",
                    "portfolio_urbanization",
                ],
            },
        ),
    ]

    # Readonly fields for analysts and superusers
    readonly_fields = (
        "portfolio_senior_official",
        "portfolio_organization_type",
        "portfolio_federal_type",
        "portfolio_organization_name",
        "portfolio_federal_agency",
        "portfolio_state_territory",
        "portfolio_address_line1",
        "portfolio_address_line2",
        "portfolio_city",
        "portfolio_zipcode",
        "portfolio_urbanization",
        "other_contacts",
        "current_websites",
        "alternative_domains",
        "status_history",
        "tribe_recognition",
    )

    # Read only that we'll leverage for CISA Analysts
    analyst_readonly_fields = [
        "federal_agency",
        "requester",
        "about_your_organization",
        "requested_domain",
        "approved_domain",
        "alternative_domains",
        "purpose",
        "no_other_contacts_rationale",
        "anything_else",
        "is_policy_acknowledged",
        "cisa_representative_first_name",
        "cisa_representative_last_name",
        "cisa_representative_email",
    ]

    # Read only that we'll leverage for OMB Analysts
    omb_analyst_readonly_fields = [
        "federal_agency",
        "requester",
        "about_your_organization",
        "requested_domain",
        "approved_domain",
        "alternative_domains",
        "purpose",
        "no_other_contacts_rationale",
        "anything_else",
        "is_policy_acknowledged",
        "cisa_representative_first_name",
        "cisa_representative_last_name",
        "cisa_representative_email",
        "status",
        "investigator",
        "notes",
        "senior_official",
        "organization_type",
        "organization_name",
        "state_territory",
        "address_line1",
        "address_line2",
        "city",
        "zipcode",
        "urbanization",
        "portfolio_organization_type",
        "portfolio_federal_type",
        "portfolio_organization_name",
        "portfolio_federal_agency",
        "portfolio_state_territory",
        "portfolio_address_line1",
        "portfolio_address_line2",
        "portfolio_city",
        "portfolio_zipcode",
        "portfolio_urbanization",
        "federal_type",
        "federal_agency",
        "tribe",
        "tribe_name",
        "federally_recognized_tribe",
        "state_recognized_tribe",
        "about_your_organization",
        "rejection_reason",
        "rejection_reason_email",
        "action_needed_reason",
        "action_needed_reason_email",
        "portfolio",
        "sub_organization",
        "requested_suborganization",
        "suborganization_city",
        "suborganization_state_territory",
    ]

    autocomplete_fields = [
        "approved_domain",
        "requested_domain",
        "requester",
        "investigator",
        "portfolio",
        "sub_organization",
        "senior_official",
    ]

    filter_horizontal = ("current_websites", "alternative_domains", "other_contacts")

    # Table ordering
    # NOTE: This impacts the select2 dropdowns (combobox)
    # Currently, there's only one for requests on DomainInfo
    ordering = ["-last_submitted_date", "requested_domain__name"]

    def get_fieldsets(self, request, obj=None):
        fieldsets = super().get_fieldsets(request, obj)

        excluded_fields = set()
        # Choose old or new tribal selection method (free text or dropdown)
        if flag_is_active(request, "is_embd_tribal"):
            excluded_fields.update(["tribe_name", "federally_recognized_tribe", "state_recognized_tribe"])
        else:
            excluded_fields.update(["tribe", "tribe_recognition"])
        feb_fields = [
            "feb_naming_requirements_details",
            "feb_purpose_choice",
            "time_frame_details",
            "interagency_initiative_details",
        ]

        org_fields = [
            "portfolio",
            "sub_organization",
            "requested_suborganization",
            "suborganization_city",
            "suborganization_state_territory",
        ]

        # Hide FEB fields for non-FEB requests
        if not (obj and obj.portfolio and not obj.is_feb()):
            excluded_fields.update(feb_fields)

        # Hide certain portfolio and suborg fields for non portfolio domain requests
        # In any org_fields, exclude all the other fields that aren't portfolio
        if obj and not obj.portfolio:
            excluded_fields.update(field for field in org_fields if field != "portfolio")
            excluded_fields.update(feb_fields)

        modified_fieldsets = []
        for name, data in fieldsets:
            fields = data.get("fields", [])
            fields = tuple(field for field in fields if field not in excluded_fields)
            modified_fieldsets.append((name, {**data, "fields": fields}))
        return modified_fieldsets

    @admin.display(description="Tribe name")
    def tribe(self, obj):
        if obj:
            return obj.tribe_display_name
        else:
            return ""

    @admin.display(description="Tribe recognition", empty_value="")
    def tribe_recognition(self, obj):
        """The template displays whether it is state or federally recognized."""
        return ""

    def _has_version_conflict(self, request, obj):
        """
        Returns True if there is a version conflict, False otherwise.
        """
        version = request.POST.get("version")
        snap = parse_datetime(version) if version else None
        current = type(obj).objects.only("updated_at").filter(pk=obj.pk).values_list("updated_at", flat=True).first()

        if snap and current and current != snap:
            return True
        else:
            obj._original_updated_at = snap
            return False

    # Trigger action when a fieldset is changed
    def save_model(self, request, obj, form, change):
        """Custom save_model definition that handles edge cases"""

        # == Check that the obj is in a valid state == #

        # If obj is none, something went very wrong.
        # The form should have blocked this, so lets forbid it.
        if not obj:
            logger.error(f"Invalid value for obj ({obj})")
            messages.set_level(request, messages.ERROR)
            messages.error(
                request,
                "Could not save DomainRequest. Something went wrong.",
            )
            return None

        # If the user is restricted or we're saving an invalid model,
        # forbid this action.
        if not obj or obj.requester.status == models.User.RESTRICTED:
            # Clear the success message
            messages.set_level(request, messages.ERROR)

            messages.error(
                request,
                "This action is not permitted for domain requests with a restricted requester.",
            )

            return None

        # == OPTIMISTIC LOCK: Temp fix check for version conflict == #
        if self._has_version_conflict(request, obj):
            request._domain_request_version_conflict = True
            return None

        # == Check if we're making a change or not == #
        # If we're not making a change (adding a record), run save model as we do normally
        if not change:
            return super().save_model(request, obj, form, change)

        # Get the original domain request from the database.
        original_obj = models.DomainRequest.objects.get(pk=obj.pk)

        # == Handle action needed and rejected emails == #
        # Edge case: this logic is handled by javascript, so contexts outside that must be handled
        obj = self._handle_custom_emails(obj)

        # == Handle allowed emails == #
        if obj.status in DomainRequest.get_statuses_that_send_emails() and not settings.IS_PRODUCTION:
            self._check_for_valid_email(request, obj)

        # == Handle status == #
        if obj.status == original_obj.status:
            # If the status hasn't changed, let the base function take care of it
            return super().save_model(request, obj, form, change)
        else:
            # Run some checks on the current object for invalid status changes
            obj, should_save = self._handle_status_change(request, obj, original_obj)

            # We should only save if we don't display any errors in the steps above.
            if should_save:
                return super().save_model(request, obj, form, change)

    def response_change(self, request, obj):
        if getattr(request, "_domain_request_version_conflict", False):
            change_url = reverse("admin:registrar_domainrequest_change", args=[obj.pk])
            self.message_user(request, "A newer version of this form exists. Please try again.", messages.ERROR)
            return HttpResponseRedirect(change_url)
        return super().response_change(request, obj)

    def _handle_custom_emails(self, obj):
        if obj.status == DomainRequest.DomainRequestStatus.ACTION_NEEDED:
            if obj.action_needed_reason and not obj.action_needed_reason_email:
                obj.action_needed_reason_email = get_action_needed_reason_default_email(obj, obj.action_needed_reason)
        elif obj.status == DomainRequest.DomainRequestStatus.REJECTED:
            if obj.rejection_reason and not obj.rejection_reason_email:
                obj.rejection_reason_email = get_rejection_reason_default_email(obj, obj.rejection_reason)
        return obj

    def _check_for_valid_email(self, request, obj):
        """Certain emails are whitelisted in non-production environments,
        so we should display that information using this function.

        """
        recipient = obj.requester

        # Displays a warning in admin when an email cannot be sent
        if recipient and recipient.email:
            email = recipient.email
            allowed = models.AllowedEmail.is_allowed_email(email)
            error_message = f"Could not send email. The email '{email}' does not exist within the whitelist."
            if not allowed:
                messages.warning(request, error_message)

    def _handle_status_change(self, request, obj, original_obj):
        """
        Checks for various conditions when a status change is triggered.
        In the event that it is valid, the status will be mapped to
        the appropriate method.

        In the event that we should not status change, an error message
        will be displayed.

        Returns a tuple: (obj: DomainRequest, should_proceed: bool)
        """
        should_proceed = True
        error_message = None
        domain_name = original_obj.requested_domain.name

        # Get the method that should be run given the status
        selected_method = self.get_status_method_mapping(obj)
        if selected_method is None:
            logger.warning("Unknown status selected in django admin")

            # If the status is not mapped properly, saving could cause
            # weird issues down the line. Instead, we should block this.
            # NEEDS A UNIT TEST
            should_proceed = False
            return (obj, should_proceed)

        obj_is_not_approved = obj.status != models.DomainRequest.DomainRequestStatus.APPROVED
        if obj_is_not_approved and not obj.domain_is_not_active():
            # REDUNDANT CHECK / ERROR SCREEN AVOIDANCE:
            # This action (moving a request from approved to
            # another status) when the domain is already active (READY),
            # would still not go through even without this check as the rules are
            # duplicated in the model and the error is raised from the model.
            # This avoids an ugly Django error screen.
            error_message = "This action is not permitted. The domain is already active."
        elif (
            original_obj.status != models.DomainRequest.DomainRequestStatus.APPROVED
            and obj.status == models.DomainRequest.DomainRequestStatus.APPROVED
            and original_obj.requested_domain is not None
            and Domain.is_pending_delete(domain_name)
        ):
            # 1. If the domain request is not approved in previous state (original status)
            # 2. If the new status that's supposed to be triggered IS approved
            # 3. That it's a valid domain
            # 4. AND that the domain is currently in pendingDelete state
            error_message = FSMDomainRequestError.get_error_message(FSMErrorCodes.DOMAIN_IS_PENDING_DELETE)
        elif (
            original_obj.status != models.DomainRequest.DomainRequestStatus.APPROVED
            and obj.status == models.DomainRequest.DomainRequestStatus.APPROVED
            and original_obj.requested_domain is not None
            and Domain.objects.filter(name=original_obj.requested_domain.name).exists()
            and Domain.is_not_deleted(domain_name)
        ):
            # NOTE: We want to allow it to be approved again if it's already deleted
            # So we want to exclude deleted

            # REDUNDANT CHECK:
            # This action (approving a request when the domain exists)
            # would still not go through even without this check as the rules are
            # duplicated in the model and the error is raised from the model.
            error_message = FSMDomainRequestError.get_error_message(FSMErrorCodes.APPROVE_DOMAIN_IN_USE)
        elif obj.status == models.DomainRequest.DomainRequestStatus.REJECTED and not obj.rejection_reason:
            # This condition should never be triggered.
            # The opposite of this condition is acceptable (rejected -> other status and rejection_reason)
            # because we clean up the rejection reason in the transition in the model.
            error_message = FSMDomainRequestError.get_error_message(FSMErrorCodes.NO_REJECTION_REASON)
        elif obj.status == models.DomainRequest.DomainRequestStatus.ACTION_NEEDED and not obj.action_needed_reason:
            error_message = FSMDomainRequestError.get_error_message(FSMErrorCodes.NO_ACTION_NEEDED_REASON)
        else:
            # This is an fsm in model which will throw an error if the
            # transition condition is violated, so we roll back the
            # status to what it was before the admin user changed it and
            # let the fsm method set it.
            obj.status = original_obj.status

            # Try to perform the status change.
            # Catch FSMDomainRequestError's and return the message,
            # as these are typically user errors.
            try:
                selected_method()
            except FSMDomainRequestError as err:
                logger.warning(f"An error encountered when trying to change status: {err}")
                error_message = err.message

        if error_message is not None:
            # Clear the success message
            messages.set_level(request, messages.ERROR)
            # Display the error
            messages.error(
                request,
                error_message,
            )

            # If an error message exists, we shouldn't proceed
            should_proceed = False

        return (obj, should_proceed)

    def get_status_method_mapping(self, domain_request):
        """Returns what method should be ran given an domain request object"""
        # Define a per-object mapping
        status_method_mapping = {
            models.DomainRequest.DomainRequestStatus.STARTED: None,
            models.DomainRequest.DomainRequestStatus.SUBMITTED: domain_request.submit,
            models.DomainRequest.DomainRequestStatus.IN_REVIEW: domain_request.in_review,
            models.DomainRequest.DomainRequestStatus.ACTION_NEEDED: domain_request.action_needed,
            models.DomainRequest.DomainRequestStatus.APPROVED: domain_request.approve,
            models.DomainRequest.DomainRequestStatus.WITHDRAWN: domain_request.withdraw,
            models.DomainRequest.DomainRequestStatus.REJECTED: domain_request.reject,
            models.DomainRequest.DomainRequestStatus.INELIGIBLE: (domain_request.reject_with_prejudice),
            models.DomainRequest.DomainRequestStatus.IN_REVIEW_OMB: domain_request.in_review_omb,
        }

        # Grab the method
        return status_method_mapping.get(domain_request.status, None)

    def get_readonly_fields(self, request, obj=None):
        """Set the read-only state on form elements.
        We have 2 conditions that determine which fields are read-only:
        admin user permissions and the domain request requester's status, so
        we'll use the baseline readonly_fields and extend it as needed.
        """
        readonly_fields = list(self.readonly_fields)

        # Check if the requester is restricted
        if obj and obj.requester.status == models.User.RESTRICTED:
            # For fields like CharField, IntegerField, etc., the widget used is
            # straightforward and the readonly_fields list can control their behavior
            readonly_fields.extend([field.name for field in self.model._meta.fields])
            # Need to make the tribe field read-only as well, it is not a model field
            readonly_fields.append("tribe")
            # Add the multi-select fields to readonly_fields:
            # Complex fields like ManyToManyField require special handling
            readonly_fields.extend(["alternative_domains"])

        if request.user.has_perm("registrar.full_access_permission"):
            return readonly_fields
        # Return restrictive Read-only fields for OMB analysts
        if request.user.groups.filter(name="omb_analysts_group").exists():
            readonly_fields.extend([field for field in self.omb_analyst_readonly_fields])
            return readonly_fields
        # Return restrictive Read-only fields for analysts and
        # users who might not belong to groups
        readonly_fields.extend([field for field in self.analyst_readonly_fields])
        return readonly_fields

    def display_restricted_warning(self, request, obj):
        if obj and obj.requester.status == models.User.RESTRICTED:
            messages.warning(
                request,
                "Cannot edit a domain request with a restricted requester.",
            )

    def changelist_view(self, request, extra_context=None):
        """
        Override changelist_view to set the selected value of status filter.
        """
        # there are two conditions which should set the default selected filter:
        # 1 - there are no query parameters in the request and the request is the
        #     initial request for this view
        # 2 - there are no query parameters in the request and the referring url is
        #     the change view for a domain request
        should_apply_default_filter = False
        # use http_referer in order to distinguish between request as a link from another page
        # and request as a removal of all filters
        http_referer = request.META.get("HTTP_REFERER", "")
        # if there are no query parameters in the request
        if not bool(request.GET):
            # if the request is the initial request for this view
            if request.path not in http_referer:
                should_apply_default_filter = True
            # elif the request is a referral from changelist view or from
            # domain request change view
            elif request.path in http_referer:
                # find the index to determine the referring url after the path
                index = http_referer.find(request.path)
                # Check if there is a character following the path in http_referer
                next_char_index = index + len(request.path)
                if index + next_char_index < len(http_referer):
                    next_char = http_referer[next_char_index]

                    # Check if the next character is a digit, if so, this indicates
                    # a change view for domain request
                    if next_char.isdigit():
                        should_apply_default_filter = True

        if should_apply_default_filter:
            # modify the GET of the request to set the selected filter
            modified_get = copy.deepcopy(request.GET)
            modified_get["status__in"] = "submitted,in review,in review - omb,action needed"
            request.GET = modified_get

        response = super().changelist_view(request, extra_context=extra_context)
        return response

    def change_view(self, request, object_id, form_url="", extra_context=None):
        """Display restricted warning, setup the auditlog trail and pass it in extra context,
        display warning that status cannot be changed from 'Approved' if domain is in Ready state"""

        # Fetch the domain request instance
        domain_request: models.DomainRequest = models.DomainRequest.objects.get(pk=object_id)
        if domain_request.approved_domain and domain_request.approved_domain.state == models.Domain.State.READY:
            domain = domain_request.approved_domain
            # get change url for domain
            app_label = domain_request.approved_domain._meta.app_label
            model_name = domain._meta.model_name
            obj_id = domain.id
            change_url = reverse("admin:%s_%s_change" % (app_label, model_name), args=[obj_id])

            message = format_html(
                "The status of this domain request cannot be changed because it has been joined to a domain in Ready status: "  # noqa: E501
                "<a href='{}'>{}</a>",
                mark_safe(change_url),  # nosec
                escape(str(domain)),
            )
            messages.warning(
                request,
                message,
            )

        obj = self.get_object(request, object_id)
        self.display_restricted_warning(request, obj)

        # Initialize variables for tracking status changes and filtered entries
        filtered_audit_log_entries = []

        try:
            # Retrieve and order audit log entries by timestamp in descending order
            audit_log_entries = LogEntry.objects.filter(
                object_id=object_id, content_type__model="domainrequest"
            ).order_by("-timestamp")

            # Process each log entry to filter based on the change criteria
            for log_entry in audit_log_entries:
                entry = self.process_log_entry(log_entry)
                if entry:
                    filtered_audit_log_entries.append(entry)

        except ObjectDoesNotExist as e:
            logger.error(f"Object with object_id {object_id} does not exist: {e}")
        except Exception as e:
            logger.error(f"An error occurred during change_view: {e}")

        # Initialize extra_context and add filtered entries
        extra_context = extra_context or {}
        extra_context["filtered_audit_log_entries"] = filtered_audit_log_entries

        # Denote if an action needed email was sent or not
        email_sent = request.session.get("action_needed_email_sent", False)
        extra_context["action_needed_email_sent"] = email_sent
        if email_sent:
            request.session["action_needed_email_sent"] = False

        # Call the superclass method with updated extra_context
        return super().change_view(request, object_id, form_url, extra_context)

    def process_log_entry(self, log_entry):
        """Process a log entry and return filtered entry dictionary if applicable."""
        changes = log_entry.changes
        status_changed = "status" in changes
        rejection_reason_changed = "rejection_reason" in changes
        action_needed_reason_changed = "action_needed_reason" in changes

        # Check if the log entry meets the filtering criteria
        if status_changed or (not status_changed and (rejection_reason_changed or action_needed_reason_changed)):
            entry = {}

            # Handle status change
            if status_changed:
                _, status_value = changes.get("status")
                if status_value:
                    entry["status"] = DomainRequest.DomainRequestStatus.get_status_label(status_value)

            # Handle rejection reason change
            if rejection_reason_changed:
                _, rejection_reason_value = changes.get("rejection_reason")
                if rejection_reason_value:
                    entry["rejection_reason"] = (
                        ""
                        if rejection_reason_value == "None"
                        else DomainRequest.RejectionReasons.get_rejection_reason_label(rejection_reason_value)
                    )
                    # Handle case where rejection reason changed but not status
                    if not status_changed:
                        entry["status"] = DomainRequest.DomainRequestStatus.get_status_label(
                            DomainRequest.DomainRequestStatus.REJECTED
                        )

            # Handle action needed reason change
            if action_needed_reason_changed:
                _, action_needed_reason_value = changes.get("action_needed_reason")
                if action_needed_reason_value:
                    entry["action_needed_reason"] = (
                        ""
                        if action_needed_reason_value == "None"
                        else DomainRequest.ActionNeededReasons.get_action_needed_reason_label(
                            action_needed_reason_value
                        )
                    )
                    # Handle case where action needed reason changed but not status
                    if not status_changed:
                        entry["status"] = DomainRequest.DomainRequestStatus.get_status_label(
                            DomainRequest.DomainRequestStatus.ACTION_NEEDED
                        )

            # Add actor and timestamp information
            entry["actor"] = log_entry.actor
            entry["timestamp"] = log_entry.timestamp

            return entry

        return None

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        """Customize the behavior of formfields with foreign key relationships. This will customize
        the behavior of selects. Customized behavior includes sorting of objects in list."""
        # TODO #2571
        # Remove this check on senior_official if this underlying model changes from
        # "Contact" to "SeniorOfficial" or if we refactor AdminSortFields.
        # Removing this will cause the list on django admin to return SeniorOffical
        # objects rather than Contact objects.
        use_sort = db_field.name != "senior_official"
        return super().formfield_for_foreignkey(db_field, request, use_admin_sort_fields=use_sort, **kwargs)

    def get_annotated_queryset(self, queryset):
        return queryset.annotate(
            conv_organization_type=Case(
                # When portfolio is present, use its value instead
                When(portfolio__isnull=False, then=F("portfolio__organization_type")),
                # Otherwise, return the natively assigned value
                default=F("organization_type"),
            ),
            conv_federal_type=Case(
                # When portfolio is present, use its value instead
                When(
                    Q(portfolio__isnull=False) & Q(portfolio__federal_agency__isnull=False),
                    then=F("portfolio__federal_agency__federal_type"),
                ),
                # Otherwise, return federal type from federal agency
                default=F("federal_agency__federal_type"),
            ),
        )

    def get_queryset(self, request):
        """Custom get_queryset to filter by portfolio if portfolio is in the
        request params."""
        qs = super().get_queryset(request)
        # Check if a 'portfolio' parameter is passed in the request
        portfolio_id = request.GET.get("portfolio")
        if portfolio_id:
            # Further filter the queryset by the portfolio
            qs = qs.filter(portfolio=portfolio_id)
        # Check if user is in OMB analysts group
        if request.user.groups.filter(name="omb_analysts_group").exists():
            annotated_qs = self.get_annotated_queryset(qs)
            return annotated_qs.filter(
                conv_organization_type=DomainRequest.OrganizationChoices.FEDERAL,
                conv_federal_type=BranchChoices.EXECUTIVE,
            )
        return qs

    def has_view_permission(self, request, obj=None):
        """Restrict view permissions based on group membership and model attributes."""
        if request.user.has_perm("registrar.full_access_permission"):
            return True
        if obj:
            if request.user.groups.filter(name="omb_analysts_group").exists():
                return (
                    obj.converted_organization_type == DomainRequest.OrganizationChoices.FEDERAL
                    and obj.converted_federal_type == BranchChoices.EXECUTIVE
                )
        return super().has_view_permission(request, obj)

    def has_change_permission(self, request, obj=None):
        """Restrict update permissions based on group membership and model attributes."""
        if request.user.has_perm("registrar.full_access_permission"):
            return True
        if obj:
            if request.user.groups.filter(name="omb_analysts_group").exists():
                return (
                    obj.converted_organization_type == DomainRequest.OrganizationChoices.FEDERAL
                    and obj.converted_federal_type == BranchChoices.EXECUTIVE
                )
        return super().has_change_permission(request, obj)

    def get_search_results(self, request, queryset, search_term):
        # Call the parent's method to apply default search logic
        base_queryset, use_distinct = super().get_search_results(request, queryset, search_term)

        # Add custom search logic for the annotated field
        if search_term:
            annotated_queryset = queryset.filter(
                # converted_organization_name
                Q(portfolio__organization_name__icontains=search_term)
                | Q(portfolio__isnull=True, organization_name__icontains=search_term)
            )

            # Combine the two querysets using union
            combined_queryset = base_queryset | annotated_queryset
        else:
            combined_queryset = base_queryset

        return combined_queryset, use_distinct

    def get_form(self, request, obj=None, **kwargs):
        # Use the new form for tribal selection behavior
        if flag_is_active(request, "is_embd_tribal"):
            kwargs["form"] = TribalDomainRequestAdminForm

        form = super().get_form(request, obj, **kwargs)

        # Handle the fed/state tribal selection fields
        if "tribe" in form.base_fields:
            # Keep the related widgets on this request's field rather than a shared declared field.
            tribe_field = copy.deepcopy(form.base_fields["tribe"])
            form.base_fields["tribe"] = tribe_field
            set_tribe_related_widgets(self, request, tribe_field.widget)

        # Store attribute in the form for template access
        form.show_contact_as_plain_text = request.user.groups.filter(name="omb_analysts_group").exists()

        return form


class TransitionDomainAdmin(ListHeaderAdmin):
    """Custom transition domain admin class."""

    # Columns
    list_display = [
        "username",
        "domain_name",
        "status",
        "email_sent",
        "processed",
    ]

    search_fields = ["username", "domain_name"]
    search_help_text = "Search by user or domain name."

    change_form_template = "django/admin/email_clipboard_change_form.html"


class DomainInformationInline(admin.StackedInline):
    """Edit a domain information on the domain page.
    We had issues inheriting from both StackedInline
    and the source DomainInformationAdmin since these
    classes conflict, so we'll just pull what we need
    from DomainInformationAdmin
    """

    form = DomainInformationInlineForm
    template = "django/admin/includes/domain_info_inline_stacked.html"
    model = models.DomainInformation

    def __init__(self, *args, **kwargs):
        """Initialize the admin class and define a default value for is_omb_analyst."""
        super().__init__(*args, **kwargs)
        self.is_omb_analyst = False  # Default value in case it's accessed before being set

    def get_queryset(self, request):
        """Ensure self.is_omb_analyst is set early."""
        self.is_omb_analyst = request.user.groups.filter(name="omb_analysts_group").exists()
        return super().get_queryset(request)

    # Define methods to display fields from the related portfolio
    def portfolio_senior_official(self, obj) -> Optional[SeniorOfficial]:
        return obj.portfolio.senior_official if obj.portfolio and obj.portfolio.senior_official else None

    portfolio_senior_official.short_description = "Senior official"  # type: ignore

    def portfolio_organization_type(self, obj):
        return (
            DomainRequest.OrganizationChoices.get_org_label(obj.portfolio.organization_type)
            if obj.portfolio and obj.portfolio.organization_type
            else "-"
        )

    portfolio_organization_type.short_description = "Organization type"  # type: ignore

    def portfolio_federal_type(self, obj):
        return (
            BranchChoices.get_branch_label(obj.portfolio.federal_type)
            if obj.portfolio and obj.portfolio.federal_type
            else "-"
        )

    portfolio_federal_type.short_description = "Federal type"  # type: ignore

    def portfolio_organization_name(self, obj):
        return obj.portfolio.organization_name if obj.portfolio else ""

    portfolio_organization_name.short_description = "Organization name"  # type: ignore

    def portfolio_federal_agency(self, obj):
        return obj.portfolio.federal_agency if obj.portfolio else ""

    portfolio_federal_agency.short_description = "Federal agency"  # type: ignore

    def portfolio_state_territory(self, obj):
        return obj.portfolio.state_territory if obj.portfolio else ""

    portfolio_state_territory.short_description = "State, territory, or military post"  # type: ignore

    def portfolio_address_line1(self, obj):
        return obj.portfolio.address_line1 if obj.portfolio else ""

    portfolio_address_line1.short_description = "Address line 1"  # type: ignore

    def portfolio_address_line2(self, obj):
        return obj.portfolio.address_line2 if obj.portfolio else ""

    portfolio_address_line2.short_description = "Address line 2"  # type: ignore

    def portfolio_city(self, obj):
        return obj.portfolio.city if obj.portfolio else ""

    portfolio_city.short_description = "City"  # type: ignore

    def portfolio_zipcode(self, obj):
        return obj.portfolio.zipcode if obj.portfolio else ""

    portfolio_zipcode.short_description = "Zip code"  # type: ignore

    def portfolio_urbanization(self, obj):
        return obj.portfolio.urbanization if obj.portfolio else ""

    portfolio_urbanization.short_description = "Urbanization"  # type: ignore

    fieldsets = copy.deepcopy(list(DomainInformationAdmin.fieldsets))
    readonly_fields = copy.deepcopy(DomainInformationAdmin.readonly_fields)
    analyst_readonly_fields = copy.deepcopy(DomainInformationAdmin.analyst_readonly_fields)
    omb_analyst_readonly_fields = copy.deepcopy(DomainInformationAdmin.omb_analyst_readonly_fields)
    autocomplete_fields = copy.deepcopy(DomainInformationAdmin.autocomplete_fields)

    def get_domain_managers(self, obj):
        user_domain_roles = UserDomainRole.objects.filter(domain=obj.domain)
        user_ids = user_domain_roles.values_list("user_id", flat=True)
        domain_managers = User.objects.filter(id__in=user_ids)
        return domain_managers

    def get_domain_invitations(self, obj):
        domain_invitations = DomainInvitation.objects.filter(
            domain=obj.domain, status=DomainInvitation.DomainInvitationStatus.INVITED
        )
        return domain_invitations

    def domain_managers(self, obj):
        """Get domain managers for the domain, unpack and return an HTML block."""
        domain_managers = self.get_domain_managers(obj)
        if not domain_managers:
            return "No domain managers found."

        domain_manager_details = "<table><thead><tr>"
        if not self.is_omb_analyst:
            domain_manager_details += "<th>UID</th>"
        domain_manager_details += "<th>Name</th><th>Email</th></tr></thead><tbody>"
        for domain_manager in domain_managers:
            full_name = domain_manager.get_formatted_name()
            change_url = reverse("admin:registrar_user_change", args=[domain_manager.pk])
            domain_manager_details += "<tr>"
            if not self.is_omb_analyst:
                domain_manager_details += f'<td><a href="{change_url}">{escape(domain_manager.username)}</a>'
            domain_manager_details += f"<td>{escape(full_name)}</td>"
            domain_manager_details += f"<td>{escape(domain_manager.email)}</td>"
            domain_manager_details += "</tr>"
        domain_manager_details += "</tbody></table>"
        return format_html(domain_manager_details)

    domain_managers.short_description = "Domain managers"  # type: ignore

    def invited_domain_managers(self, obj):
        """Get emails which have been invited to the domain, unpack and return an HTML block."""
        domain_invitations = self.get_domain_invitations(obj)
        if not domain_invitations:
            return "No invited domain managers found."

        domain_invitation_details = "<table><thead><tr><th>Email</th><th>Status</th>" + "</tr></thead><tbody>"
        for domain_invitation in domain_invitations:
            domain_invitation_details += "<tr>"
            domain_invitation_details += f"<td>{escape(domain_invitation.email)}</td>"
            domain_invitation_details += f"<td>{escape(domain_invitation.status.capitalize())}</td>"
            domain_invitation_details += "</tr>"
        domain_invitation_details += "</tbody></table>"
        return format_html(domain_invitation_details)

    invited_domain_managers.short_description = "Invited domain managers"  # type: ignore

    def has_change_permission(self, request, obj=None):
        """Custom has_change_permission override so that we can specify that
        analysts can edit this through this inline, but not through the model normally"""

        superuser_perm = request.user.has_perm("registrar.full_access_permission")
        analyst_perm = request.user.has_perm("registrar.analyst_access_permission")
        omb_analyst_perm = request.user.groups.filter(name="omb_analysts_group").exists()
        if (analyst_perm or omb_analyst_perm) and not superuser_perm:
            return True
        return super().has_change_permission(request, obj)

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        """customize the behavior of formfields with manytomany relationships.  the customized
        behavior includes sorting of objects in lists as well as customizing helper text"""

        queryset = AdminSortFields.get_queryset(db_field)
        if queryset:
            kwargs["queryset"] = queryset
        formfield = super().formfield_for_manytomany(db_field, request, **kwargs)
        # customize the help text for all formfields for manytomany
        formfield.help_text = (
            formfield.help_text
            + " If more than one value is selected, the change/delete/view actions will be disabled."
        )
        return formfield

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        """Customize the behavior of formfields with foreign key relationships. This will customize
        the behavior of selects. Customized behavior includes sorting of objects in list."""
        # Remove this check on senior_official if this underlying model changes from
        # "Contact" to "SeniorOfficial" or if we refactor AdminSortFields.
        # Removing this will cause the list on django admin to return SeniorOffical
        # objects rather than Contact objects.
        queryset = AdminSortFields.get_queryset(db_field)
        if queryset and db_field.name != "senior_official":
            kwargs["queryset"] = queryset
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def get_readonly_fields(self, request, obj=None):
        readonly_fields = copy.deepcopy(DomainInformationAdmin.get_readonly_fields(self, request, obj=None))
        readonly_fields.extend(["domain_managers", "invited_domain_managers"])  # type: ignore
        return readonly_fields

    # Re-route the get_fieldsets method to utilize DomainInformationAdmin.get_fieldsets
    # since that has all the logic for excluding certain fields according to user permissions.
    # Then modify the remaining fields to further trim out any we don't want for this inline
    # form
    def get_fieldsets(self, request, obj=None):
        # Grab fieldsets from DomainInformationAdmin so that it handles all logic
        # for permission-based field visibility.
        modified_fieldsets = copy.deepcopy(DomainInformationAdmin.get_fieldsets(self, request, obj=None))

        # Modify fieldset sections in place
        for index, (title, options) in enumerate(modified_fieldsets):
            if title is None:
                options["fields"] = [
                    field for field in options["fields"] if field not in ["requester", "domain_request", "notes"]
                ]
            elif title == "Contacts":
                options["fields"] = [
                    field
                    for field in options["fields"]
                    if field not in ["other_contacts", "no_other_contacts_rationale"]
                ]
                options["fields"].extend(["domain_managers", "invited_domain_managers"])  # type: ignore
            elif title == "Background info":
                # move domain request and notes to background
                options["fields"].extend(["domain_request", "notes"])  # type: ignore

        # Remove or remove fieldset sections
        for index, (title, f) in enumerate(modified_fieldsets):
            if title == ".gov domain":
                # remove .gov domain from fieldset
                modified_fieldsets.pop(index)
            elif title == "Background info":
                # move Background info to the bottom of the list
                fieldsets_to_move = modified_fieldsets.pop(index)
                modified_fieldsets.append(fieldsets_to_move)

        return modified_fieldsets

    def get_form(self, request, obj=None, **kwargs):
        """Pass the 'is_omb_analyst' attribute to the form."""
        form = super().get_form(request, obj, **kwargs)

        # Store attribute in the form for template access
        self.is_omb_analyst = request.user.groups.filter(name="omb_analysts_group").exists()
        form.show_contact_as_plain_text = self.is_omb_analyst
        form.is_omb_analyst = self.is_omb_analyst

        return form

    def get_formset(self, request, obj=None, **kwargs):
        """Attach request to the formset so that it can be available in the form"""
        formset = super().get_formset(request, obj, **kwargs)
        formset.form.request = request  # Attach request to form
        return formset


class DomainResource(FsmModelResource):
    """defines how each field in the referenced model should be mapped to the corresponding fields in the
    import/export file"""

    class Meta:
        model = models.Domain


class DomainAdmin(ListHeaderAdmin, ImportExportRegistrarModelAdmin):
    """Custom domain admin class to add extra buttons."""

    resource_classes = [DomainResource]

    # ------- FILTERS
    class OrgTypeFilter(admin.SimpleListFilter):
        """Custom Generic Organization filter that accomodates portfolio feature.
        If we have a portfolio, use the portfolio's organization.  If not, use the
        organization in the Domain Information object."""

        title = "organization type"
        parameter_name = "converted_org_types"

        def lookups(self, request, model_admin):
            # Annotate the queryset to avoid Python-side iteration
            queryset = (
                Domain.objects.annotate(
                    converted_org_type=Case(
                        When(
                            domain_info__isnull=False,
                            domain_info__portfolio__organization_type__isnull=False,
                            then="domain_info__portfolio__organization_type",
                        ),
                        When(
                            domain_info__isnull=False,
                            domain_info__portfolio__isnull=True,
                            domain_info__organization_type__isnull=False,
                            then="domain_info__organization_type",
                        ),
                        default=Value(""),
                        output_field=CharField(),
                    )
                )
                .values_list("converted_org_type", flat=True)
                .distinct()
            )

            # Filter out empty results and return sorted list of unique values
            return sorted([(org, DomainRequest.OrganizationChoices.get_org_label(org)) for org in queryset if org])

        def queryset(self, request, queryset):
            if self.value():
                return queryset.filter(
                    Q(domain_info__portfolio__organization_type=self.value())
                    | Q(domain_info__portfolio__isnull=True, domain_info__organization_type=self.value())
                )
            return queryset

    class FederalTypeFilter(admin.SimpleListFilter):
        """Custom Federal Type filter that accomodates portfolio feature.
        If we have a portfolio, use the portfolio's federal type.  If not, use the
        organization in the Domain Request object."""

        title = "federal type"
        parameter_name = "converted_federal_types"

        def lookups(self, request, model_admin):
            """
            1. Search for existing federal type
            2. Then search for federal type from associated portfolio
            3. Then search for federal type from associated federal agency, where:
                A. Make sure there's domain_info, if none do nothing
                B. Check for if no portfolio, if there is then use portfolio
                C. Check if federal_type is missing - if has don't replace
                D. Make sure agency has a federal_type as fallback
                E. Otherwise assign federal_type from agency
            """
            queryset = (
                Domain.objects.annotate(
                    converted_federal_type=Case(
                        When(
                            domain_info__federal_type__isnull=False,
                            then=F("domain_info__federal_type"),
                        ),
                        When(
                            domain_info__isnull=False,
                            domain_info__portfolio__isnull=False,
                            then=F("domain_info__portfolio__federal_agency__federal_type"),
                        ),
                        When(
                            domain_info__isnull=False,
                            domain_info__portfolio__isnull=True,
                            domain_info__federal_type__isnull=True,
                            domain_info__federal_agency__federal_type__isnull=False,
                            then=F("domain_info__federal_agency__federal_type"),
                        ),
                        default=Value(""),
                        output_field=CharField(),
                    )
                )
                .values_list("converted_federal_type", flat=True)
                .distinct()
            )

            return sorted(
                [
                    (federal_type, BranchChoices.get_branch_label(federal_type))
                    for federal_type in queryset
                    if federal_type
                ]
            )

        def queryset(self, request, queryset):
            """
            1. Does domain's direct federal_type match what was selected
            2. If not, check domains federal agency if it has a federal_type that matches
            3. If not, check domain’s portfolio's (if present) link to agency that has
            federal_type
            """
            val = self.value()
            if val:
                return queryset.filter(
                    Q(domain_info__federal_type__iexact=val)
                    | Q(domain_info__federal_agency__federal_type__iexact=val)
                    | Q(domain_info__portfolio__federal_agency__federal_type__iexact=val)
                )
            return queryset

    class DnsEnrolledFilter(admin.SimpleListFilter):
        title = _(".gov DNS")
        parameter_name = "is_enrolled_in_dns_hosting"

        def lookups(self, request, model_admin):
            return (
                ("1", _("Yes")),
                ("0", _("No")),
            )

        def queryset(self, request, queryset):
            if self.value() == "1":
                return queryset.filter(is_enrolled_in_dns_hosting=True)
            if self.value() == "0":
                return queryset.filter(Q(is_enrolled_in_dns_hosting=False))

    def get_annotated_queryset(self, queryset):
        return queryset.annotate(
            converted_organization_type=Case(
                # When portfolio is present, use its value instead
                When(domain_info__portfolio__isnull=False, then=F("domain_info__portfolio__organization_type")),
                # Otherwise, return the natively assigned value
                default=F("domain_info__organization_type"),
            ),
            converted_federal_agency=Case(
                # When portfolio is present, use its value instead
                When(
                    Q(domain_info__portfolio__isnull=False) & Q(domain_info__portfolio__federal_agency__isnull=False),
                    then=F("domain_info__portfolio__federal_agency__agency"),
                ),
                # Otherwise, return the natively assigned value
                default=F("domain_info__federal_agency__agency"),
            ),
            converted_federal_type=Case(
                # When portfolio is present, use its value instead
                When(
                    Q(domain_info__portfolio__isnull=False) & Q(domain_info__portfolio__federal_agency__isnull=False),
                    then=F("domain_info__portfolio__federal_agency__federal_type"),
                ),
                # Otherwise, return federal type from federal agency
                default=F("domain_info__federal_agency__federal_type"),
            ),
            converted_organization_name=Case(
                # When portfolio is present, use its value instead
                When(domain_info__portfolio__isnull=False, then=F("domain_info__portfolio__organization_name")),
                # Otherwise, return the natively assigned value
                default=F("domain_info__organization_name"),
            ),
            converted_city=Case(
                # When portfolio is present, use its value instead
                When(domain_info__portfolio__isnull=False, then=F("domain_info__portfolio__city")),
                # Otherwise, return the natively assigned value
                default=F("domain_info__city"),
            ),
            converted_state_territory=Case(
                # When portfolio is present, use its value instead
                When(domain_info__portfolio__isnull=False, then=F("domain_info__portfolio__state_territory")),
                # Otherwise, return the natively assigned value
                default=F("domain_info__state_territory"),
            ),
            # Subquery grabs the newest LogEntry for this domain, where log shows
            # a ready -> on hold transition, and returns a timestamp
            # When(state=ON_HOLD, then=<subquery>) only runs when domain is ON_HOLD
            # Case wraps the above with default=None for every domain not currently on hold
            _on_hold_date=Case(
                When(
                    state=Domain.State.ON_HOLD,
                    then=Subquery(
                        LogEntry.objects.filter(
                            object_pk=Cast(OuterRef("pk"), output_field=CharField()),
                            action=LogEntry.Action.UPDATE,
                            changes__contains={"state": ["ready", "on hold"]},
                        )
                        .order_by("-timestamp")
                        .values("timestamp")[:1]
                    ),
                ),
                default=Value(None),
                output_field=DateField(),
            ),
        )

    # Filters
    list_filter = [DnsEnrolledFilter, OrgTypeFilter, FederalTypeFilter, "state"]

    # ------- END FILTERS

    # Inlines
    inlines = [DomainInformationInline]

    # Columns
    list_display = [
        "name",
        "enrolled_dns_hosting_display",
        "converted_organization_type",
        "converted_federal_type",
        "converted_federal_agency",
        "converted_organization_name",
        "converted_city",
        "converted_state_territory",
        "state",
        "expiration_date",
        "created_at_display",
        "first_ready",
        "on_hold_date_display",
        "days_on_hold_display",
        "deleted",
    ]

    fieldsets = (
        (
            None,
            {
                "fields": [
                    "state",
                    "expiration_date",
                    "first_ready",
                    "on_hold_date_display",
                    "days_on_hold_display",
                    "deleted",
                    "is_enrolled_in_dns_hosting",
                    "dnssecdata",
                    "nameservers",
                ]
            },
        ),
    )

    def get_readonly_fields(self, request, obj=None):
        """Add computed display methods to readonly_fields"""
        return super().get_readonly_fields(request, obj) + (
            "on_hold_date_display",
            "days_on_hold_display",
        )

    # ------- Domain Information Fields

    # --- Organization Type
    # Use converted value in the table
    @admin.display(description=_("Org Type"))
    def converted_organization_type(self, obj):
        return obj.domain_info.converted_organization_type_display

    converted_organization_type.admin_order_field = "converted_organization_type"  # type: ignore

    # Use native value for the change form
    def organization_type(self, obj):
        return obj.domain_info.get_organization_type_display()

    # --- Federal Agency
    @admin.display(description=_("Federal Agency"))
    def converted_federal_agency(self, obj):
        return obj.domain_info.converted_federal_agency

    converted_federal_agency.admin_order_field = "converted_federal_agency"  # type: ignore

    # Use native value for the change form
    def federal_agency(self, obj):
        if obj.domain_info:
            return obj.domain_info.federal_agency
        else:
            return None

    # --- Federal Type
    # Use converted value in the table
    @admin.display(description=_("Federal Type"))
    def converted_federal_type(self, obj):
        return obj.domain_info.converted_federal_type_display

    converted_federal_type.admin_order_field = "converted_federal_type"  # type: ignore

    # Use native value for the change form
    def federal_type(self, obj):
        return obj.domain_info.federal_type if obj.domain_info else None

    # --- Organization Name
    # Use converted value in the table
    @admin.display(description=_("Organization Name"))
    def converted_organization_name(self, obj):
        return obj.domain_info.converted_organization_name

    converted_organization_name.admin_order_field = "converted_organization_name"  # type: ignore

    # Use native value for the change form
    def organization_name(self, obj):
        return obj.domain_info.organization_name if obj.domain_info else None

    # --- City
    # Use converted value in the table
    @admin.display(description=_("City"))
    def converted_city(self, obj):
        return obj.domain_info.converted_city

    converted_city.admin_order_field = "converted_city"  # type: ignore

    # Use native value for the change form
    def city(self, obj):
        return obj.domain_info.city if obj.domain_info else None

    # --- State
    # Use converted value in the table
    @admin.display(description=_("State / territory"))
    def converted_state_territory(self, obj):
        return obj.domain_info.converted_state_territory

    converted_state_territory.admin_order_field = "converted_state_territory"  # type: ignore

    # Use native value for the change form
    def state_territory(self, obj):
        return obj.domain_info.state_territory if obj.domain_info else None

    @admin.display(
        description=_("Created at"),
        ordering=Coalesce("x_registry_created_at", "created_at"),
    )
    def created_at_display(self, obj):
        """Registry creation date, falling back to the registrar record date so UNKNOWN domains
        (which have no registry date) still show a date, matching the old created_at column.
        The ordering mirrors that fallback so the column sorts by the value it displays."""
        return obj.display_created_at

    # --- On hold date / days on hold
    @admin.display(description=_("On hold date"), ordering="_on_hold_date")
    def on_hold_date_display(self, obj):
        """Display the date the domain was put on hold"""
        date = obj.on_hold_date
        return date

    @admin.display(description=_("Days on hold"), ordering="_on_hold_date")
    def days_on_hold_display(self, obj):
        """Display how many days the domain has been on hold"""
        days = obj.days_on_hold
        return days

    def dnssecdata(self, obj):
        return "No" if obj.state == Domain.State.UNKNOWN or not obj.dnssecdata else "Yes"

    dnssecdata.short_description = "DNSSEC enabled"  # type: ignore

    @admin.display(description=_(".gov DNS"))
    def enrolled_dns_hosting_display(self, obj):
        return obj.enrolled_hosting_display()

    # Custom method to display formatted nameservers
    def nameservers(self, obj):
        if obj.state == Domain.State.UNKNOWN or not obj.nameservers:
            return "No nameservers"

        formatted_nameservers = []
        for server, ip_list in obj.nameservers:
            server_display = str(server)
            if ip_list:
                server_display += f" [{', '.join(ip_list)}]"
            formatted_nameservers.append(server_display)

        # Join the formatted strings with line breaks
        return "\n".join(formatted_nameservers)

    nameservers.short_description = "Name servers"  # type: ignore

    # Search
    search_fields = ["name"]
    search_help_text = "Search by domain name."

    # Change Form
    change_form_template = "django/admin/domain_change_form.html"

    # Readonly Fields
    readonly_fields = (
        "state",
        "expiration_date",
        "first_ready",
        "deleted",
        "federal_agency",
        "is_enrolled_in_dns_hosting",
        "dnssecdata",
        "nameservers",
    )

    # Table ordering
    ordering = ["name"]

    # Override for the delete confirmation page on the domain table (bulk delete action)
    delete_selected_confirmation_template = "django/admin/domain_delete_selected_confirmation.html"

    def delete_view(self, request, object_id, extra_context=None):
        """
        Custom delete_view to perform additional actions or customize the template.
        """

        # Set the delete template to a custom one
        self.delete_confirmation_template = "django/admin/domain_delete_confirmation.html"
        response = super().delete_view(request, object_id, extra_context=extra_context)

        return response

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        """Custom changeform implementation to pass in context information"""
        if extra_context is None:
            extra_context = {}

        if object_id is not None:
            domain = Domain.objects.get(pk=object_id)

            # Used in the custom contact view
            if domain is not None and hasattr(domain, "domain_info"):
                extra_context["original_object"] = domain.domain_info

            extra_context["state_help_message"] = Domain.State.get_admin_help_text(domain.state)
            extra_context["domain_state"] = domain.get_state_display()
            extra_context["enrolled_hosting_display"] = domain.enrolled_hosting_display()
            extra_context["curr_exp_date"] = (
                domain.expiration_date if domain.expiration_date is not None else self._get_current_date()
            )
            extra_context["dns_hosting_enabled"] = flag_is_active(request, "dns_hosting")

        return super().changeform_view(request, object_id, form_url, extra_context)

    def response_change(self, request, obj):
        # Create dictionary of action functions
        ACTION_FUNCTIONS = {
            "_place_client_hold": self.do_place_client_hold,
            "_remove_client_hold": self.do_remove_client_hold,
            "_edit_domain": self.do_edit_domain,
            "_delete_domain": self.do_delete_domain,
            "_get_status": self.do_get_status,
            "_extend_expiration_date": self.do_extend_expiration_date,
            "_enroll_dns_hosting": self.do_enroll_dns_hosting,
        }

        # Check which action button was pressed and call the corresponding function
        for action, function in ACTION_FUNCTIONS.items():
            if action in request.POST:
                return function(request, obj)

        # If no matching action button is found, return the super method
        return super().response_change(request, obj)

    def do_extend_expiration_date(self, request, obj):
        """Extends a domains expiration date by one year from the current date"""

        # Make sure we're dealing with a Domain
        if not isinstance(obj, Domain):
            self.message_user(request, "Object is not of type Domain.", messages.ERROR)
            return None

        # Renew the domain.
        try:
            obj.renew_domain()
            self.message_user(
                request,
                "Successfully extended the expiration date.",
            )
        except RegistryError as err:
            if err.is_connection_error():
                error_message = "Error connecting to the registry."
            else:
                error_message = f"Error extending this domain: {err}."
            self.message_user(request, error_message, messages.ERROR)
        except KeyError:
            # In normal code flow, a keyerror can only occur when
            # fresh data can't be pulled from the registry, and thus there is no cache.
            self.message_user(
                request,
                "Error connecting to the registry. No expiration date was found.",
                messages.ERROR,
            )
        except ValidationError:
            self.message_user(
                request,
                "A newer version of this form exists. Please try again.",
                messages.ERROR,
            )
        except Exception as err:
            logger.error(err, stack_info=True)
            self.message_user(request, "Could not delete: An unspecified error occured", messages.ERROR)

        return HttpResponseRedirect(".")

    # Workaround for unit tests, as we cannot mock date directly.
    # it is immutable. Rather than dealing with a convoluted workaround,
    # lets wrap this in a function.
    def _get_current_date(self):
        """Gets the current date"""
        return date.today()

    def do_delete_domain(self, request, obj):
        if not isinstance(obj, Domain):
            # Could be problematic if the type is similar,
            # but not the same (same field/func names).
            # We do not want to accidentally delete records.
            self.message_user(request, "Object is not of type Domain", messages.ERROR)
            return

        try:
            with transaction.atomic():
                obj.deleteInEpp()
                obj.save(optimistic_lock=True)
        except RegistryError as err:
            # Using variables to get past the linter
            message1 = f"Cannot delete Domain when in state {obj.state}"
            message2 = f"This subdomain is being used as a hostname on another domain: {err.note}"
            message3 = f"Command failed with note: {err.note}"
            # Human-readable mappings of ErrorCodes. Can be expanded.
            error_messages = {
                # noqa on these items as black wants to reformat to an invalid length
                ErrorCode.OBJECT_STATUS_PROHIBITS_OPERATION: message1,
                ErrorCode.OBJECT_ASSOCIATION_PROHIBITS_OPERATION: message2,
                ErrorCode.COMMAND_FAILED: message3,
            }

            message = "Cannot connect to the registry"
            if not err.is_connection_error():
                # If nothing is found, will default to returned err
                message = error_messages.get(err.code, err)
            self.message_user(request, f"Error deleting this Domain: {message}", messages.ERROR)
        except TransitionNotAllowed:
            if obj.state == Domain.State.DELETED:
                self.message_user(
                    request,
                    "This domain is already deleted",
                    messages.INFO,
                )
            else:
                self.message_user(
                    request,
                    (
                        "Error deleting this Domain: "
                        f"Can't switch from state '{obj.state}' to 'deleted'"
                        ", must be either 'dns_needed' or 'on_hold'"
                    ),
                    messages.ERROR,
                )
        except ValidationError:
            self.message_user(request, "A newer version of this form exists. Please try again.", messages.ERROR)
        except Exception:
            self.message_user(
                request,
                "Could not delete: An unspecified error occured",
                messages.ERROR,
            )
        else:
            self.message_user(
                request,
                "Domain %s has been deleted. Thanks!" % obj.name,
            )
            send_domain_deleted_email_to_managers_and_admins(domain=obj)

        return HttpResponseRedirect(".")

    def do_get_status(self, request, obj):
        try:
            statuses = obj.statuses
        except Exception as err:
            self.message_user(request, err, messages.ERROR)
        else:
            self.message_user(
                request,
                f"The registry statuses are {statuses}. These statuses are from the provider of the .gov registry.",
            )
        return HttpResponseRedirect(".")

    def do_place_client_hold(self, request, obj):

        try:
            obj.place_client_hold()
            obj.save(optimistic_lock=True)
        except ValidationError:
            self.message_user(request, "A newer version of this form exists. Please try again.", messages.ERROR)
        except Exception as err:
            # if error is an error from the registry, display useful
            # and readable error
            if err.code:
                self.message_user(
                    request,
                    f"Error placing the hold with the registry: {err}",
                    messages.ERROR,
                )
            elif err.is_connection_error():
                self.message_user(
                    request,
                    "Error connecting to the registry",
                    messages.ERROR,
                )
            else:
                # all other type error messages, display the error
                self.message_user(request, err, messages.ERROR)
        else:
            self.message_user(
                request,
                "%s is in client hold. This domain is no longer accessible on the public internet." % obj.name,
            )
            send_domain_on_hold_admin_email_to_managers_and_admins(obj)

        return HttpResponseRedirect(".")

    def do_remove_client_hold(self, request, obj):
        try:
            obj.revert_client_hold()
            obj.save(optimistic_lock=True)
        except ValidationError:
            self.message_user(request, "A newer version of this form exists. Please try again.", messages.ERROR)
        except Exception as err:
            # if error is an error from the registry, display useful
            # and readable error
            if err.code:
                self.message_user(
                    request,
                    f"Error removing the hold in the registry: {err}",
                    messages.ERROR,
                )
            elif err.is_connection_error():
                self.message_user(
                    request,
                    "Error connecting to the registry",
                    messages.ERROR,
                )
            else:
                # all other type error messages, display the error
                self.message_user(request, err, messages.ERROR)
        else:
            self.message_user(
                request,
                "%s is ready. This domain is accessible on the public internet." % obj.name,
            )
        return HttpResponseRedirect(".")

    def do_edit_domain(self, request, obj):
        # We want to know, globally, when an edit action occurs
        request.session["analyst_action"] = "edit"
        # Restricts this action to this domain (pk) only
        request.session["analyst_action_location"] = obj.id
        return HttpResponseRedirect(reverse("domain", args=(obj.id,)))

    def change_view(self, request, object_id):
        # If the analyst was recently editing a domain page,
        # delete any associated session values
        if "analyst_action" in request.session:
            del request.session["analyst_action"]
            del request.session["analyst_action_location"]
        return super().change_view(request, object_id)

    def has_change_permission(self, request, obj=None):
        # Fixes a bug wherein users which are only is_staff
        # can access 'change' when GET,
        # but cannot access this page when it is a request of type POST.
        if (
            request.user.has_perm("registrar.full_access_permission")
            or request.user.has_perm("registrar.analyst_access_permission")
            or request.user.groups.filter(name="omb_analysts_group").exists()
        ):
            return True
        return super().has_change_permission(request, obj)

    def get_queryset(self, request):
        """Custom get_queryset to filter by portfolio if portfolio is in the
        request params."""
        initial_qs = super().get_queryset(request)
        qs = self.get_annotated_queryset(initial_qs)
        # Check if a 'portfolio' parameter is passed in the request
        portfolio_id = request.GET.get("portfolio")
        if portfolio_id:
            # Further filter the queryset by the portfolio
            qs = qs.filter(domain_info__portfolio=portfolio_id)
        # Check if user is in OMB analysts group
        if request.user.groups.filter(name="omb_analysts_group").exists():
            return qs.filter(
                converted_organization_type=DomainRequest.OrganizationChoices.FEDERAL,
                converted_federal_type=BranchChoices.EXECUTIVE,
            )
        return qs

    def has_view_permission(self, request, obj=None):
        """Restrict view permissions based on group membership and model attributes."""
        if request.user.has_perm("registrar.full_access_permission"):
            return True
        if obj:
            if request.user.groups.filter(name="omb_analysts_group").exists():
                return (
                    obj.domain_info.converted_organization_type == DomainRequest.OrganizationChoices.FEDERAL
                    and obj.domain_info.converted_federal_type == BranchChoices.EXECUTIVE
                )
        return super().has_view_permission(request, obj)

    def get_form(self, request, obj=None, **kwargs):
        """Pass the 'is_omb_analyst' attribute to the form."""
        form = super().get_form(request, obj, **kwargs)

        # Store attribute in the form for template access
        is_omb_analyst = request.user.groups.filter(name="omb_analysts_group").exists()
        form.show_contact_as_plain_text = is_omb_analyst
        form.is_omb_analyst = is_omb_analyst

        return form

    def do_enroll_dns_hosting(self, request, obj):

        def get_failed_enrollment_message(request_id, wire_code):
            if request_id and wire_code:
                return (
                    "This domain could not be enrolled. Please try again. "
                    f"If the problem persists, contact an admin for assistance and share this ID {request_id} "
                    f"and wire code {wire_code}."
                )
            else:
                return (
                    "This domain could not be enrolled. Please try again. "
                    "If the problem persists, contact an admin for assistance."
                )

        try:
            service = DnsHostService()
            service.enroll_domain(obj)
        except DnsHostingError as e:
            request_id = e.context.get("request_id")
            self.message_user(
                request,
                get_failed_enrollment_message(request_id, e.wire_code),
                messages.ERROR,
            )
        except Exception as e:
            logger.exception(e)
            self.message_user(
                request,
                get_failed_enrollment_message(None, None),
                messages.ERROR,
            )
        else:
            self.message_user(
                request,
                "Domain successfully enrolled in DNS hosting.",
                messages.SUCCESS,
            )

        return HttpResponseRedirect(".")


@admin.register(DnsRecord)
class DnsRecordAdmin(admin.ModelAdmin):
    list_display = (
        "type",
        "record_name",
        "domain_name",
        "ttl",
        "content",
        "comment",
        "created_at",
        "updated_at",
    )

    fields = (
        "dns_zone",
        "type",
        "name",
        "ttl",
        "content",
        "priority",
        "comment",
        "created_at",
        "updated_at",
    )

    readonly_fields = fields

    list_filter = ("type", "created_at", "updated_at")

    search_fields = ["name"]

    search_help_text = "Search by domain or record name."

    def domain_name(self, obj):
        return obj._resolve_domain_name()

    def record_name(self, obj):
        return obj.name

    def get_fields(self, request, obj=None):
        fields = list(super().get_fields(request, obj))
        if obj is None or obj.type != DNSRecordTypes.MX:
            fields.remove("priority")
        return fields

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class DraftDomainResource(resources.ModelResource):
    """defines how each field in the referenced model should be mapped to the corresponding fields in the
    import/export file"""

    class Meta:
        model = models.DraftDomain


class DraftDomainAdmin(ListHeaderAdmin, ImportExportRegistrarModelAdmin):
    """Custom draft domain admin class."""

    resource_classes = [DraftDomainResource]

    search_fields = ["name"]
    search_help_text = "Search by draft domain name."

    # this ordering effects the ordering of results
    # in autocomplete_fields for user
    ordering = ["name"]
    list_display = ["name"]

    @admin.display(description=_("Requested domain"))
    def name(self, obj):
        return obj.name

    def get_model_perms(self, request):
        """
        Return empty perms dict thus hiding the model from admin index.
        """
        superuser_perm = request.user.has_perm("registrar.full_access_permission")
        analyst_perm = request.user.has_perm("registrar.analyst_access_permission")
        if analyst_perm and not superuser_perm:
            return {}
        return super().get_model_perms(request)

    def has_change_permission(self, request, obj=None):
        """
        Allow analysts to access the change form directly via URL.
        """
        superuser_perm = request.user.has_perm("registrar.full_access_permission")
        analyst_perm = request.user.has_perm("registrar.analyst_access_permission")
        if analyst_perm and not superuser_perm:
            return True
        return super().has_change_permission(request, obj)

    def response_change(self, request, obj):
        """
        Override to redirect users back to the previous page after saving.
        """
        superuser_perm = request.user.has_perm("registrar.full_access_permission")
        analyst_perm = request.user.has_perm("registrar.analyst_access_permission")
        return_path = request.GET.get("return_path")

        # First, call the super method to perform the standard operations and capture the response
        response = super().response_change(request, obj)

        # Don't redirect to the website page on save if the user is an analyst.
        # Rather, just redirect back to the originating page.
        if (analyst_perm and not superuser_perm) and return_path:
            # Redirect to the return path if it exists
            return HttpResponseRedirect(return_path)

        # If no redirection is needed, return the original response
        return response


class PublicContactResource(resources.ModelResource):
    """defines how each field in the referenced model should be mapped to the corresponding fields in the
    import/export file"""

    class Meta:
        model = models.PublicContact
        # may want to consider these bulk options in future, so left in as comments
        # use_bulk = True
        # batch_size = 1000
        # force_init_instance = True

    def __init__(self):
        """Sets global variables for code tidyness"""
        super().__init__()
        self.skip_epp_save = False

    def import_data(
        self,
        dataset,
        dry_run=False,
        raise_errors=False,
        use_transactions=None,
        collect_failed_rows=False,
        rollback_on_validation_errors=False,
        **kwargs,
    ):
        """Override import_data to set self.skip_epp_save if in kwargs"""
        self.skip_epp_save = kwargs.get("skip_epp_save", False)
        return super().import_data(
            dataset,
            dry_run,
            raise_errors,
            use_transactions,
            collect_failed_rows,
            rollback_on_validation_errors,
            **kwargs,
        )

    def save_instance(self, instance, is_create, using_transactions=True, dry_run=False):
        """Override save_instance setting skip_epp_save to True"""
        self.before_save_instance(instance, using_transactions, dry_run)
        if self._meta.use_bulk:
            if is_create:
                self.create_instances.append(instance)
            else:
                self.update_instances.append(instance)
        elif not using_transactions and dry_run:
            # we don't have transactions and we want to do a dry_run
            pass
        else:
            instance.save(skip_epp_save=self.skip_epp_save)
        self.after_save_instance(instance, using_transactions, dry_run)


class PublicContactAdmin(ListHeaderAdmin, ImportExportRegistrarModelAdmin):
    """Custom PublicContact admin class."""

    resource_classes = [PublicContactResource]

    change_form_template = "django/admin/email_clipboard_change_form.html"
    autocomplete_fields = ["domain"]
    list_display = ("registry_id", "contact_type", "domain", "name")
    search_fields = ["registry_id", "domain__name", "name"]
    search_help_text = "Search by registry id, domain, or name."
    list_filter = ("contact_type",)

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        if extra_context is None:
            extra_context = {}

        if object_id:
            obj = self.get_object(request, object_id)
            if obj:
                name = obj.name
                email = obj.email
                registry_id = obj.registry_id
                extra_context["subtitle"] = f"{name} <{email}> id: {registry_id}"

        return super().changeform_view(request, object_id, form_url, extra_context=extra_context)


class VerifiedByStaffAdmin(ListHeaderAdmin):
    list_display = ("email", "requestor", "truncated_notes", "created_at")
    search_fields = ["email"]
    search_help_text = "Search by email."
    readonly_fields = [
        "requestor",
    ]

    change_form_template = "django/admin/email_clipboard_change_form.html"

    def truncated_notes(self, obj):
        # Truncate the 'notes' field to 50 characters
        return str(obj.notes)[:50]

    truncated_notes.short_description = "Notes (Truncated)"  # type: ignore

    def save_model(self, request, obj, form, change):
        # Set the user field to the current admin user
        obj.requestor = request.user if request.user.is_authenticated else None
        super().save_model(request, obj, form, change)


class PortfolioAdmin(ListHeaderAdmin):

    class Meta:
        """Contains meta information about this class"""

        model = models.Portfolio
        fields = "__all__"

    _meta = Meta()

    def __init__(self, *args, **kwargs):
        """Initialize the admin class and define a default value for is_omb_analyst."""
        super().__init__(*args, **kwargs)
        self.is_omb_analyst = False  # Default value in case it's accessed before being set

    change_form_template = "django/admin/portfolio_change_form.html"
    fieldsets = [
        # created_on is the created_at field
        (None, {"fields": ["requester", "created_on", "notes", "agency_seal"]}),
        ("Type of organization", {"fields": ["organization_type", "tribe_recognition", "federal_type"]}),
        (
            "Organization name and mailing address",
            {
                "fields": [
                    "tribe",
                    "organization_name",
                    "federal_agency",
                ]
            },
        ),
        (
            "Show details",
            {
                "classes": ["collapse--dgfieldset"],
                "description": "Extends organization name and mailing address",
                "fields": [
                    "state_territory",
                    "address_line1",
                    "address_line2",
                    "city",
                    "zipcode",
                    "urbanization",
                ],
            },
        ),
        ("Portfolio members", {"fields": ["display_admins", "display_members"]}),
        ("Domains and requests", {"fields": ["domains", "domain_requests"]}),
        ("Suborganizations", {"fields": ["suborganizations"]}),
        ("Senior official", {"fields": ["senior_official"]}),
    ]

    # This is the fieldset display when adding a new model
    add_fieldsets = [
        (None, {"fields": ["requester", "notes"]}),
        ("Type of organization", {"fields": ["organization_type", "tribe_recognition"]}),
        (
            "Organization name and mailing address",
            {
                "fields": [
                    "tribe",
                    "organization_name",
                    "federal_agency",
                    "state_territory",
                    "address_line1",
                    "address_line2",
                    "city",
                    "zipcode",
                    "urbanization",
                ]
            },
        ),
        ("Senior official", {"fields": ["senior_official"]}),
    ]

    list_display = ("organization_name", "organization_type", "federal_type", "requester")
    search_fields = ["organization_name"]
    search_help_text = "Search by organization name."
    readonly_fields = [
        # This is the created_at field
        "created_on",
        # Django admin doesn't allow methods to be directly listed in fieldsets. We can
        # display the custom methods display_admins amd display_members in the admin form if
        # they are readonly.
        "federal_type",
        "tribe_recognition",
        "domains",
        "domain_requests",
        "suborganizations",
        "display_admins",
        "display_members",
        "requester",
        # As of now this means that only federal agency can update this, but this will change.
        "senior_official",
        "agency_seal",
    ]

    # Even though this is empty, I will leave it as a stub for easy changes in the future
    # rather than strip it out of our logic.
    analyst_readonly_fields = []  # type: ignore

    omb_analyst_readonly_fields = [
        "notes",
        "organization_type",
        "organization_name",
        "federal_agency",
        "state_territory",
        "address_line1",
        "address_line2",
        "city",
        "zipcode",
        "urbanization",
    ]

    def get_admin_users(self, obj):
        # Filter UserPortfolioPermission objects related to the portfolio
        admin_permissions = self.get_user_portfolio_permission_admins(obj)

        # Get the user objects associated with these permissions
        admin_users = User.objects.filter(portfolio_permissions__in=admin_permissions)

        return admin_users

    def get_user_portfolio_permission_admins(self, obj):
        """Returns each admin on UserPortfolioPermission for a given portfolio."""
        if obj:
            return obj.portfolio_users.filter(
                portfolio=obj, roles__contains=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN]
            )
        else:
            return []

    def get_non_admin_users(self, obj):
        # Filter UserPortfolioPermission objects related to the portfolio that do NOT have the "Admin" role
        non_admin_permissions = UserPortfolioPermission.objects.filter(portfolio=obj).exclude(
            roles__contains=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN]
        )

        # Get the user objects associated with these permissions
        non_admin_users = User.objects.filter(portfolio_permissions__in=non_admin_permissions)

        return non_admin_users

    def get_user_portfolio_permission_non_admins(self, obj):
        """Returns each admin on UserPortfolioPermission for a given portfolio."""
        if obj:
            # get non admin portfolio users
            obj_queryset = obj.portfolio_users.exclude(roles__contains=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN])

            # Annotate non admin portfolios users that have domain request permissions
            return obj_queryset.annotate(
                has_domain_request_permission=Exists(
                    UserPortfolioPermission.objects.filter(
                        user=OuterRef("user"),
                        portfolio=obj,
                        additional_permissions__contains=[UserPortfolioPermissionChoices.EDIT_REQUESTS],
                    )
                )
            )
        else:
            return []

    def federal_type(self, obj: models.Portfolio):
        """Returns the federal_type field"""
        return BranchChoices.get_branch_label(obj.federal_type) if obj.federal_type else "-"

    federal_type.short_description = "Federal type"  # type: ignore

    def created_on(self, obj: models.Portfolio):
        """Returns the created_at field, with a different short description"""
        # Format: Dec 12, 2024
        return obj.created_at.strftime("%b %d, %Y") if obj.created_at else "-"

    created_on.short_description = "Created on"  # type: ignore

    def suborganizations(self, obj: models.Portfolio):
        """Returns a list of links for each related suborg"""
        queryset = obj.get_suborganizations()
        return get_field_links_as_list(queryset, "suborganization")

    suborganizations.short_description = "Suborganizations"  # type: ignore

    def domains(self, obj: models.Portfolio):
        """Returns the count of domains with a link to view them in the admin."""
        domain_count = obj.get_domains().count()  # Count the related domains
        if domain_count > 0:
            # Construct the URL to the admin page, filtered by portfolio
            url = reverse("admin:registrar_domain_changelist") + f"?portfolio={obj.id}"
            label = "domain" if domain_count == 1 else "domains"
            # Create a clickable link with the domain count
            return format_html('<a href="{}">{} {}</a>', url, domain_count, label)
        return "No domains"

    domains.short_description = "Domains"  # type: ignore

    def domain_requests(self, obj: models.Portfolio):
        """Returns the count of domain requests with a link to view them in the admin."""
        domain_request_count = obj.get_domain_requests().count()  # Count the related domain requests
        if domain_request_count > 0:
            # Construct the URL to the admin page, filtered by portfolio
            url = reverse("admin:registrar_domainrequest_changelist") + f"?portfolio={obj.id}"
            # Create a clickable link with the domain request count
            return format_html('<a href="{}">{} domain requests</a>', url, domain_request_count)
        return "No domain requests"

    domain_requests.short_description = "Domain requests"  # type: ignore

    def _get_portfolio_member_changelist_url(self, obj, member_type):
        return reverse("admin:registrar_userportfoliopermission_changelist") + (
            f"?portfolio={obj.id}&member_type={member_type}"
        )

    def display_admins(self, obj):
        """Returns the number of administrators for this portfolio"""
        admin_count = len(self.get_user_portfolio_permission_admins(obj))
        if admin_count > 0:
            if self.is_omb_analyst:
                return format_html(f"{admin_count} administrators")
            url = self._get_portfolio_member_changelist_url(obj, UserPortfolioPermissionAdmin.MEMBER_TYPE_ADMIN)
            # Create a clickable link with the count
            return format_html(f'<a href="{url}">{admin_count} admins</a>')
        return "No admins found."

    display_admins.short_description = "Admins"  # type: ignore

    def display_members(self, obj):
        """Returns the number of basic members for this portfolio"""
        member_count = len(self.get_user_portfolio_permission_non_admins(obj))
        if member_count > 0:
            if self.is_omb_analyst:
                return format_html(f"{member_count} members")
            url = self._get_portfolio_member_changelist_url(obj, UserPortfolioPermissionAdmin.MEMBER_TYPE_BASIC)
            # Create a clickable link with the count
            return format_html(f'<a href="{url}">{member_count} basic members</a>')
        return "No basic members found."

    display_members.short_description = "Basic members"  # type: ignore

    # Creates select2 fields (with search bars)
    autocomplete_fields = [
        "requester",
        "federal_agency",
        "senior_official",
    ]

    @admin.display(description="Tribe name", empty_value="")
    def tribe(self, obj):
        tribe_name = ""
        if obj.federal_tribe:
            tribe_name = str(obj.federal_tribe)
        elif obj.state_tribe:
            tribe_name = str(obj.state_tribe)
        return tribe_name

    @admin.display(description="Tribe recognition", empty_value="")
    def tribe_recognition(self, obj):
        """Whether a tribe is state or federally recognized."""
        return ""

    def get_fieldsets(self, request, obj=None):
        """Override of the default get_fieldsets definition to add an add_fieldsets view"""
        # This is the add view if no obj exists
        if not obj:
            fieldsets = self.add_fieldsets
        else:
            fieldsets = super().get_fieldsets(request, obj)

        if flag_is_active(request, "is_embd_tribal"):
            return fieldsets
        else:
            # Follow DomainRequestAdmin.get_fieldsets to remove the tribal fields if waffle is off
            modified_fieldsets = []
            for name, data in fieldsets:
                fields = data.get("fields", [])
                fields = tuple(field for field in fields if field not in ("tribe", "tribe_recognition"))
                modified_fieldsets.append((name, {**data, "fields": fields}))
            return modified_fieldsets

    def get_readonly_fields(self, request, obj=None):
        """Set the read-only state on form elements.
        We have 2 conditions that determine which fields are read-only:
        admin user permissions and the requester's status, so
        we'll use the baseline readonly_fields and extend it as needed.
        """
        readonly_fields = list(self.readonly_fields)

        # Check if the requester is restricted
        if obj and obj.requester.status == models.User.RESTRICTED:
            # For fields like CharField, IntegerField, etc., the widget used is
            # straightforward and the readonly_fields list can control their behavior
            readonly_fields.extend([field.name for field in self.model._meta.fields])
            if flag_is_active(request, "is_embd_tribal"):
                readonly_fields.append("tribe")

        # Make senior_official readonly for federal organizations
        if obj and obj.organization_type == obj.OrganizationChoices.FEDERAL:
            if "senior_official" not in readonly_fields:
                readonly_fields.append("senior_official")
        elif "senior_official" in readonly_fields:
            # Remove senior_official from readonly_fields if org is non-federal
            readonly_fields.remove("senior_official")

        if request.user.has_perm("registrar.full_access_permission"):
            return readonly_fields
        # Return restrictive Read-only fields for OMB analysts
        if request.user.groups.filter(name="omb_analysts_group").exists():
            readonly_fields.extend([field for field in self.omb_analyst_readonly_fields])
            if flag_is_active(request, "is_embd_tribal"):
                readonly_fields.append("tribe")
            return readonly_fields
        # Return restrictive Read-only fields for analysts and
        # users who might not belong to groups
        readonly_fields.extend([field for field in self.analyst_readonly_fields])
        return readonly_fields

    def get_queryset(self, request):
        """Restrict queryset based on user permissions."""
        qs = super().get_queryset(request)

        # Check if user is in OMB analysts group
        if request.user.groups.filter(name="omb_analysts_group").exists():
            self.is_omb_analyst = True
            return qs.filter(federal_agency__federal_type=BranchChoices.EXECUTIVE)

        return qs  # Return full queryset if the user doesn't have the restriction

    def has_view_permission(self, request, obj=None):
        """Restrict view permissions based on group membership and model attributes."""
        if request.user.has_perm("registrar.full_access_permission"):
            return True
        if obj:
            if request.user.groups.filter(name="omb_analysts_group").exists():
                return obj.federal_type == BranchChoices.EXECUTIVE
        return super().has_view_permission(request, obj)

    def change_view(self, request, object_id, form_url="", extra_context=None):
        """Add related suborganizations and domain groups.
        Add the summary for the portfolio members field (list of members that link to change_forms)."""
        obj: Portfolio = self.get_object(request, object_id)
        extra_context = extra_context or {}
        extra_context["skip_additional_contact_info"] = True

        if obj:
            extra_context["members"] = self.get_user_portfolio_permission_non_admins(obj)
            extra_context["admins"] = self.get_user_portfolio_permission_admins(obj)
            extra_context["domains"] = obj.get_domains(order_by=["domain__name"])
            extra_context["domain_requests"] = obj.get_domain_requests(order_by=["requested_domain__name"])
        return super().change_view(request, object_id, form_url, extra_context)

    def save_model(self, request, obj: Portfolio, form, change):
        if hasattr(obj, "requester") is False:
            # ---- update requester ----
            # Set the requester field to the current admin user
            obj.requester = request.user if request.user.is_authenticated else None  # type: ignore
        # ---- update organization name ----
        # org name will be the same as federal agency, if it is federal,
        # otherwise it will be the actual org name. If nothing is entered for
        # org name and it is a federal organization, have this field fill with
        # the federal agency text name.
        is_federal = obj.organization_type == DomainRequest.OrganizationChoices.FEDERAL
        if is_federal and obj.organization_name is None:
            obj.organization_name = obj.federal_agency.agency

        # Set the senior official field to the senior official on the federal agency
        # when federal - otherwise, clear the field.
        if obj.organization_type == obj.OrganizationChoices.FEDERAL:
            if obj.federal_agency:
                if obj.federal_agency.so_federal_agency.exists():
                    obj.senior_official = obj.federal_agency.so_federal_agency.first()
                else:
                    obj.senior_official = None
        else:
            if obj.federal_agency and obj.federal_agency.agency != "Non-Federal Agency":
                if obj.federal_agency.so_federal_agency.first() == obj.senior_official:
                    obj.senior_official = None
                obj.federal_agency = FederalAgency.objects.filter(agency="Non-Federal Agency").first()  # type: ignore

        super().save_model(request, obj, form, change)

    def get_form(self, request, obj=None, **kwargs):
        """Pass the 'is_omb_analyst' attribute to the form."""
        if flag_is_active(request, "is_embd_tribal"):
            kwargs["form"] = TribalPortfolioAdminForm

        form = super().get_form(request, obj, **kwargs)

        # Copy the tribe field before configuring widgets based on permissions.
        if "tribe" in form.base_fields:
            tribe_field = copy.deepcopy(form.base_fields["tribe"])
            form.base_fields["tribe"] = tribe_field
            set_tribe_related_widgets(self, request, tribe_field.widget)

        # Store attribute in the form for template access
        self.is_omb_analyst = request.user.groups.filter(name="omb_analysts_group").exists()
        form.show_contact_as_plain_text = self.is_omb_analyst
        form.is_omb_analyst = self.is_omb_analyst

        return form


class FederalAgencyResource(resources.ModelResource):
    """defines how each field in the referenced model should be mapped to the corresponding fields in the
    import/export file"""

    class Meta:
        model = models.FederalAgency


class FederalAgencyAdmin(ListHeaderAdmin, ImportExportRegistrarModelAdmin):
    list_display = ["agency"]
    search_fields = ["agency"]
    search_help_text = "Search by federal agency."
    ordering = ["agency"]
    resource_classes = [FederalAgencyResource]

    # Readonly fields for analysts and superusers
    readonly_fields = []

    # Read only that we'll leverage for CISA Analysts
    analyst_readonly_fields = []  # type: ignore

    # Read only that we'll leverage for OMB Analysts
    omb_analyst_readonly_fields = [
        "agency",
        "federal_type",
        "acronym",
        "is_fceb",
    ]

    def get_queryset(self, request):
        """Restrict queryset based on user permissions."""
        qs = super().get_queryset(request)

        # Check if user is in OMB analysts group
        if request.user.groups.filter(name="omb_analysts_group").exists():
            return qs.filter(
                federal_type=BranchChoices.EXECUTIVE,
            )

        return qs  # Return full queryset if the user doesn't have the restriction

    def has_view_permission(self, request, obj=None):
        """Restrict view permissions based on group membership and model attributes."""
        if request.user.has_perm("registrar.full_access_permission"):
            return True
        if obj:
            if request.user.groups.filter(name="omb_analysts_group").exists():
                return obj.federal_type == BranchChoices.EXECUTIVE
        return super().has_view_permission(request, obj)

    def get_readonly_fields(self, request, obj=None):
        """Set the read-only state on form elements.
        We have 2 conditions that determine which fields are read-only:
        admin user permissions and the domain request requester's status, so
        we'll use the baseline readonly_fields and extend it as needed.
        """
        readonly_fields = list(self.readonly_fields)
        if request.user.has_perm("registrar.full_access_permission"):
            return readonly_fields
        # Return restrictive Read-only fields for OMB analysts
        if request.user.groups.filter(name="omb_analysts_group").exists():
            readonly_fields.extend([field for field in self.omb_analyst_readonly_fields])
            return readonly_fields
        # Return restrictive Read-only fields for analysts and
        # users who might not belong to groups
        readonly_fields.extend([field for field in self.analyst_readonly_fields])
        return readonly_fields


class EmailListWidget(forms.TextInput):
    """Display ArrayField emails as a comma separated
    string for editing"""

    def format_value(self, value):
        """Convert list from db to a comma separated string for display.
        ie ["a@b.com", "c@d.com"] -> "a@b.com, c@d.com" """
        if isinstance(value, list):
            return ", ".join(value)
        if isinstance(value, str):
            return value.strip("{}")
        return ""

    def value_from_datadict(self, data, files, name):
        """Grab raw comma separated str from the form submission"""
        return data.get(name, "")


class FederalTribeAdminForm(forms.ModelForm):
    """Takes in the ArrayField of multiple emails and 'normalizes' it"""

    email = forms.CharField(
        required=False,
        widget=EmailListWidget,
        help_text="Enter email addresses separated by commas",
    )

    class Meta:
        model = FederalTribe
        fields = "__all__"

    def clean_email(self):
        """Split comma separated str into list for db"""
        value = self.cleaned_data.get("email")

        if not value:
            return []

        emails = []
        for email in value.split(","):
            email = email.strip()
            if email:
                emails.append(email)
        return emails


class FederalTribeAdmin(ListHeaderAdmin, ImportExportRegistrarModelAdmin):
    """Admin for FederalTribe"""

    form = FederalTribeAdminForm

    list_display = [
        "tribe_full_name",
        "tribe",
        "tribe_alternate_name",
        "display_email",
        "first_name",
        "last_name",
        "suffix",
        "aka",
        "job_title",
        "organization",
        "phone",
        "address_line1",
        "address_line2",
        "city",
        "state_territory",
        "zipcode",
        "urbanization",
        "website",
        "date_elected",
        "next_election",
    ]

    search_fields = [
        "tribe_full_name",
        "email",
        "first_name",
        "last_name",
    ]
    search_help_text = "Search by tribe name, email address, or official name."

    @admin.display(description="Emails")
    def display_email(self, obj):
        """Display email list as a readable string without curly braces."""
        if not obj.email:
            return "-"
        if isinstance(obj.email, list):
            return ", ".join(obj.email)
        return str(obj.email).strip("{}")


class StateTribeAdminForm(forms.ModelForm):
    """Takes in the ArrayField of multiple emails and 'normalizes' it"""

    email = forms.CharField(
        required=False,
        widget=EmailListWidget,
        help_text="Enter email addresses separated by commas",
    )

    class Meta:
        model = StateTribe
        fields = "__all__"

    def clean_email(self):
        """Split comma separated str into list for db"""
        value = self.cleaned_data.get("email")

        if not value:
            return []

        emails = []
        for email in value.split(","):
            email = email.strip()
            if email:
                emails.append(email)
        return emails


class StateTribeAdmin(ListHeaderAdmin, ImportExportRegistrarModelAdmin):
    """Admin for StateTribe"""

    form = StateTribeAdminForm

    list_display = [
        "tribe_name",
        "recognized_state",
        "authorizing_legislation",
        "tribal_leader_first_name",
        "tribal_leader_last_name",
        "suffix",
        "evidence_of_tribal_leader_designation",
        "display_email",
        "phone",
        "website",
        "address_line1",
        "address_line2",
        "city",
        "state_territory",
        "zipcode",
        "urbanization",
        "date_of_recognition",
        "additional_sources",
    ]

    search_fields = [
        "tribe_name",
        "tribal_leader_first_name",
        "tribal_leader_last_name",
        "email",
    ]
    search_help_text = "Search by tribe name, email address, or tribe leader name."

    @admin.display(description="Emails")
    def display_email(self, obj):
        """Display email list as a readable string without curly braces."""
        if not obj.email:
            return "-"
        if isinstance(obj.email, list):
            return ", ".join(obj.email)
        return str(obj.email).strip("{}")


class UserGroupAdmin(AuditedAdmin):
    """Overwrite the generated UserGroup admin class"""

    list_display = ["user_group"]

    fieldsets = ((None, {"fields": ("name", "permissions")}),)

    def formfield_for_dbfield(self, dbfield, **kwargs):
        field = super().formfield_for_dbfield(dbfield, **kwargs)
        if dbfield.name == "name":
            field.label = "Group name"
        if dbfield.name == "permissions":
            field.label = "User permissions"
        return field

    # We name the custom prop 'Group' because linter
    # is not allowing a short_description attr on it
    # This gets around the linter limitation, for now.
    @admin.display(description=_("Group"))
    def user_group(self, obj):
        return obj.name


class WaffleFlagAdmin(FlagAdmin):
    """Custom admin implementation of django-waffle's Flag class"""

    class Meta:
        """Contains meta information about this class"""

        model = models.WaffleFlag
        fields = "__all__"

    # Hack to get the dns_hosting flag to auto populate when you navigate to
    # the waffle flag page.
    def changelist_view(self, request, extra_context=None):
        if extra_context is None:
            extra_context = {}
        extra_context["dns_hosting"] = flag_is_active_for_user(request.user, "dns_hosting")

        # Loads "tabtitle" for this admin page so that on render the <title>
        # element will only have the model name instead of
        # the default string loaded by native Django admin code.
        # (Eg. instead of "Select waffle flags to change", display "Waffle Flags")
        # see "base_site.html" for the <title> code.
        extra_context["tabtitle"] = str(self.opts.verbose_name_plural).title()
        return super().changelist_view(request, extra_context=extra_context)


class DomainGroupAdmin(ListHeaderAdmin, ImportExportRegistrarModelAdmin):
    list_display = ["name", "portfolio"]


class SuborganizationAdmin(ListHeaderAdmin, ImportExportRegistrarModelAdmin):

    list_display = ["name", "portfolio"]
    autocomplete_fields = [
        "portfolio",
    ]
    search_fields = ["name"]
    search_help_text = "Search by suborganization."

    change_form_template = "django/admin/suborg_change_form.html"
    delete_confirmation_template = "django/admin/suborg_delete_confirmation_template.html"
    delete_selected_confirmation_template = "django/admin/suborg_delete_selected_confirmation_template.html"

    readonly_fields = []

    # Even though this is empty, I will leave it as a stub for easy changes in the future
    # rather than strip it out of our logic.
    analyst_readonly_fields = []  # type: ignore

    omb_analyst_readonly_fields = [
        "name",
        "portfolio",
        "city",
        "state_territory",
    ]

    def get_readonly_fields(self, request, obj=None):
        """Set the read-only state on form elements.
        We have conditions that determine which fields are read-only:
        admin user permissions and analyst (cisa or omb) status, so
        we'll use the baseline readonly_fields and extend it as needed.
        """
        readonly_fields = list(self.readonly_fields)

        if request.user.has_perm("registrar.full_access_permission"):
            return readonly_fields
        # Return restrictive Read-only fields for OMB analysts
        if request.user.groups.filter(name="omb_analysts_group").exists():
            readonly_fields.extend([field for field in self.omb_analyst_readonly_fields])
            return readonly_fields
        # Return restrictive Read-only fields for analysts and
        # users who might not belong to groups
        readonly_fields.extend([field for field in self.analyst_readonly_fields])
        return readonly_fields

    def change_view(self, request, object_id, form_url="", extra_context=None):
        """Add suborg's related domains and requests to context"""
        obj = self.get_object(request, object_id)

        # ---- Domain Requests
        domain_requests = DomainRequest.objects.filter(sub_organization=obj)
        sort_by = request.GET.get("sort_by", "requested_domain__name")
        domain_requests = domain_requests.order_by(sort_by)

        # ---- Domains
        domain_infos = DomainInformation.objects.filter(sub_organization=obj)
        domain_ids = domain_infos.values_list("domain", flat=True)
        domains = Domain.objects.filter(id__in=domain_ids).exclude(state=Domain.State.DELETED)

        extra_context = {"domain_requests": domain_requests, "domains": domains}
        return super().change_view(request, object_id, form_url, extra_context)

    def get_queryset(self, request):
        """Custom get_queryset to filter for OMB analysts."""
        qs = super().get_queryset(request)
        # Check if user is in OMB analysts group
        if request.user.groups.filter(name="omb_analysts_group").exists():
            return qs.filter(
                portfolio__organization_type=DomainRequest.OrganizationChoices.FEDERAL,
                portfolio__federal_agency__federal_type=BranchChoices.EXECUTIVE,
            )
        return qs

    def has_view_permission(self, request, obj=None):
        """Restrict view permissions based on group membership and model attributes."""
        if request.user.has_perm("registrar.full_access_permission"):
            return True
        if obj:
            if request.user.groups.filter(name="omb_analysts_group").exists():
                return (
                    obj.portfolio
                    and obj.portfolio.federal_agency
                    and obj.portfolio.federal_agency.federal_type == BranchChoices.EXECUTIVE
                )
        return super().has_view_permission(request, obj)

    def delete_view(self, request, object_id, extra_context=None):
        obj = self.get_object(request, object_id)
        domain_requests = DomainRequest.objects.filter(sub_organization=obj)
        domain_information = DomainInformation.objects.filter(sub_organization=obj)

        extra_context = {"domain_requests": domain_requests, "domain_information": domain_information}
        return super().delete_view(request, object_id, extra_context=extra_context)

    def _log_related_objects(self, user, affected_domain_and_domain_requests, suborg):

        for obj in affected_domain_and_domain_requests:

            LogEntry.objects.log_create(
                instance=obj,
                actor=user,
                action=LogEntry.Action.UPDATE,
                changes={"sub_organization": [str(suborg), None]},
                object_pk=str(obj.id),
            )

    def delete_model(self, request, obj):
        domain_requests = list(DomainRequest.objects.filter(sub_organization=obj))
        domains = list(DomainInformation.objects.filter(sub_organization=obj))
        super().delete_model(request, obj)

        self._log_related_objects(request.user, domain_requests, obj)

        self._log_related_objects(request.user, domains, obj)

    def delete_queryset(self, request, queryset):
        sub_orgs = list(queryset.prefetch_related("request_sub_organization", "information_sub_organization"))
        super().delete_queryset(request, queryset)

        for sub_org in sub_orgs:
            self._log_related_objects(request.user, sub_org.request_sub_organization.all(), sub_org)
            self._log_related_objects(request.user, sub_org.information_sub_organization.all(), sub_org)


class AllowedEmailAdmin(ListHeaderAdmin):
    class Meta:
        model = models.AllowedEmail

    list_display = ["email"]
    search_fields = ["email"]
    search_help_text = "Search by email."
    ordering = ["email"]


admin.site.unregister(LogEntry)  # Unregister the default registration

admin.site.register(LogEntry, CustomLogEntryAdmin)
admin.site.register(models.User, MyUserAdmin)
# Unregister the built-in Group model
admin.site.unregister(Group)
# Register UserGroup
admin.site.register(models.UserGroup, UserGroupAdmin)
admin.site.register(models.UserDomainRole, UserDomainRoleAdmin)
admin.site.register(models.Contact, ContactAdmin)
admin.site.register(models.DomainInvitation, DomainInvitationAdmin)
admin.site.register(models.DomainInformation, DomainInformationAdmin)
admin.site.register(models.Domain, DomainAdmin)
admin.site.register(models.DraftDomain, DraftDomainAdmin)
admin.site.register(models.FederalAgency, FederalAgencyAdmin)
admin.site.register(models.FederalTribe, FederalTribeAdmin)
admin.site.register(models.StateTribe, StateTribeAdmin)
admin.site.register(models.Host, MyHostAdmin)
admin.site.register(models.HostIP, HostIpAdmin)
admin.site.register(models.Website, WebsiteAdmin)
admin.site.register(models.PublicContact, PublicContactAdmin)
admin.site.register(models.DomainRequest, DomainRequestAdmin)
admin.site.register(models.TransitionDomain, TransitionDomainAdmin)
admin.site.register(models.VerifiedByStaff, VerifiedByStaffAdmin)
admin.site.register(models.PortfolioInvitation, PortfolioInvitationAdmin)
admin.site.register(models.Portfolio, PortfolioAdmin)
admin.site.register(models.DomainGroup, DomainGroupAdmin)
admin.site.register(models.Suborganization, SuborganizationAdmin)
admin.site.register(models.SeniorOfficial, SeniorOfficialAdmin)
admin.site.register(models.UserPortfolioPermission, UserPortfolioPermissionAdmin)
admin.site.register(models.AllowedEmail, AllowedEmailAdmin)

# Register our custom waffle implementations
admin.site.register(models.WaffleFlag, WaffleFlagAdmin)

# Unregister Switch and Sample from the waffle library
admin.site.unregister(Switch)
admin.site.unregister(Sample)
