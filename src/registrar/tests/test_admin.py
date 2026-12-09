from datetime import datetime
from django.utils import timezone
from django.test import TestCase, RequestFactory, Client, override_settings
from django.forms import modelform_factory
from django.contrib.admin.sites import AdminSite
from registrar import models
from registrar.utility.constants import BranchChoices
from registrar.utility.email import EmailSendingError
from registrar.utility.errors import MissingEmailError
from django_webtest import WebTest  # type: ignore
from api.tests.common import less_console_noise_decorator
from bs4 import BeautifulSoup
from django.urls import reverse
from registrar.admin import (
    DomainAdmin,
    DomainInvitationAdmin,
    DnsRecordAdmin,
    ListHeaderAdmin,
    MyUserAdmin,
    AuditedAdmin,
    ContactAdmin,
    DomainInformationAdmin,
    MyHostAdmin,
    PortfolioInvitationAdmin,
    UserPortfolioPermissionAdmin,
    UserDomainRoleAdmin,
    UserDomainRoleForm,
    UserPortfolioPermissionsForm,
    VerifiedByStaffAdmin,
    FsmModelResource,
    WebsiteAdmin,
    DraftDomainAdmin,
    FederalAgencyAdmin,
    PublicContactAdmin,
    TransitionDomainAdmin,
    UserGroupAdmin,
    PortfolioAdmin,
    TribalPortfolioAdminForm,
    SuborganizationAdmin,
)
from registrar.models import (
    Domain,
    DomainRequest,
    DomainInformation,
    DnsRecord,
    DraftDomain,
    User,
    DomainInvitation,
    Contact,
    PublicContact,
    Host,
    Website,
    FederalAgency,
    UserGroup,
    TransitionDomain,
    Portfolio,
    Suborganization,
    UserPortfolioPermission,
    UserDomainRole,
    SeniorOfficial,
    FederalTribe,
    StateTribe,
    PortfolioInvitation,
    VerifiedByStaff,
)
from .common import (
    MockDbForSharedTests,
    AuditedAdminMockData,
    completed_domain_request,
    create_omb_analyst_user,
    create_test_user,
    generic_domain_object,
    less_console_noise,
    mock_user,
    create_superuser,
    create_user,
    multiple_unalphabetical_domain_objects,
    GenericTestHelper,
)
from registrar.models.utility.portfolio_helper import UserPortfolioPermissionChoices, UserPortfolioRoleChoices
from registrar.utility.enums import DNSRecordTypes
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.auth import get_user_model
from django.contrib import messages
from django.db import transaction, IntegrityError
from unittest.mock import ANY, call, patch, Mock
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from waffle.testutils import override_flag

import logging

logger = logging.getLogger(__name__)


class TestFsmModelResource(TestCase):
    def setUp(self):
        self.resource = FsmModelResource()

    @less_console_noise_decorator
    def test_init_instance(self):
        """Test initializing an instance of a class with a FSM field"""

        # Mock a row with FSMField data
        row_data = {"state": "ready"}

        self.resource._meta.model = Domain

        instance = self.resource.init_instance(row=row_data)

        # Assert that the instance is initialized correctly
        self.assertIsInstance(instance, Domain)
        self.assertEqual(instance.state, "ready")

    @less_console_noise_decorator
    def test_import_field(self):
        """Test that importing a field does not import FSM field"""

        # Mock a FSMField and a non-FSM-field
        fsm_field_mock = Mock(attribute="state", column_name="state")
        field_mock = Mock(attribute="name", column_name="name")
        # Mock the data
        data_mock = {"state": "unknown", "name": "test"}
        # Define a mock Domain
        obj = Domain(state=Domain.State.UNKNOWN, name="test")

        # Mock the save() method of fields so that we can test if save is called
        # save() is only supposed to be called for non FSM fields
        field_mock.save = Mock()
        fsm_field_mock.save = Mock()

        # Call the method with FSMField and non-FSMField
        self.resource.import_field(fsm_field_mock, obj, data=data_mock, is_m2m=False)
        self.resource.import_field(field_mock, obj, data=data_mock, is_m2m=False)

        # Assert that field.save() in super().import_field() is called only for non-FSMField
        field_mock.save.assert_called_once()
        fsm_field_mock.save.assert_not_called()


class TestDomainInvitationAdmin(WebTest):
    """Tests for the DomainInvitationAdmin class as super user

    Notes:
      all tests share superuser; do not change this model in tests
      tests have available superuser, client, and admin
    """

    # csrf checks do not work with WebTest.
    # We disable them here. TODO for another ticket.
    csrf_checks = False

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.site = AdminSite()
        cls.factory = RequestFactory()

    def setUp(self):
        super().setUp()
        self.superuser = create_superuser()
        self.cisa_analyst = create_user()
        self.omb_analyst = create_omb_analyst_user()
        self.admin = ListHeaderAdmin(model=DomainInvitationAdmin, admin_site=AdminSite())
        self.domain = Domain.objects.create(name="example.com")
        self.fed_agency = FederalAgency.objects.create(
            agency="New FedExec Agency", federal_type=BranchChoices.EXECUTIVE
        )
        self.portfolio = Portfolio.objects.create(organization_name="new portfolio", requester=self.superuser)
        self.domain_info = DomainInformation.objects.create(
            domain=self.domain, portfolio=self.portfolio, requester=self.superuser
        )
        """Create a client object"""
        self.client = Client(HTTP_HOST="localhost:8080")
        self.client.force_login(self.superuser)
        self.app.set_user(self.superuser.username)

    def tearDown(self):
        """Delete all DomainInvitation objects"""
        PortfolioInvitation.objects.all().delete()
        DomainInvitation.objects.all().delete()
        DomainInformation.objects.all().delete()
        Portfolio.objects.all().delete()
        self.fed_agency.delete()
        Domain.objects.all().delete()
        Contact.objects.all().delete()
        User.objects.all().delete()

    @less_console_noise_decorator
    def test_analyst_view(self):
        """Ensure regular analysts can view domain invitations."""
        invitation = DomainInvitation.objects.create(email="test@example.com", domain=self.domain)
        self.client.force_login(self.cisa_analyst)
        response = self.client.get(reverse("admin:registrar_domaininvitation_changelist"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, invitation.email)

    @less_console_noise_decorator
    def test_omb_analyst_view_non_feb_domain(self):
        """Ensure OMB analysts cannot view non-federal domains."""
        invitation = DomainInvitation.objects.create(email="test@example.com", domain=self.domain)
        self.client.force_login(self.omb_analyst)
        response = self.client.get(reverse("admin:registrar_domaininvitation_changelist"))
        self.assertNotContains(response, invitation.email)

    @less_console_noise_decorator
    def test_omb_analyst_view_feb_domain(self):
        """Ensure OMB analysts can view federal executive branch domains."""
        invitation = DomainInvitation.objects.create(email="test@example.com", domain=self.domain)
        self.portfolio.organization_type = DomainRequest.OrganizationChoices.FEDERAL
        self.portfolio.federal_agency = self.fed_agency
        self.portfolio.save()
        self.client.force_login(self.omb_analyst)
        response = self.client.get(reverse("admin:registrar_domaininvitation_changelist"))
        self.assertContains(response, invitation.email)

    @less_console_noise_decorator
    def test_superuser_view(self):
        """Ensure superusers can view domain invitations."""
        invitation = DomainInvitation.objects.create(email="test@example.com", domain=self.domain)
        response = self.client.get(reverse("admin:registrar_domaininvitation_changelist"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, invitation.email)

    @less_console_noise_decorator
    def test_analyst_change(self):
        """Ensure regular analysts can view domain invitations but not update."""
        invitation = DomainInvitation.objects.create(email="test@example.com", domain=self.domain)
        self.client.force_login(self.cisa_analyst)
        response = self.client.get(reverse("admin:registrar_domaininvitation_change", args=[invitation.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, invitation.email)
        # test whether fields are readonly or editable
        self.assertNotContains(response, "id_domain")
        self.assertNotContains(response, "id_email")
        self.assertContains(response, "closelink")
        self.assertNotContains(response, "Save")
        self.assertNotContains(response, "Delete")

    @less_console_noise_decorator
    def test_omb_analyst_change_non_feb_domain(self):
        """Ensure OMB analysts cannot change non-federal domains."""
        invitation = DomainInvitation.objects.create(email="test@example.com", domain=self.domain)
        self.client.force_login(self.omb_analyst)
        response = self.client.get(reverse("admin:registrar_domaininvitation_change", args=[invitation.id]))
        self.assertEqual(response.status_code, 302)

    @less_console_noise_decorator
    def test_omb_analyst_change_feb_domain(self):
        """Ensure OMB analysts can view federal executive branch domains."""
        invitation = DomainInvitation.objects.create(email="test@example.com", domain=self.domain)
        # update domain
        self.portfolio.organization_type = DomainRequest.OrganizationChoices.FEDERAL
        self.portfolio.federal_agency = self.fed_agency
        self.portfolio.save()
        self.client.force_login(self.omb_analyst)
        response = self.client.get(reverse("admin:registrar_domaininvitation_change", args=[invitation.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, invitation.email)
        # test whether fields are readonly or editable
        self.assertNotContains(response, "id_domain")
        self.assertNotContains(response, "id_email")
        self.assertContains(response, "closelink")
        self.assertNotContains(response, "Save")
        self.assertNotContains(response, "Delete")

    @less_console_noise_decorator
    def test_superuser_change(self):
        """Ensure superusers can change domain invitations."""
        invitation = DomainInvitation.objects.create(email="test@example.com", domain=self.domain)
        response = self.client.get(reverse("admin:registrar_domaininvitation_change", args=[invitation.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, invitation.email)
        # test whether fields are readonly or editable
        self.assertContains(response, "id_domain")
        self.assertContains(response, "id_email")
        self.assertNotContains(response, "closelink")
        self.assertContains(response, "Save")
        self.assertContains(response, "Delete")

    @less_console_noise_decorator
    def test_omb_analyst_filter_feb_domain(self):
        """Ensure OMB analysts can apply filters and only federal executive branch domains show."""
        # create invitation on domain that is not FEB
        invitation = DomainInvitation.objects.create(email="test@example.com", domain=self.domain)
        self.client.force_login(self.omb_analyst)
        response = self.client.get(
            reverse("admin:registrar_domaininvitation_changelist"),
            {"status": DomainInvitation.DomainInvitationStatus.INVITED},
        )
        self.assertNotContains(response, invitation.email)
        # update domain
        self.portfolio.organization_type = DomainRequest.OrganizationChoices.FEDERAL
        self.portfolio.federal_agency = self.fed_agency
        self.portfolio.save()
        response = self.client.get(
            reverse("admin:registrar_domaininvitation_changelist"),
            {"status": DomainInvitation.DomainInvitationStatus.INVITED},
        )
        self.assertContains(response, invitation.email)

    @less_console_noise_decorator
    def test_has_model_description(self):
        """Tests if this model has a model description on the table view"""
        self.client.force_login(self.superuser)
        response = self.client.get(
            "/admin/registrar/domaininvitation/",
            follow=True,
        )

        # Make sure that the page is loaded correctly
        self.assertEqual(response.status_code, 200)

        # Test for a description snippet
        self.assertContains(
            response, "This table contains all individuals who have been invited to manage a .gov domain."
        )
        self.assertContains(response, "Show more")

    @less_console_noise_decorator
    def test_has_change_form_description(self):
        """Tests if this model has a model description on the change form view"""
        self.client.force_login(self.superuser)

        domain, _ = Domain.objects.get_or_create(name="systemofadown.com")

        domain_invitation, _ = DomainInvitation.objects.get_or_create(email="toxicity@systemofadown.com", domain=domain)

        response = self.client.get(
            "/admin/registrar/domaininvitation/{}/change/".format(domain_invitation.pk),
            follow=True,
        )

        # Make sure that the page is loaded correctly
        self.assertEqual(response.status_code, 200)

        # Test for a description snippet
        self.assertContains(
            response,
            "If you invite someone to a domain here, it will trigger email notifications.",
        )

    @less_console_noise_decorator
    def test_get_filters(self):
        """Ensures that our filters are displaying correctly"""
        with less_console_noise():
            self.client.force_login(self.superuser)

            response = self.client.get(
                "/admin/registrar/domaininvitation/",
                {},
                follow=True,
            )

            # Assert that the filters are added
            self.assertContains(response, "invited", count=4)
            self.assertContains(response, "Invited", count=1)
            self.assertContains(response, "retrieved", count=2)
            self.assertContains(response, "Retrieved", count=1)

            # Check for the HTML context specificially
            invited_html = '<a id="status-filter-invited" href="?status__exact=invited">Invited</a>'
            retrieved_html = '<a id="status-filter-retrieved" href="?status__exact=retrieved">Retrieved</a>'

            self.assertContains(response, invited_html, count=1)
            self.assertContains(response, retrieved_html, count=1)

    @GenericTestHelper.switch_to_enterprise_mode_wrapper
    @less_console_noise_decorator
    @patch("registrar.admin.send_domain_invitation_email")
    @patch("registrar.admin.send_portfolio_invitation_email")
    @patch("django.contrib.messages.success")
    def test_add_domain_invitation_success_when_user_not_portfolio_member(
        self, mock_messages_success, mock_send_portfolio_email, mock_send_domain_email
    ):
        """Test saving a domain invitation when the user exists and is not a portfolio member.

        Should send out domain and portfolio invites.
        Should trigger success messages for both email sends.
        Should attempt to retrieve the domain invitation.
        Should attempt to retrieve the portfolio invitation."""

        user = User.objects.create_user(email="test@example.com", username="username")

        # Create a domain invitation instance
        invitation = DomainInvitation(email="test@example.com", domain=self.domain)

        admin_instance = DomainInvitationAdmin(DomainInvitation, admin_site=None)

        # Create a request object
        request = self.factory.post("/admin/registrar/DomainInvitation/add/")
        request.user = self.superuser

        admin_instance.save_model(request, invitation, form=None, change=False)

        # Assert sends appropriate emails - domain and portfolio invites
        mock_send_domain_email.assert_called_once_with(
            email="test@example.com",
            requestor=self.superuser,
            domains=self.domain,
            is_member_of_different_org=None,
            requested_user=user,
        )
        mock_send_portfolio_email.assert_called_once_with(
            email="test@example.com",
            requestor=self.superuser,
            portfolio=self.portfolio,
            is_admin_invitation=False,
        )

        # Assert success message
        mock_messages_success.assert_has_calls(
            [
                call(request, "test@example.com has been invited to become a member of new portfolio"),
                call(request, "test@example.com has been invited to the domain: example.com"),
            ]
        )

        # Assert the invitations were saved
        self.assertEqual(DomainInvitation.objects.count(), 1)
        self.assertEqual(DomainInvitation.objects.first().email, "test@example.com")
        self.assertEqual(PortfolioInvitation.objects.count(), 1)
        self.assertEqual(PortfolioInvitation.objects.first().email, "test@example.com")

        # Assert invitations were retrieved
        domain_invitation = DomainInvitation.objects.get(email=user.email, domain=self.domain)
        portfolio_invitation = PortfolioInvitation.objects.get(email=user.email, portfolio=self.portfolio)

        self.assertEqual(domain_invitation.status, DomainInvitation.DomainInvitationStatus.RETRIEVED)
        self.assertEqual(portfolio_invitation.status, PortfolioInvitation.PortfolioInvitationStatus.RETRIEVED)
        self.assertEqual(UserDomainRole.objects.count(), 1)
        self.assertEqual(UserDomainRole.objects.first().user, user)
        self.assertEqual(UserPortfolioPermission.objects.count(), 1)
        self.assertEqual(UserPortfolioPermission.objects.first().user, user)

    @GenericTestHelper.switch_to_enterprise_mode_wrapper
    @less_console_noise_decorator
    @override_flag("multiple_portfolios", active=True)
    @patch("registrar.admin.send_domain_invitation_email")
    @patch("registrar.admin.send_portfolio_invitation_email")
    @patch("django.contrib.messages.success")
    def test_add_domain_invitation_success_when_user_not_portfolio_member_and_multiple_portfolio_feature_on(
        self, mock_messages_success, mock_send_portfolio_email, mock_send_domain_email
    ):
        """Test saving a domain invitation when the user exists and multiple_portfolio flag is on.

        Should send out a domain invitation.
        Should not send a out portfolio invitation.
        Should trigger success message for the domain invitation.
        Should retrieve the domain invitation.
        Should not create a portfolio invitation.

        NOTE: This test may need to be reworked when the multiple_portfolio flag is fully fleshed out.
        """

        user = User.objects.create_user(email="test@example.com", username="username")

        # Create a domain invitation instance
        invitation = DomainInvitation(email="test@example.com", domain=self.domain)

        admin_instance = DomainInvitationAdmin(DomainInvitation, admin_site=None)

        # Create a request object
        request = self.factory.post("/admin/registrar/DomainInvitation/add/")
        request.user = self.superuser

        admin_instance.save_model(request, invitation, form=None, change=False)

        # Assert sends appropriate emails - domain but not portfolio
        mock_send_domain_email.assert_called_once_with(
            email="test@example.com",
            requestor=self.superuser,
            domains=self.domain,
            is_member_of_different_org=None,
            requested_user=user,
        )
        mock_send_portfolio_email.assert_not_called()

        # Assert correct invite was created
        self.assertEqual(DomainInvitation.objects.count(), 1)
        self.assertEqual(PortfolioInvitation.objects.count(), 0)

        # Assert success message
        mock_messages_success.assert_called_once_with(
            request, "test@example.com has been invited to the domain: example.com"
        )

        # Assert the domain invitation was saved
        self.assertEqual(DomainInvitation.objects.count(), 1)
        self.assertEqual(DomainInvitation.objects.first().email, "test@example.com")
        self.assertEqual(PortfolioInvitation.objects.count(), 0)

        # Assert the domain invitation was retrieved
        domain_invitation = DomainInvitation.objects.get(email=user.email, domain=self.domain)

        self.assertEqual(domain_invitation.status, DomainInvitation.DomainInvitationStatus.RETRIEVED)
        self.assertEqual(UserDomainRole.objects.count(), 1)
        self.assertEqual(UserDomainRole.objects.first().user, user)
        self.assertEqual(UserPortfolioPermission.objects.count(), 0)

    @GenericTestHelper.switch_to_enterprise_mode_wrapper
    @less_console_noise_decorator
    @patch("registrar.admin.send_domain_invitation_email")
    @patch("registrar.admin.send_portfolio_invitation_email")
    @patch("django.contrib.messages.success")
    def test_add_domain_invitation_success_when_user_existing_portfolio_member(
        self, mock_messages_success, mock_send_portfolio_email, mock_send_domain_email
    ):
        """Test saving a domain invitation when the user exists and a portfolio invitation exists.

        Should send out domain invitation only.
        Should trigger success message for the domain invitation.
        Should retrieve the domain invitation.
        Integrated testing for casing normalization to lowercase for email Domain Invitation
        """

        user = User.objects.create_user(email="test@example.com", username="username")

        # Create a domain invitation instance
        invitation = DomainInvitation(email="TEST@example.com", domain=self.domain)

        UserPortfolioPermission.objects.create(
            user=user, portfolio=self.portfolio, roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER]
        )

        admin_instance = DomainInvitationAdmin(DomainInvitation, admin_site=None)

        # Create a request object
        request = self.factory.post("/admin/registrar/DomainInvitation/add/")
        request.user = self.superuser

        # Patch the retrieve method to ensure it is not called
        with patch.object(DomainInvitation, "retrieve") as domain_invitation_mock_retrieve:
            with patch.object(PortfolioInvitation, "retrieve") as portfolio_invitation_mock_retrieve:
                admin_instance.save_model(request, invitation, form=None, change=False)

        # Assert sends appropriate emails - domain and portfolio invites
        mock_send_domain_email.assert_called_once_with(
            email="test@example.com",
            requestor=self.superuser,
            domains=self.domain,
            is_member_of_different_org=None,
            requested_user=user,
        )
        mock_send_portfolio_email.assert_not_called

        # Assert retrieve was not called
        domain_invitation_mock_retrieve.assert_called_once()
        portfolio_invitation_mock_retrieve.assert_not_called()

        # Assert success message
        mock_messages_success.assert_called_once_with(
            request, "test@example.com has been invited to the domain: example.com"
        )

        # Assert the invitations were saved
        self.assertEqual(DomainInvitation.objects.count(), 1)
        self.assertEqual(DomainInvitation.objects.first().email, "test@example.com")
        self.assertEqual(PortfolioInvitation.objects.count(), 0)

    @GenericTestHelper.switch_to_enterprise_mode_wrapper
    @less_console_noise_decorator
    @patch("registrar.admin.send_domain_invitation_email")
    @patch("registrar.admin.send_portfolio_invitation_email")
    @patch("django.contrib.messages.error")
    def test_add_domain_invitation_when_user_not_portfolio_member_raises_exception_sending_portfolio_email(
        self, mock_messages_error, mock_send_portfolio_email, mock_send_domain_email
    ):
        """Test saving a domain invitation when the user exists and is not a portfolio member raises
        sending portfolio email exception.

        Should only attempt to send the portfolio invitation.
        Should trigger error message on portfolio invitation.
        Should not attempt to retrieve the domain invitation."""

        mock_send_portfolio_email.side_effect = MissingEmailError("craving a burger")

        User.objects.create_user(email="test@example.com", username="username")

        # Create a domain invitation instance
        invitation = DomainInvitation(email="test@example.com", domain=self.domain)

        admin_instance = DomainInvitationAdmin(DomainInvitation, admin_site=None)

        # Create a request object
        request = self.factory.post("/admin/registrar/DomainInvitation/add/")
        request.user = self.superuser

        # Patch the retrieve method to ensure it is not called
        with patch.object(DomainInvitation, "retrieve") as domain_invitation_mock_retrieve:
            with patch.object(PortfolioInvitation, "retrieve") as portfolio_invitation_mock_retrieve:
                admin_instance.save_model(request, invitation, form=None, change=False)

        # Assert sends appropriate emails - domain and portfolio invites
        mock_send_domain_email.assert_not_called()
        mock_send_portfolio_email.assert_called_once_with(
            email="test@example.com",
            requestor=self.superuser,
            portfolio=self.portfolio,
            is_admin_invitation=False,
        )

        # Assert retrieve on domain invite only was called
        domain_invitation_mock_retrieve.assert_not_called()
        portfolio_invitation_mock_retrieve.assert_not_called()

        # Assert error message
        mock_messages_error.assert_called_once_with(
            request, "Can't send invitation email. No email is associated with your user account."
        )

        # Assert the invitations were saved
        self.assertEqual(DomainInvitation.objects.count(), 0)
        self.assertEqual(PortfolioInvitation.objects.count(), 0)

    @GenericTestHelper.switch_to_enterprise_mode_wrapper
    @less_console_noise_decorator
    @patch("registrar.admin.send_domain_invitation_email")
    @patch("registrar.admin.send_portfolio_invitation_email")
    @patch("django.contrib.messages.success")
    @patch("django.contrib.messages.error")
    def test_add_domain_invitation_when_user_not_portfolio_member_raises_exception_sending_domain_email(
        self, mock_messages_error, mock_messages_success, mock_send_portfolio_email, mock_send_domain_email
    ):
        """Test saving a domain invitation when the user exists and is not a portfolio member raises
        sending domain email exception.

        Should send out the portfolio invitation and attempt to send the domain invitation.
        Should trigger portfolio invitation success message.
        Should trigger domain invitation error message.
        Should not attempt to retrieve the domain invitation.
        Should attempt to retrieve the portfolio invitation."""

        mock_send_domain_email.side_effect = MissingEmailError("craving a burger")

        user = User.objects.create_user(email="test@example.com", username="username")

        # Create a domain invitation instance
        invitation = DomainInvitation(email="test@example.com", domain=self.domain)

        admin_instance = DomainInvitationAdmin(DomainInvitation, admin_site=None)

        # Create a request object
        request = self.factory.post("/admin/registrar/DomainInvitation/add/")
        request.user = self.superuser

        # Patch the retrieve method to ensure it is not called
        with patch.object(DomainInvitation, "retrieve") as domain_invitation_mock_retrieve:
            with patch.object(PortfolioInvitation, "retrieve") as portfolio_invitation_mock_retrieve:
                admin_instance.save_model(request, invitation, form=None, change=False)

        # Assert sends appropriate emails - domain and portfolio invites
        mock_send_domain_email.assert_called_once_with(
            email="test@example.com",
            requestor=self.superuser,
            domains=self.domain,
            is_member_of_different_org=None,
            requested_user=user,
        )
        mock_send_portfolio_email.assert_called_once_with(
            email="test@example.com",
            requestor=self.superuser,
            portfolio=self.portfolio,
            is_admin_invitation=False,
        )

        # Assert retrieve on domain invite only was called
        domain_invitation_mock_retrieve.assert_not_called()
        portfolio_invitation_mock_retrieve.assert_called_once()

        # Assert success message
        mock_messages_success.assert_called_once_with(
            request, "test@example.com has been invited to become a member of new portfolio"
        )

        # Assert error message
        mock_messages_error.assert_called_once_with(
            request, "Can't send invitation email. No email is associated with your user account."
        )

        # Assert the invitations were saved
        self.assertEqual(DomainInvitation.objects.count(), 0)
        self.assertEqual(PortfolioInvitation.objects.count(), 1)

    @GenericTestHelper.switch_to_enterprise_mode_wrapper
    @less_console_noise_decorator
    @patch("registrar.admin.send_domain_invitation_email")
    @patch("registrar.admin.send_portfolio_invitation_email")
    @patch("django.contrib.messages.success")
    @patch("django.contrib.messages.error")
    def test_add_domain_invitation_when_user_existing_portfolio_member_raises_exception_sending_domain_email(
        self, mock_messages_error, mock_messages_success, mock_send_portfolio_email, mock_send_domain_email
    ):
        """Test saving a domain invitation when the user exists and is not a portfolio member raises
        sending domain email exception.

        Should send out the portfolio invitation and attempt to send the domain invitation.
        Should trigger portfolio invitation success message.
        Should trigger domain invitation error message.
        Should not attempt to retrieve the domain invitation.
        Should attempt to retrieve the portfolio invitation."""

        mock_send_domain_email.side_effect = MissingEmailError("craving a burger")

        user = User.objects.create_user(email="test@example.com", username="username")

        UserPortfolioPermission.objects.create(
            user=user, portfolio=self.portfolio, roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER]
        )

        # Create a domain invitation instance
        invitation = DomainInvitation(email="test@example.com", domain=self.domain)

        admin_instance = DomainInvitationAdmin(DomainInvitation, admin_site=None)

        # Create a request object
        request = self.factory.post("/admin/registrar/DomainInvitation/add/")
        request.user = self.superuser

        # Patch the retrieve method to ensure it is not called
        with patch.object(DomainInvitation, "retrieve") as domain_invitation_mock_retrieve:
            with patch.object(PortfolioInvitation, "retrieve") as portfolio_invitation_mock_retrieve:
                admin_instance.save_model(request, invitation, form=None, change=False)

        # Assert sends appropriate emails - domain and portfolio invites
        mock_send_domain_email.assert_called_once_with(
            email="test@example.com",
            requestor=self.superuser,
            domains=self.domain,
            is_member_of_different_org=None,
            requested_user=user,
        )
        mock_send_portfolio_email.assert_not_called()

        # Assert retrieve on domain invite only was called
        domain_invitation_mock_retrieve.assert_not_called()
        portfolio_invitation_mock_retrieve.assert_not_called()

        # Assert success message
        mock_messages_success.assert_not_called()

        # Assert error message
        mock_messages_error.assert_called_once_with(
            request, "Can't send invitation email. No email is associated with your user account."
        )

        # Assert the invitations were saved
        self.assertEqual(DomainInvitation.objects.count(), 0)
        self.assertEqual(PortfolioInvitation.objects.count(), 0)

    @GenericTestHelper.switch_to_enterprise_mode_wrapper
    @less_console_noise_decorator
    @patch("registrar.admin.send_domain_invitation_email")
    @patch("registrar.admin.send_portfolio_invitation_email")
    @patch("django.contrib.messages.success")
    def test_add_domain_invitation_success_when_email_not_portfolio_member(
        self, mock_messages_success, mock_send_portfolio_email, mock_send_domain_email
    ):
        """Test saving a domain invitation when the user does not exist.

        Should send out domain and portfolio invitations.
        Should trigger success messages.
        Should not attempt to retrieve the domain invitation.
        Should not attempt to retrieve the portfolio invitation."""
        # Create a domain invitation instance
        invitation = DomainInvitation(email="nonexistent@example.com", domain=self.domain)

        admin_instance = DomainInvitationAdmin(DomainInvitation, admin_site=None)

        # Create a request object
        request = self.factory.post("/admin/registrar/DomainInvitation/add/")
        request.user = self.superuser

        # Patch the retrieve method to ensure it is not called
        with patch.object(DomainInvitation, "retrieve") as domain_invitation_mock_retrieve:
            with patch.object(PortfolioInvitation, "retrieve") as portfolio_invitation_mock_retrieve:
                admin_instance.save_model(request, invitation, form=None, change=False)

        # Assert sends appropriate emails - domain and portfolio invites
        mock_send_domain_email.assert_called_once_with(
            email="nonexistent@example.com",
            requestor=self.superuser,
            domains=self.domain,
            is_member_of_different_org=None,
            requested_user=None,
        )
        mock_send_portfolio_email.assert_called_once_with(
            email="nonexistent@example.com",
            requestor=self.superuser,
            portfolio=self.portfolio,
            is_admin_invitation=False,
        )

        # Assert retrieve was not called
        domain_invitation_mock_retrieve.assert_not_called()
        portfolio_invitation_mock_retrieve.assert_not_called()

        # Assert success message
        mock_messages_success.assert_has_calls(
            [
                call(request, "nonexistent@example.com has been invited to become a member of new portfolio"),
                call(request, "nonexistent@example.com has been invited to the domain: example.com"),
            ]
        )

        # Assert the invitations were saved
        self.assertEqual(DomainInvitation.objects.count(), 1)
        self.assertEqual(DomainInvitation.objects.first().email, "nonexistent@example.com")
        self.assertEqual(PortfolioInvitation.objects.count(), 1)
        self.assertEqual(PortfolioInvitation.objects.first().email, "nonexistent@example.com")

    @GenericTestHelper.switch_to_enterprise_mode_wrapper
    @less_console_noise_decorator
    @override_flag("multiple_portfolios", active=True)
    @patch("registrar.admin.send_domain_invitation_email")
    @patch("registrar.admin.send_portfolio_invitation_email")
    @patch("django.contrib.messages.success")
    def test_add_domain_invitation_success_when_email_not_portfolio_member_and_multiple_portfolio_feature_on(
        self, mock_messages_success, mock_send_portfolio_email, mock_send_domain_email
    ):
        """Test saving a domain invitation when the user does not exist and multiple_portfolio flag is on.

        Should send out a domain invitation.
        Should not send a out portfolio invitation.
        Should trigger success message for domain invitation.
        Should not retrieve the domain invitation.
        Should not create a portfolio invitation."""
        # Create a domain invitation instance
        invitation = DomainInvitation(email="nonexistent@example.com", domain=self.domain)

        admin_instance = DomainInvitationAdmin(DomainInvitation, admin_site=None)

        # Create a request object
        request = self.factory.post("/admin/registrar/DomainInvitation/add/")
        request.user = self.superuser

        # Patch the retrieve method to ensure it is not called
        with patch.object(DomainInvitation, "retrieve") as domain_invitation_mock_retrieve:
            with patch.object(PortfolioInvitation, "retrieve") as portfolio_invitation_mock_retrieve:
                admin_instance.save_model(request, invitation, form=None, change=False)

        # Assert sends appropriate emails - domain but not portfolio
        mock_send_domain_email.assert_called_once_with(
            email="nonexistent@example.com",
            requestor=self.superuser,
            domains=self.domain,
            is_member_of_different_org=None,
            requested_user=None,
        )
        mock_send_portfolio_email.assert_not_called()

        # Assert retrieve on domain invite only was called
        domain_invitation_mock_retrieve.assert_not_called()
        portfolio_invitation_mock_retrieve.assert_not_called()

        # Assert success message
        mock_messages_success.assert_called_once_with(
            request, "nonexistent@example.com has been invited to the domain: example.com"
        )

        # Assert the domain invitation was saved
        self.assertEqual(DomainInvitation.objects.count(), 1)
        self.assertEqual(DomainInvitation.objects.first().email, "nonexistent@example.com")
        self.assertEqual(PortfolioInvitation.objects.count(), 0)

    @GenericTestHelper.switch_to_enterprise_mode_wrapper
    @less_console_noise_decorator
    @patch("registrar.admin.send_domain_invitation_email")
    @patch("registrar.admin.send_portfolio_invitation_email")
    @patch("django.contrib.messages.success")
    def test_add_domain_invitation_success_when_email_existing_portfolio_invitation(
        self, mock_messages_success, mock_send_portfolio_email, mock_send_domain_email
    ):
        """Test saving a domain invitation when the user does not exist and a portfolio invitation exists.

        Should send out domain invitation only.
        Should trigger success message for the domain invitation.
        Should not attempt to retrieve the domain invitation.
        Should not attempt to retrieve the portfolio invitation."""

        PortfolioInvitation.objects.create(
            email="nonexistent@example.com",
            portfolio=self.portfolio,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER],
        )

        # Create a domain invitation instance
        invitation = DomainInvitation(email="nonexistent@example.com", domain=self.domain)

        admin_instance = DomainInvitationAdmin(DomainInvitation, admin_site=None)

        # Create a request object
        request = self.factory.post("/admin/registrar/DomainInvitation/add/")
        request.user = self.superuser

        # Patch the retrieve method to ensure it is not called
        with patch.object(DomainInvitation, "retrieve") as domain_invitation_mock_retrieve:
            with patch.object(PortfolioInvitation, "retrieve") as portfolio_invitation_mock_retrieve:
                admin_instance.save_model(request, invitation, form=None, change=False)

        # Assert sends appropriate emails - domain and portfolio invites
        mock_send_domain_email.assert_called_once_with(
            email="nonexistent@example.com",
            requestor=self.superuser,
            domains=self.domain,
            is_member_of_different_org=False,
            requested_user=None,
        )
        mock_send_portfolio_email.assert_not_called

        # Assert retrieve was not called
        domain_invitation_mock_retrieve.assert_not_called()
        portfolio_invitation_mock_retrieve.assert_not_called()

        # Assert success message
        mock_messages_success.assert_called_once_with(
            request, "nonexistent@example.com has been invited to the domain: example.com"
        )

        # Assert the invitations were saved
        self.assertEqual(DomainInvitation.objects.count(), 1)
        self.assertEqual(DomainInvitation.objects.first().email, "nonexistent@example.com")
        self.assertEqual(PortfolioInvitation.objects.count(), 1)
        self.assertEqual(PortfolioInvitation.objects.first().email, "nonexistent@example.com")

    @GenericTestHelper.switch_to_enterprise_mode_wrapper
    @less_console_noise_decorator
    @patch("registrar.admin.send_domain_invitation_email")
    @patch("registrar.admin.send_portfolio_invitation_email")
    @patch("django.contrib.messages.error")
    def test_add_domain_invitation_when_user_not_portfolio_email_raises_exception_sending_portfolio_email(
        self, mock_messages_error, mock_send_portfolio_email, mock_send_domain_email
    ):
        """Test saving a domain invitation when the user exists and is not a portfolio member raises
        sending portfolio email exception.

        Should only attempt to send the portfolio invitation.
        Should trigger error message on portfolio invitation.
        Should not attempt to retrieve the domain invitation.
        Should not attempt to retrieve the portfolio invitation."""

        mock_send_portfolio_email.side_effect = MissingEmailError("craving a burger")

        # Create a domain invitation instance
        invitation = DomainInvitation(email="nonexistent@example.com", domain=self.domain)

        admin_instance = DomainInvitationAdmin(DomainInvitation, admin_site=None)

        # Create a request object
        request = self.factory.post("/admin/registrar/DomainInvitation/add/")
        request.user = self.superuser

        # Patch the retrieve method to ensure it is not called
        with patch.object(DomainInvitation, "retrieve") as domain_invitation_mock_retrieve:
            with patch.object(PortfolioInvitation, "retrieve") as portfolio_invitation_mock_retrieve:
                admin_instance.save_model(request, invitation, form=None, change=False)

        # Assert sends appropriate emails - domain and portfolio invites
        mock_send_domain_email.assert_not_called()
        mock_send_portfolio_email.assert_called_once_with(
            email="nonexistent@example.com",
            requestor=self.superuser,
            portfolio=self.portfolio,
            is_admin_invitation=False,
        )

        # Assert retrieve on domain invite only was called
        domain_invitation_mock_retrieve.assert_not_called()
        portfolio_invitation_mock_retrieve.assert_not_called()

        # Assert error message
        mock_messages_error.assert_called_once_with(
            request, "Can't send invitation email. No email is associated with your user account."
        )

        # Assert the invitations were saved
        self.assertEqual(DomainInvitation.objects.count(), 0)
        self.assertEqual(PortfolioInvitation.objects.count(), 0)

    @GenericTestHelper.switch_to_enterprise_mode_wrapper
    @less_console_noise_decorator
    @patch("registrar.admin.send_domain_invitation_email")
    @patch("registrar.admin.send_portfolio_invitation_email")
    @patch("django.contrib.messages.success")
    @patch("django.contrib.messages.error")
    def test_add_domain_invitation_when_user_not_portfolio_email_raises_exception_sending_domain_email(
        self, mock_messages_error, mock_messages_success, mock_send_portfolio_email, mock_send_domain_email
    ):
        """Test saving a domain invitation when the user exists and is not a portfolio member
        raises sending domain email exception.

        Should send out the portfolio invitation and attempt to send the domain invitation.
        Should trigger portfolio invitation success message.
        Should trigger domain invitation error message.
        Should not attempt to retrieve the domain invitation.
        Should attempt to retrieve the portfolio invitation."""

        mock_send_domain_email.side_effect = MissingEmailError("craving a burger")

        # Create a domain invitation instance
        invitation = DomainInvitation(email="nonexistent@example.com", domain=self.domain)

        admin_instance = DomainInvitationAdmin(DomainInvitation, admin_site=None)

        # Create a request object
        request = self.factory.post("/admin/registrar/DomainInvitation/add/")
        request.user = self.superuser

        # Patch the retrieve method to ensure it is not called
        with patch.object(DomainInvitation, "retrieve") as domain_invitation_mock_retrieve:
            with patch.object(PortfolioInvitation, "retrieve") as portfolio_invitation_mock_retrieve:
                admin_instance.save_model(request, invitation, form=None, change=False)

        # Assert sends appropriate emails - domain and portfolio invites
        mock_send_domain_email.assert_called_once_with(
            email="nonexistent@example.com",
            requestor=self.superuser,
            domains=self.domain,
            is_member_of_different_org=None,
            requested_user=None,
        )
        mock_send_portfolio_email.assert_called_once_with(
            email="nonexistent@example.com",
            requestor=self.superuser,
            portfolio=self.portfolio,
            is_admin_invitation=False,
        )

        # Assert retrieve on domain invite only was called
        domain_invitation_mock_retrieve.assert_not_called()
        portfolio_invitation_mock_retrieve.assert_not_called()

        # Assert success message
        mock_messages_success.assert_called_once_with(
            request, "nonexistent@example.com has been invited to become a member of new portfolio"
        )

        # Assert error message
        mock_messages_error.assert_called_once_with(
            request, "Can't send invitation email. No email is associated with your user account."
        )

        # Assert the invitations were saved
        self.assertEqual(DomainInvitation.objects.count(), 0)
        self.assertEqual(PortfolioInvitation.objects.count(), 1)

    @GenericTestHelper.switch_to_enterprise_mode_wrapper
    @less_console_noise_decorator
    @patch("registrar.admin.send_domain_invitation_email")
    @patch("registrar.admin.send_portfolio_invitation_email")
    @patch("django.contrib.messages.success")
    @patch("django.contrib.messages.error")
    def test_add_domain_invitation_when_user_existing_portfolio_email_raises_exception_sending_domain_email(
        self, mock_messages_error, mock_messages_success, mock_send_portfolio_email, mock_send_domain_email
    ):
        """Test saving a domain invitation when the user exists and is not a portfolio member
        raises sending domain email exception.

        Should send out the portfolio invitation and attempt to send the domain invitation.
        Should trigger portfolio invitation success message.
        Should trigger domain invitation error message.
        Should not attempt to retrieve the domain invitation.
        Should attempt to retrieve the portfolio invitation."""

        mock_send_domain_email.side_effect = MissingEmailError("craving a burger")

        PortfolioInvitation.objects.create(
            email="nonexistent@example.com",
            portfolio=self.portfolio,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER],
        )

        # Create a domain invitation instance
        invitation = DomainInvitation(email="nonexistent@example.com", domain=self.domain)

        admin_instance = DomainInvitationAdmin(DomainInvitation, admin_site=None)

        # Create a request object
        request = self.factory.post("/admin/registrar/DomainInvitation/add/")
        request.user = self.superuser

        # Patch the retrieve method to ensure it is not called
        with patch.object(DomainInvitation, "retrieve") as domain_invitation_mock_retrieve:
            with patch.object(PortfolioInvitation, "retrieve") as portfolio_invitation_mock_retrieve:
                admin_instance.save_model(request, invitation, form=None, change=False)

        # Assert sends appropriate emails - domain and portfolio invites
        mock_send_domain_email.assert_called_once_with(
            email="nonexistent@example.com",
            requestor=self.superuser,
            domains=self.domain,
            is_member_of_different_org=False,
            requested_user=None,
        )
        mock_send_portfolio_email.assert_not_called()

        # Assert retrieve on domain invite only was called
        domain_invitation_mock_retrieve.assert_not_called()
        portfolio_invitation_mock_retrieve.assert_not_called()

        # Assert success message
        mock_messages_success.assert_not_called()

        # Assert error message
        mock_messages_error.assert_called_once_with(
            request, "Can't send invitation email. No email is associated with your user account."
        )

        # Assert the invitations were saved
        self.assertEqual(DomainInvitation.objects.count(), 0)
        self.assertEqual(PortfolioInvitation.objects.count(), 1)

    @less_console_noise_decorator
    def test_custom_delete_confirmation_page(self):
        """Tests if custom alerts display on Domain Invitation delete page"""
        self.client.force_login(self.superuser)
        self.app.set_user(self.superuser.username)
        domain, _ = Domain.objects.get_or_create(name="domain-invitation-test.gov", state=Domain.State.READY)
        domain_invitation, _ = DomainInvitation.objects.get_or_create(domain=domain)

        domain_invitation_change_page = self.app.get(
            reverse("admin:registrar_domaininvitation_change", args=[domain_invitation.pk])
        )

        self.assertContains(domain_invitation_change_page, "domain-invitation-test.gov")
        # click the "Delete" link
        confirmation_page = domain_invitation_change_page.click("Delete", index=0)

        custom_alert_content = "If you cancel the domain invitation here"
        self.assertContains(confirmation_page, custom_alert_content)

    @less_console_noise_decorator
    def test_custom_selected_delete_confirmation_page(self):
        """Tests if custom alerts display on Domain Invitation selected delete page from Domain Invitation table"""
        domain, _ = Domain.objects.get_or_create(name="domain-invitation-test.gov", state=Domain.State.READY)
        domain_invitation, _ = DomainInvitation.objects.get_or_create(domain=domain)

        # Get the index. The post expects the index to be encoded as a string
        index = f"{domain_invitation.id}"

        test_helper = GenericTestHelper(
            factory=self.factory,
            user=self.superuser,
            admin=self.admin,
            url=reverse("admin:registrar_domaininvitation_changelist"),
            model=Domain,
            client=self.client,
        )

        # Simulate selecting a single record, then clicking "Delete selected domains"
        response = test_helper.get_table_delete_confirmation_page("0", index)

        # Check for custom alert message
        custom_alert_content = "If you cancel the domain invitation here"
        self.assertContains(response, custom_alert_content)


class TestUserPortfolioPermissionAdmin(TestCase):
    """Tests for the PortfolioInivtationAdmin class"""

    def setUp(self):
        """Create a client object"""
        self.client = Client(HTTP_HOST="localhost:8080")
        self.factory = RequestFactory()
        self.superuser = create_superuser()
        self.testuser = create_test_user()
        self.omb_analyst = create_omb_analyst_user()
        self.portfolio = Portfolio.objects.create(organization_name="Test Portfolio", requester=self.superuser)

    def tearDown(self):
        """Delete all DomainInvitation objects"""
        Portfolio.objects.all().delete()
        Contact.objects.all().delete()
        User.objects.all().delete()
        UserPortfolioPermission.objects.all().delete()

    @less_console_noise_decorator
    def test_omb_analyst_view(self):
        """Ensure OMB analysts cannot view user portfolio permissions list."""
        self.client.force_login(self.omb_analyst)
        response = self.client.get(reverse("admin:registrar_userportfoliopermission_changelist"))
        self.assertEqual(response.status_code, 403)

    @less_console_noise_decorator
    def test_omb_analyst_change(self):
        """Ensure OMB analysts cannot change user portfolio permission."""
        self.client.force_login(self.omb_analyst)
        user_portfolio_permission, _ = UserPortfolioPermission.objects.get_or_create(
            user=self.superuser, portfolio=self.portfolio, roles=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN]
        )
        response = self.client.get(
            "/admin/registrar/userportfoliopermission/{}/change/".format(user_portfolio_permission.pk),
            follow=True,
        )
        self.assertEqual(response.status_code, 403)

    @less_console_noise_decorator
    def test_delete_confirmation_page_contains_static_message(self):
        """Ensure the custom message appears in the delete confirmation page."""
        self.client.force_login(self.superuser)
        # Create a test portfolio permission
        self.permission = UserPortfolioPermission.objects.create(
            user=self.testuser, portfolio=self.portfolio, roles=["organization_member"]
        )
        delete_url = reverse("admin:registrar_userportfoliopermission_delete", args=[self.permission.pk])
        response = self.client.get(delete_url)

        # Check if the response contains the expected static message
        expected_message = "If you remove someone from a portfolio here, it won't trigger any email notifications."
        self.assertIn(expected_message, response.content.decode("utf-8"))

    @less_console_noise_decorator
    @override_flag("user_portfolio_permission_invitations", active=True)
    def test_add_form_includes_invitation_and_permission_controls(self):
        """User, portfolio, invitation, and permission controls are shown when adding."""
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin:registrar_userportfoliopermission_add"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="id_user"')
        self.assertContains(response, 'data-tags="true"')
        self.assertContains(response, 'data-user-or-email-autocomplete="true"')
        self.assertContains(response, 'data-placeholder="Search by email address"')
        self.assertContains(response, "or enter a new email address to send an invitation")
        self.assertContains(response, 'id="id_portfolio"')
        self.assertContains(response, "Invitation status")
        self.assertContains(response, 'id="id_send_email"')
        self.assertContains(response, 'id="id_role"')
        self.assertContains(response, 'id="id_domain_permissions"')
        self.assertContains(response, 'id="id_request_permissions"')
        self.assertContains(response, 'id="id_member_permissions"')

    @less_console_noise_decorator
    @override_flag("user_portfolio_permission_invitations", active=False)
    def test_add_form_uses_direct_permission_fields_when_invitation_flag_off(self):
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin:registrar_userportfoliopermission_add"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="id_user"')
        self.assertContains(response, 'id="id_portfolio"')
        self.assertContains(response, 'id="id_role"')
        self.assertNotContains(response, 'data-tags="true"')
        self.assertNotContains(response, 'id="id_send_email"')
        self.assertNotContains(response, "Invitation status")

    def test_form_accepts_email_and_auto_populates_existing_user(self):
        form = UserPortfolioPermissionsForm(
            data={
                "user": self.testuser.email.upper(),
                "portfolio": self.portfolio.id,
                "role": UserPortfolioRoleChoices.ORGANIZATION_ADMIN,
                "send_email": "",
            }
        )

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["user"], self.testuser)
        self.assertEqual(form.cleaned_data["email"], self.testuser.email.lower())

    def test_form_accepts_new_email_with_plus_addressing(self):
        email = "test+1234@example.gov"
        models.AllowedEmail.objects.create(email=email)
        form = UserPortfolioPermissionsForm(
            data={
                "user": email,
                "portfolio": self.portfolio.id,
                "role": UserPortfolioRoleChoices.ORGANIZATION_ADMIN,
                "send_email": "on",
            }
        )

        self.assertTrue(form.is_valid(), form.errors)
        self.assertIsNone(form.cleaned_data["user"])
        self.assertEqual(form.cleaned_data["email"], email)

    def test_form_rejects_email_with_multiple_users(self):
        User.objects.create(username="duplicate", email=self.testuser.email.upper())
        form = UserPortfolioPermissionsForm(
            data={
                "user": self.testuser.email,
                "portfolio": self.portfolio.id,
                "role": UserPortfolioRoleChoices.ORGANIZATION_MEMBER,
                "send_email": "",
            }
        )

        self.assertFalse(form.is_valid())
        self.assertIn("More than one user account exists", form.errors["user"][0])

    def test_form_rerenders_unknown_email_tag_without_user_id_error(self):
        form = UserPortfolioPermissionsForm(
            data={
                "user": "new.person@example.gov",
                "portfolio": self.portfolio.id,
                "role": "",
                "send_email": "on",
            }
        )

        self.assertFalse(form.is_valid())
        self.assertIn("new.person@example.gov", str(form["user"]))

    def test_form_does_not_add_status_error_for_invalid_email(self):
        form = UserPortfolioPermissionsForm(
            data={
                "user": "not-an-email",
                "portfolio": self.portfolio.id,
                "role": UserPortfolioRoleChoices.ORGANIZATION_MEMBER,
                "send_email": "on",
            }
        )

        self.assertFalse(form.is_valid())
        self.assertEqual(
            form.errors["user"],
            ["Enter an email address in the required format, like name@example.gov."],
        )

    @override_flag("user_portfolio_permission_invitations", active=True)
    @override_settings(IS_PRODUCTION=False)
    def test_add_view_does_not_show_success_when_invitation_email_is_not_allowed(self):
        self.client.force_login(self.superuser)
        blocked_email = "blocked.person@example.gov"

        response = self.client.post(
            reverse("admin:registrar_userportfoliopermission_add"),
            data={
                "user": blocked_email,
                "portfolio": self.portfolio.id,
                "role": UserPortfolioRoleChoices.ORGANIZATION_MEMBER,
                "send_email": "",
            },
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, blocked_email)
        self.assertContains(response, "allowed emails list.")
        self.assertNotContains(response, "was added successfully")
        self.assertFalse(UserPortfolioPermission.objects.filter(email=blocked_email).exists())

    @less_console_noise_decorator
    @override_flag("user_portfolio_permission_invitations", active=True)
    @patch("registrar.services.invitation_service.send_portfolio_invitation_email")
    @patch("django.contrib.messages.success")
    def test_save_unknown_email_forces_invitation_email(self, mock_messages_success, mock_send_email):
        admin_instance = UserPortfolioPermissionAdmin(UserPortfolioPermission, admin_site=AdminSite())
        models.AllowedEmail.objects.create(email="new.person@example.gov")
        form = UserPortfolioPermissionsForm(
            data={
                "user": "new.person@example.gov",
                "portfolio": self.portfolio.id,
                "role": UserPortfolioRoleChoices.ORGANIZATION_ADMIN,
                "send_email": "",
            }
        )
        self.assertTrue(form.is_valid(), form.errors)
        permission = form.save(commit=False)
        request = self.factory.post("/admin/registrar/userportfoliopermission/add/")
        request.user = self.superuser

        admin_instance.save_model(request, permission, form, False)

        permission.refresh_from_db()
        self.assertIsNone(permission.user)
        self.assertEqual(permission.email, "new.person@example.gov")
        self.assertEqual(permission.status, UserPortfolioPermission.Status.INVITED)
        self.assertEqual(permission.invited_by, self.superuser)
        mock_send_email.assert_called_once()
        mock_messages_success.assert_called_once_with(
            request,
            f"new.person@example.gov has been invited to {self.portfolio}. Member role: Admin.",
        )

    @less_console_noise_decorator
    @override_flag("user_portfolio_permission_invitations", active=True)
    @patch("registrar.services.invitation_service.send_portfolio_invitation_email")
    @patch("django.contrib.messages.success")
    def test_save_existing_user_without_email_adds_permission(self, mock_messages_success, mock_send_email):
        admin_instance = UserPortfolioPermissionAdmin(UserPortfolioPermission, admin_site=AdminSite())
        form = UserPortfolioPermissionsForm(
            data={
                "user": self.testuser.id,
                "portfolio": self.portfolio.id,
                "role": UserPortfolioRoleChoices.ORGANIZATION_ADMIN,
                "send_email": "",
            }
        )
        self.assertTrue(form.is_valid(), form.errors)
        permission = form.save(commit=False)
        request = self.factory.post("/admin/registrar/userportfoliopermission/add/")
        request.user = self.superuser

        admin_instance.save_model(request, permission, form, False)

        permission.refresh_from_db()
        self.assertEqual(permission.user, self.testuser)
        self.assertEqual(permission.email, self.testuser.email.lower())
        self.assertEqual(permission.status, UserPortfolioPermission.Status.ACCEPTED)
        self.assertIsNone(permission.invited_by)
        mock_send_email.assert_not_called()
        mock_messages_success.assert_called_once_with(
            request,
            f"{self.testuser.email.lower()} has been added to {self.portfolio}. Member role: Admin.",
        )

    @less_console_noise_decorator
    @override_flag("user_portfolio_permission_invitations", active=True)
    @patch("registrar.services.invitation_service.send_portfolio_invitation_email")
    @patch("django.contrib.messages.success")
    def test_save_existing_user_with_email_sends_invitation_email(self, mock_messages_success, mock_send_email):
        admin_instance = UserPortfolioPermissionAdmin(UserPortfolioPermission, admin_site=AdminSite())
        models.AllowedEmail.objects.create(email=self.testuser.email)
        form = UserPortfolioPermissionsForm(
            data={
                "user": self.testuser.id,
                "portfolio": self.portfolio.id,
                "role": UserPortfolioRoleChoices.ORGANIZATION_ADMIN,
                "send_email": "on",
            }
        )
        self.assertTrue(form.is_valid(), form.errors)
        permission = form.save(commit=False)
        request = self.factory.post("/admin/registrar/userportfoliopermission/add/")
        request.user = self.superuser

        admin_instance.save_model(request, permission, form, False)

        permission.refresh_from_db()
        self.assertEqual(permission.user, self.testuser)
        self.assertEqual(permission.status, UserPortfolioPermission.Status.ACCEPTED)
        self.assertEqual(permission.invited_by, self.superuser)
        mock_send_email.assert_called_once()
        mock_messages_success.assert_called_once_with(
            request,
            f"{self.testuser.email.lower()} has been added to {self.portfolio}. Member role: Admin.",
        )

    @override_flag("user_portfolio_permission_invitations", active=False)
    @patch("registrar.admin.create_portfolio_permission_or_invitation")
    def test_save_with_invitation_flag_off_uses_direct_model_save(self, mock_create_permission):
        admin_instance = UserPortfolioPermissionAdmin(UserPortfolioPermission, admin_site=AdminSite())
        permission = UserPortfolioPermission(
            user=self.testuser,
            portfolio=self.portfolio,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN],
        )
        request = self.factory.post("/admin/registrar/userportfoliopermission/add/")
        request.user = self.superuser

        admin_instance.save_model(request, permission, None, False)

        self.assertTrue(UserPortfolioPermission.objects.filter(user=self.testuser, portfolio=self.portfolio).exists())
        mock_create_permission.assert_not_called()

    def test_delete_invitation_without_user(self):
        permission = UserPortfolioPermission.objects.create(
            email="new.person@example.gov",
            user=None,
            portfolio=self.portfolio,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN],
            status=UserPortfolioPermission.Status.INVITED,
        )

        permission.delete()

        self.assertFalse(UserPortfolioPermission.objects.filter(email="new.person@example.gov").exists())

    @patch("registrar.models.user_portfolio_permission.cleanup_after_portfolio_member_deletion")
    def test_delete_permission_with_user_and_no_email_still_runs_cleanup(self, mock_cleanup):
        self.testuser.email = ""
        self.testuser.save()
        permission = UserPortfolioPermission.objects.create(
            email="",
            user=self.testuser,
            portfolio=self.portfolio,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN],
            status=UserPortfolioPermission.Status.ACCEPTED,
        )

        permission.delete()

        mock_cleanup.assert_called_once_with(portfolio=self.portfolio, email="", user=self.testuser)


class TestUserDomainRoleInvitationAdmin(TestCase):
    def setUp(self):
        self.client = Client(HTTP_HOST="localhost:8080")
        self.factory = RequestFactory()
        self.superuser = create_superuser()
        self.testuser = create_test_user()
        self.portfolio = Portfolio.objects.create(organization_name="Test Portfolio", requester=self.superuser)
        self.domain = Domain.objects.create(name="test.gov")
        self.domain_info = DomainInformation.objects.create(
            domain=self.domain,
            portfolio=self.portfolio,
            requester=self.superuser,
        )

    def tearDown(self):
        UserDomainRole.objects.all().delete()
        DomainInvitation.objects.all().delete()
        PortfolioInvitation.objects.all().delete()
        UserPortfolioPermission.objects.all().delete()
        DomainInformation.objects.all().delete()
        Domain.objects.all().delete()
        Portfolio.objects.all().delete()
        Contact.objects.all().delete()
        User.objects.all().delete()

    @less_console_noise_decorator
    @override_flag("user_domain_role_invitations", active=True)
    def test_add_form_includes_invitation_controls(self):
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin:registrar_userdomainrole_add"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="id_user"')
        self.assertContains(response, 'data-tags="true"')
        self.assertContains(response, 'data-user-or-email-autocomplete="true"')
        self.assertContains(response, 'data-placeholder="Search by email address"')
        self.assertContains(response, "or enter a new email address to send an invitation")
        self.assertContains(response, 'id="id_domain"')
        self.assertContains(response, "Invitation status")
        self.assertContains(response, 'id="id_send_email"')
        self.assertNotContains(response, 'id="id_role"')

    def test_form_does_not_add_status_error_for_invalid_email(self):
        form = UserDomainRoleForm(
            data={
                "user": "not-an-email",
                "domain": self.domain.id,
                "send_email": "on",
            }
        )

        self.assertFalse(form.is_valid())
        self.assertEqual(
            form.errors["user"],
            ["Enter an email address in the required format, like name@example.gov."],
        )

    def test_form_accepts_new_email_with_plus_addressing(self):
        email = "test+1234@example.gov"
        models.AllowedEmail.objects.create(email=email)
        form = UserDomainRoleForm(
            data={
                "user": email,
                "domain": self.domain.id,
                "send_email": "on",
            }
        )

        self.assertTrue(form.is_valid(), form.errors)
        self.assertIsNone(form.cleaned_data["user"])
        self.assertEqual(form.cleaned_data["email"], email)

    @less_console_noise_decorator
    @override_flag("user_domain_role_invitations", active=True)
    @override_flag("user_portfolio_permission_invitations", active=True)
    @patch("registrar.services.invitation_service.send_domain_invitation_email")
    @patch("registrar.services.invitation_service.send_portfolio_invitation_email")
    @patch("django.contrib.messages.success")
    def test_save_unknown_email_forces_invitation_email(
        self,
        mock_messages_success,
        mock_send_portfolio_email,
        mock_send_domain_email,
    ):
        admin_instance = UserDomainRoleAdmin(UserDomainRole, admin_site=AdminSite())
        models.AllowedEmail.objects.create(email="new.person@example.gov")
        form = UserDomainRoleForm(
            data={
                "user": "new.person@example.gov",
                "domain": self.domain.id,
                "send_email": "",
            }
        )
        self.assertTrue(form.is_valid(), form.errors)
        role = form.save(commit=False)
        request = self.factory.post("/admin/registrar/userdomainrole/add/")
        request.user = self.superuser
        request.session = SessionStore()

        admin_instance.save_model(request, role, form, False)

        role.refresh_from_db()
        self.assertIsNone(role.user)
        self.assertEqual(role.email, "new.person@example.gov")
        self.assertEqual(role.role, UserDomainRole.Roles.MANAGER)
        self.assertEqual(role.status, UserDomainRole.Status.INVITED)
        self.assertEqual(role.invited_by, self.superuser)
        mock_send_domain_email.assert_called_once_with(
            email="new.person@example.gov",
            requestor=self.superuser,
            domains=self.domain,
            is_member_of_different_org=None,
            requested_user=None,
            skip_existing_invitation_check=True,
        )
        mock_send_portfolio_email.assert_called_once_with(
            email="new.person@example.gov",
            requestor=self.superuser,
            portfolio=self.portfolio,
            is_admin_invitation=False,
        )
        mock_messages_success.assert_has_calls(
            [
                call(
                    request,
                    f"new.person@example.gov has been invited to become a member of {self.portfolio}",
                ),
                call(request, "new.person@example.gov has been invited to the domain: test.gov"),
            ]
        )

    @less_console_noise_decorator
    @override_flag("multiple_portfolios", active=True)
    @override_flag("user_domain_role_invitations", active=True)
    @override_flag("user_portfolio_permission_invitations", active=True)
    @patch("registrar.services.invitation_service.send_domain_invitation_email")
    @patch("registrar.services.invitation_service.send_portfolio_invitation_email")
    @patch("django.contrib.messages.success")
    def test_analyst_save_existing_user_email_adds_user_to_domain_portfolio_without_email(
        self,
        mock_messages_success,
        mock_send_portfolio_email,
        mock_send_domain_email,
    ):
        admin_instance = UserDomainRoleAdmin(UserDomainRole, admin_site=AdminSite())
        analyst = create_omb_analyst_user()
        other_portfolio = Portfolio.objects.create(
            organization_name="Other Portfolio",
            requester=self.superuser,
        )
        UserPortfolioPermission.objects.create(
            user=self.testuser,
            portfolio=other_portfolio,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER],
            status=UserPortfolioPermission.Status.ACCEPTED,
        )
        form = UserDomainRoleForm(
            data={
                "user": self.testuser.email,
                "domain": self.domain.id,
                "send_email": "",
            }
        )
        self.assertTrue(form.is_valid(), form.errors)
        role = form.save(commit=False)
        request = self.factory.post("/admin/registrar/userdomainrole/add/")
        request.user = analyst
        request.session = SessionStore()

        admin_instance.save_model(request, role, form, False)

        role.refresh_from_db()
        portfolio_permission = UserPortfolioPermission.objects.get(
            user=self.testuser,
            portfolio=self.portfolio,
        )
        self.assertEqual(role.user, self.testuser)
        self.assertEqual(role.status, UserDomainRole.Status.ACCEPTED)
        self.assertEqual(portfolio_permission.roles, [UserPortfolioRoleChoices.ORGANIZATION_MEMBER])
        self.assertEqual(portfolio_permission.status, UserPortfolioPermission.Status.ACCEPTED)
        mock_send_domain_email.assert_not_called()
        mock_send_portfolio_email.assert_not_called()

    @less_console_noise_decorator
    @override_flag("multiple_portfolios", active=True)
    @override_flag("user_domain_role_invitations", active=True)
    @override_flag("user_portfolio_permission_invitations", active=True)
    @patch("registrar.services.invitation_service.send_domain_invitation_email")
    @patch("registrar.services.invitation_service.send_portfolio_invitation_email")
    @patch("django.contrib.messages.success")
    def test_analyst_save_existing_portfolio_member_with_email_sends_only_domain_email(
        self,
        mock_messages_success,
        mock_send_portfolio_email,
        mock_send_domain_email,
    ):
        admin_instance = UserDomainRoleAdmin(UserDomainRole, admin_site=AdminSite())
        analyst = create_omb_analyst_user()
        models.AllowedEmail.objects.create(email=self.testuser.email)
        UserPortfolioPermission.objects.create(
            user=self.testuser,
            portfolio=self.portfolio,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER],
            status=UserPortfolioPermission.Status.ACCEPTED,
        )
        form = UserDomainRoleForm(
            data={
                "user": self.testuser.email,
                "domain": self.domain.id,
                "send_email": "on",
            }
        )
        self.assertTrue(form.is_valid(), form.errors)
        role = form.save(commit=False)
        request = self.factory.post("/admin/registrar/userdomainrole/add/")
        request.user = analyst
        request.session = SessionStore()

        admin_instance.save_model(request, role, form, False)

        role.refresh_from_db()
        self.assertEqual(role.user, self.testuser)
        self.assertEqual(role.status, UserDomainRole.Status.ACCEPTED)
        self.assertEqual(role.invited_by, analyst)
        self.assertEqual(
            UserPortfolioPermission.objects.filter(user=self.testuser, portfolio=self.portfolio).count(),
            1,
        )
        mock_send_domain_email.assert_called_once_with(
            email=self.testuser.email,
            requestor=analyst,
            domains=self.domain,
            is_member_of_different_org=None,
            requested_user=self.testuser,
            skip_existing_invitation_check=True,
        )
        mock_send_portfolio_email.assert_not_called()
        mock_messages_success.assert_called_once_with(
            request,
            f"{self.testuser.email} has been added to the domain: {self.domain}",
        )

    @override_flag("user_domain_role_invitations", active=False)
    @patch("registrar.admin.create_domain_role_or_invitation")
    def test_save_with_invitation_flag_off_uses_direct_model_save(self, mock_create_role):
        admin_instance = UserDomainRoleAdmin(UserDomainRole, admin_site=AdminSite())
        role = UserDomainRole(
            user=self.testuser,
            domain=self.domain,
            role=UserDomainRole.Roles.MANAGER,
        )
        request = self.factory.post("/admin/registrar/userdomainrole/add/")
        request.user = self.superuser

        admin_instance.save_model(request, role, None, False)

        self.assertTrue(UserDomainRole.objects.filter(user=self.testuser, domain=self.domain).exists())
        mock_create_role.assert_not_called()


class TestPortfolioInvitationAdmin(TestCase):
    """Tests for the PortfolioInvitationAdmin class as super user

    Notes:
      all tests share superuser; do not change this model in tests
      tests have available superuser, client, and admin
    """

    @classmethod
    def setUpClass(cls):
        cls.factory = RequestFactory()
        cls.admin = ListHeaderAdmin(model=PortfolioInvitationAdmin, admin_site=AdminSite())
        cls.superuser = create_superuser()

    def setUp(self):
        """Create a client object"""
        self.client = Client(HTTP_HOST="localhost:8080")
        self.omb_analyst = create_omb_analyst_user()
        self.portfolio = Portfolio.objects.create(organization_name="Test Portfolio", requester=self.superuser)

    def tearDown(self):
        """Delete all DomainInvitation objects"""
        Portfolio.objects.all().delete()
        PortfolioInvitation.objects.all().delete()
        Contact.objects.all().delete()
        User.objects.all().delete()

    @classmethod
    def tearDownClass(self):
        User.objects.all().delete()

    @less_console_noise_decorator
    def test_omb_analyst_view(self):
        """Ensure OMB analysts cannot view portfolio invitations list."""
        self.client.force_login(self.omb_analyst)
        response = self.client.get(reverse("admin:registrar_portfolioinvitation_changelist"))
        self.assertEqual(response.status_code, 403)

    @less_console_noise_decorator
    def test_omb_analyst_change(self):
        """Ensure OMB analysts cannot change portfolio invitation."""
        self.client.force_login(self.omb_analyst)
        invitation, _ = PortfolioInvitation.objects.get_or_create(
            email=self.superuser.email, portfolio=self.portfolio, roles=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN]
        )
        response = self.client.get(
            "/admin/registrar/portfolioinvitation/{}/change/".format(invitation.pk),
            follow=True,
        )
        self.assertEqual(response.status_code, 403)

    @less_console_noise_decorator
    def test_has_model_description(self):
        """Tests if this model has a model description on the table view"""
        self.client.force_login(self.superuser)
        response = self.client.get(
            "/admin/registrar/portfolioinvitation/",
            follow=True,
        )

        # Make sure that the page is loaded correctly
        self.assertEqual(response.status_code, 200)

        # Test for a description snippet
        self.assertContains(
            response,
            "This table contains all individuals who have been invited to become members of a portfolio.",
        )
        self.assertContains(response, "Show more")

    @less_console_noise_decorator
    def test_has_change_form_description(self):
        """Tests if this model has a model description on the change form view"""
        self.client.force_login(self.superuser)

        invitation, _ = PortfolioInvitation.objects.get_or_create(
            email=self.superuser.email, portfolio=self.portfolio, roles=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN]
        )

        response = self.client.get(
            "/admin/registrar/portfolioinvitation/{}/change/".format(invitation.pk),
            follow=True,
        )

        # Make sure that the page is loaded correctly
        self.assertEqual(response.status_code, 200)

        # Test for a description snippet
        self.assertContains(
            response,
            "If you invite someone to a portfolio here, it will trigger email notifications.",
        )

    @less_console_noise_decorator
    def test_get_filters(self):
        """Ensures that our filters are displaying correctly"""
        self.client.force_login(self.superuser)

        response = self.client.get(
            "/admin/registrar/portfolioinvitation/",
            {},
            follow=True,
        )

        # Assert that the filters are added
        self.assertContains(response, "invited", count=4)
        self.assertContains(response, "Invited", count=1)
        self.assertContains(response, "retrieved", count=2)
        self.assertContains(response, "Retrieved", count=1)

        # Check for the HTML context specificially
        invited_html = '<a id="status-filter-invited" href="?status__exact=invited">Invited</a>'
        retrieved_html = '<a id="status-filter-retrieved" href="?status__exact=retrieved">Retrieved</a>'

        self.assertContains(response, invited_html, count=1)
        self.assertContains(response, retrieved_html, count=1)

    @less_console_noise_decorator
    @patch("registrar.admin.send_portfolio_invitation_email")
    @patch("django.contrib.messages.success")  # Mock the `messages.success` call
    def test_save_sends_email(self, mock_messages_success, mock_send_email):
        """On save_model, an email is sent if an invitation already exists."""

        # Create an instance of the admin class
        admin_instance = PortfolioInvitationAdmin(PortfolioInvitation, admin_site=None)

        # Create a PortfolioInvitation instance
        portfolio_invitation = PortfolioInvitation(
            email="james.gordon@gotham.gov",
            portfolio=self.portfolio,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN],
        )

        # Create a request object
        request = self.factory.post("/admin/registrar/PortfolioInvitation/add/")
        request.user = self.superuser

        # Call the save_model method
        admin_instance.save_model(request, portfolio_invitation, None, None)

        # Assert that send_portfolio_invitation_email is called
        mock_send_email.assert_called()

        # Get the arguments passed to send_portfolio_invitation_email
        _, called_kwargs = mock_send_email.call_args

        # Assert the email content
        self.assertEqual(called_kwargs["email"], "james.gordon@gotham.gov")
        self.assertEqual(called_kwargs["requestor"], self.superuser)
        self.assertEqual(called_kwargs["portfolio"], self.portfolio)

        # Assert that a warning message was triggered
        mock_messages_success.assert_called_once_with(
            request, "james.gordon@gotham.gov has been invited to this organization."
        )

    @less_console_noise_decorator
    @patch("registrar.admin.send_portfolio_invitation_email")
    @patch("django.contrib.messages.error")  # Mock the `messages.warning` call
    def test_save_does_not_send_email_if_requested_user_exists(self, mock_messages_error, mock_send_email):
        """On save_model, an email is NOT sent if an the requested email belongs to an existing user.
        It also throws a warning.
        Integrated testing for casing normalization to lowercase for email Portfolio Invitation
        """
        self.client.force_login(self.superuser)

        # Create an instance of the admin class
        admin_instance = PortfolioInvitationAdmin(PortfolioInvitation, admin_site=None)

        # Mock the UserPortfolioPermission query to simulate the invitation already existing
        existing_user = create_user()
        UserPortfolioPermission.objects.create(user=existing_user, portfolio=self.portfolio)

        # An email with different capitalization that the existing user
        existing_user_email_with_capitalization = "STaff@example.com"

        # Create a PortfolioInvitation instance
        portfolio_invitation = PortfolioInvitation(
            email=existing_user_email_with_capitalization,
            portfolio=self.portfolio,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN],
        )

        # Create a request object
        request = self.factory.post("/admin/registrar/PortfolioInvitation/add/")
        request.user = self.superuser

        # Call the save_model method
        admin_instance.save_model(request, portfolio_invitation, None, None)

        # Assert that send_portfolio_invitation_email is not called
        mock_send_email.assert_not_called()

        # Assert that a warning message was triggered
        mock_messages_error.assert_called_once_with(
            request, "staff@example.com is already a member of this organization."
        )

    @less_console_noise_decorator
    @patch("registrar.admin.send_portfolio_invitation_email")
    @patch("django.contrib.messages.success")  # Mock the `messages.warning` call
    def test_add_portfolio_invitation_auto_retrieves_invitation_when_user_exists(
        self, mock_messages_success, mock_send_email
    ):
        """On save_model, we create and retrieve a portfolio invitation if the user exists."""

        # Create an instance of the admin class
        admin_instance = PortfolioInvitationAdmin(PortfolioInvitation, admin_site=None)

        User.objects.create_user(email="james.gordon@gotham.gov", username="username")

        # Create a PortfolioInvitation instance
        portfolio_invitation = PortfolioInvitation(
            email="james.gordon@gotham.gov",
            portfolio=self.portfolio,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN],
        )

        # Create a request object
        request = self.factory.post("/admin/registrar/PortfolioInvitation/add/")
        request.user = self.superuser

        # Call the save_model method
        with patch.object(PortfolioInvitation, "retrieve") as portfolio_invitation_mock_retrieve:
            admin_instance.save_model(request, portfolio_invitation, None, None)

        # Assert that send_portfolio_invitation_email is called
        mock_send_email.assert_called()

        # Get the arguments passed to send_portfolio_invitation_email
        _, called_kwargs = mock_send_email.call_args

        # Assert the email content
        self.assertEqual(called_kwargs["email"], "james.gordon@gotham.gov")
        self.assertEqual(called_kwargs["requestor"], self.superuser)
        self.assertEqual(called_kwargs["portfolio"], self.portfolio)

        # Assert that a warning message was triggered
        mock_messages_success.assert_called_once_with(
            request, "james.gordon@gotham.gov has been invited to this organization."
        )

        # The invitation is not retrieved
        portfolio_invitation_mock_retrieve.assert_called_once()

    @less_console_noise_decorator
    @patch("registrar.admin.send_portfolio_invitation_email")
    @patch("django.contrib.messages.success")  # Mock the `messages.warning` call
    def test_add_portfolio_invitation_does_not_retrieve_invitation_when_no_user(
        self, mock_messages_success, mock_send_email
    ):
        """On save_model, we create but do not retrieve a portfolio invitation if the user does not exist."""

        # Create an instance of the admin class
        admin_instance = PortfolioInvitationAdmin(PortfolioInvitation, admin_site=None)

        # Create a PortfolioInvitation instance
        portfolio_invitation = PortfolioInvitation(
            email="james.gordon@gotham.gov",
            portfolio=self.portfolio,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN],
        )

        # Create a request object
        request = self.factory.post("/admin/registrar/PortfolioInvitation/add/")
        request.user = self.superuser

        # Call the save_model method
        with patch.object(PortfolioInvitation, "retrieve") as portfolio_invitation_mock_retrieve:
            admin_instance.save_model(request, portfolio_invitation, None, None)

        # Assert that send_portfolio_invitation_email is called
        mock_send_email.assert_called()

        # Get the arguments passed to send_portfolio_invitation_email
        _, called_kwargs = mock_send_email.call_args

        # Assert the email content
        self.assertEqual(called_kwargs["email"], "james.gordon@gotham.gov")
        self.assertEqual(called_kwargs["requestor"], self.superuser)
        self.assertEqual(called_kwargs["portfolio"], self.portfolio)

        # Assert that a warning message was triggered
        mock_messages_success.assert_called_once_with(
            request, "james.gordon@gotham.gov has been invited to this organization."
        )

        # The invitation is not retrieved
        portfolio_invitation_mock_retrieve.assert_not_called()

    @less_console_noise_decorator
    @patch("registrar.admin.send_portfolio_invitation_email")
    @patch("django.contrib.messages.error")  # Mock the `messages.error` call
    def test_save_exception_email_sending_error(self, mock_messages_error, mock_send_email):
        """Handle EmailSendingError correctly when sending the portfolio invitation fails."""
        self.client.force_login(self.superuser)

        # Mock the email sending function to raise EmailSendingError
        mock_send_email.side_effect = EmailSendingError("Email service unavailable.")

        # Create an instance of the admin class
        admin_instance = PortfolioInvitationAdmin(PortfolioInvitation, admin_site=None)

        # Create a PortfolioInvitation instance
        portfolio_invitation = PortfolioInvitation(
            email="james.gordon@gotham.gov",
            portfolio=self.portfolio,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN],
        )

        # Create a request object
        request = self.factory.post("/admin/registrar/PortfolioInvitation/add/")
        request.user = self.superuser

        # Call the save_model method
        admin_instance.save_model(request, portfolio_invitation, None, None)
        msg = (
            "Email service unavailable. Please try again. If the problem persists, "
            '<a href="https://get.gov/contact" class="usa-link" target="_blank">contact us</a> for assistance.'
        )

        # Assert that messages.error was called with the correct message
        mock_messages_error.assert_called_once_with(
            request,
            msg,
        )

    @less_console_noise_decorator
    @patch("registrar.admin.send_portfolio_invitation_email")
    @patch("django.contrib.messages.error")  # Mock the `messages.error` call
    def test_save_exception_missing_email_error(self, mock_messages_error, mock_send_email):
        """Handle MissingEmailError correctly when no email exists for the requestor."""
        self.client.force_login(self.superuser)

        # Mock the email sending function to raise MissingEmailError
        mock_send_email.side_effect = MissingEmailError()

        # Create an instance of the admin class
        admin_instance = PortfolioInvitationAdmin(PortfolioInvitation, admin_site=None)

        # Create a PortfolioInvitation instance
        portfolio_invitation = PortfolioInvitation(
            email="james.gordon@gotham.gov",
            portfolio=self.portfolio,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN],
        )

        # Create a request object
        request = self.factory.post("/admin/registrar/PortfolioInvitation/add/")
        request.user = self.superuser

        # Call the save_model method
        admin_instance.save_model(request, portfolio_invitation, None, None)

        # Assert that messages.error was called with the correct message
        mock_messages_error.assert_called_once_with(
            request,
            "Can't send invitation email. No email is associated with your user account.",
        )

    @less_console_noise_decorator
    @patch("registrar.admin.send_portfolio_invitation_email")
    @patch("django.contrib.messages.error")  # Mock the `messages.error` call
    def test_save_exception_generic_error(self, mock_messages_error, mock_send_email):
        """Handle generic exceptions correctly during portfolio invitation."""
        self.client.force_login(self.superuser)

        # Mock the email sending function to raise a generic exception
        mock_send_email.side_effect = Exception("Unexpected error")

        # Create an instance of the admin class
        admin_instance = PortfolioInvitationAdmin(PortfolioInvitation, admin_site=None)

        # Create a PortfolioInvitation instance
        portfolio_invitation = PortfolioInvitation(
            email="james.gordon@gotham.gov",
            portfolio=self.portfolio,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN],
        )

        # Create a request object
        request = self.factory.post("/admin/registrar/PortfolioInvitation/add/")
        request.user = self.superuser

        # Call the save_model method
        admin_instance.save_model(request, portfolio_invitation, None, None)

        msg = (
            "An unexpected error occurred: james.gordon@gotham.gov could not be added to this domain. "
            "Please try again. If the problem persists, "
            '<a href="https://get.gov/contact" class="usa-link" target="_blank">contact us</a> for assistance.'
        )

        # Assert that messages.error was called with the correct message
        mock_messages_error.assert_called_once_with(
            request,
            msg,
        )

    @less_console_noise_decorator
    @patch("registrar.admin.send_portfolio_admin_addition_emails")
    def test_save_existing_sends_email_notification(self, mock_send_email):
        """On save_model to an existing invitation, an email is set to notify existing
        admins, if the invitation changes from member to admin."""

        # Create an instance of the admin class
        admin_instance = PortfolioInvitationAdmin(PortfolioInvitation, admin_site=None)

        # Mock the response value of the email send
        mock_send_email.return_value = True

        # Create and save a PortfolioInvitation instance
        portfolio_invitation = PortfolioInvitation.objects.create(
            email="james.gordon@gotham.gov",
            portfolio=self.portfolio,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER],  # Initially NOT an admin
            status=PortfolioInvitation.PortfolioInvitationStatus.INVITED,  # Must be "INVITED"
        )

        # Create a request object
        request = self.factory.post(f"/admin/registrar/PortfolioInvitation/{portfolio_invitation.pk}/change/")
        request.user = self.superuser

        # Change roles from MEMBER to ADMIN
        portfolio_invitation.roles = [UserPortfolioRoleChoices.ORGANIZATION_ADMIN]

        # Call the save_model method
        admin_instance.save_model(request, portfolio_invitation, None, True)

        # Assert that send_portfolio_admin_addition_emails is called
        mock_send_email.assert_called_once()

        # Get the arguments passed to send_portfolio_admin_addition_emails
        _, called_kwargs = mock_send_email.call_args

        # Assert the email content
        self.assertEqual(called_kwargs["email"], "james.gordon@gotham.gov")
        self.assertEqual(called_kwargs["requestor"], self.superuser)
        self.assertEqual(called_kwargs["portfolio"], self.portfolio)

    @less_console_noise_decorator
    @patch("registrar.admin.send_portfolio_admin_addition_emails")
    @patch("django.contrib.messages.warning")  # Mock the `messages.warning` call
    def test_save_existing_email_notification_warning(self, mock_messages_warning, mock_send_email):
        """On save_model for an existing invitation, a warning is displayed if method to
        send email to notify admins returns False."""

        # Create an instance of the admin class
        admin_instance = PortfolioInvitationAdmin(PortfolioInvitation, admin_site=None)

        # Mock the response value of the email send
        mock_send_email.return_value = False

        # Create and save a PortfolioInvitation instance
        portfolio_invitation = PortfolioInvitation.objects.create(
            email="james.gordon@gotham.gov",
            portfolio=self.portfolio,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER],  # Initially NOT an admin
            status=PortfolioInvitation.PortfolioInvitationStatus.INVITED,  # Must be "INVITED"
        )

        # Create a request object
        request = self.factory.post(f"/admin/registrar/PortfolioInvitation/{portfolio_invitation.pk}/change/")
        request.user = self.superuser

        # Change roles from MEMBER to ADMIN
        portfolio_invitation.roles = [UserPortfolioRoleChoices.ORGANIZATION_ADMIN]

        # Call the save_model method
        admin_instance.save_model(request, portfolio_invitation, None, True)

        # Assert that send_portfolio_admin_addition_emails is called
        mock_send_email.assert_called_once()

        # Get the arguments passed to send_portfolio_admin_addition_emails
        _, called_kwargs = mock_send_email.call_args

        # Assert the email content
        self.assertEqual(called_kwargs["email"], "james.gordon@gotham.gov")
        self.assertEqual(called_kwargs["requestor"], self.superuser)
        self.assertEqual(called_kwargs["portfolio"], self.portfolio)

        # Assert that messages.error was called with the correct message
        mock_messages_warning.assert_called_once_with(
            request, "Could not send email notification to existing organization admins."
        )

    @less_console_noise_decorator
    def test_delete_confirmation_page_contains_static_message(self):
        """Ensure the custom message appears in the delete confirmation page."""
        self.client.force_login(self.superuser)
        # Create a test portfolio invitation
        self.invitation = PortfolioInvitation.objects.create(
            email="testuser@example.com", portfolio=self.portfolio, roles=["organization_member"]
        )
        delete_url = reverse("admin:registrar_portfolioinvitation_delete", args=[self.invitation.pk])
        response = self.client.get(delete_url)

        # Check if the response contains the expected static message
        expected_message = "If you cancel the portfolio invitation here"
        self.assertIn(expected_message, response.content.decode("utf-8"))


class PortfolioPermissionsFormTest(TestCase):

    def setUp(self):
        # Create a mock portfolio for testing
        self.user = create_test_user()
        self.portfolio, _ = Portfolio.objects.get_or_create(organization_name="Test Portfolio", requester=self.user)

    def tearDown(self):
        UserPortfolioPermission.objects.all().delete()
        Portfolio.objects.all().delete()
        User.objects.all().delete()

    def test_form_valid_with_required_fields(self):
        """Test that the form is valid when required fields are filled correctly."""
        # Mock the instance or use a test instance
        test_instance = models.UserPortfolioPermission.objects.create(
            user=self.user,
            portfolio=self.portfolio,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER],
            additional_permissions=[
                UserPortfolioPermissionChoices.VIEW_ALL_REQUESTS,
                UserPortfolioPermissionChoices.VIEW_MANAGED_DOMAINS,
            ],
        )
        form_data = {
            "portfolio": self.portfolio.id,
            "role": UserPortfolioRoleChoices.ORGANIZATION_MEMBER,
            "request_permissions": "view_all_requests",
            "domain_permissions": "view_all_domains",
            "member_permissions": "view_members",
            "user": self.user.id,
        }
        form = UserPortfolioPermissionsForm(data=form_data, instance=test_instance)
        self.assertTrue(form.is_valid())

    def test_form_invalid_without_role(self):
        """Test that the form is invalid if role is missing."""
        # Mock the instance or use a test instance
        test_instance = models.UserPortfolioPermission.objects.create(
            user=self.user,
            portfolio=self.portfolio,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER],
            additional_permissions=[
                UserPortfolioPermissionChoices.VIEW_ALL_REQUESTS,
                UserPortfolioPermissionChoices.VIEW_MANAGED_DOMAINS,
            ],
        )
        form_data = {
            "portfolio": self.portfolio.id,
            "role": "",  # Missing role
        }
        form = UserPortfolioPermissionsForm(data=form_data, instance=test_instance)
        self.assertFalse(form.is_valid())
        self.assertIn("role", form.errors)

    def test_member_role_preserves_permissions(self):
        """Ensure that selecting 'organization_member' keeps the additional permissions."""
        # Mock the instance or use a test instance
        test_instance = models.UserPortfolioPermission.objects.create(
            user=self.user,
            portfolio=self.portfolio,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER],
            additional_permissions=[
                UserPortfolioPermissionChoices.VIEW_ALL_REQUESTS,
                UserPortfolioPermissionChoices.VIEW_MANAGED_DOMAINS,
            ],
        )
        form_data = {
            "role": UserPortfolioRoleChoices.ORGANIZATION_MEMBER,
            "request_permissions": UserPortfolioPermissionChoices.VIEW_ALL_REQUESTS,
            "domain_permissions": UserPortfolioPermissionChoices.VIEW_MANAGED_DOMAINS,
            "member_permissions": UserPortfolioPermissionChoices.VIEW_MEMBERS,
            "portfolio": self.portfolio.id,
            "user": self.user.id,
        }
        form = UserPortfolioPermissionsForm(data=form_data, instance=test_instance)

        # Check if form is valid
        self.assertTrue(form.is_valid())

        # Test if permissions are correctly preserved
        cleaned_data = form.cleaned_data
        self.assertIn(UserPortfolioPermissionChoices.VIEW_ALL_REQUESTS, cleaned_data["request_permissions"])
        self.assertIn(UserPortfolioPermissionChoices.VIEW_MANAGED_DOMAINS, cleaned_data["domain_permissions"])

    def test_admin_role_clears_permissions(self):
        """Ensure that selecting 'organization_admin' clears additional permissions."""
        # Mock the instance or use a test instance
        test_instance = models.UserPortfolioPermission.objects.create(
            user=self.user,
            portfolio=self.portfolio,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER],
            additional_permissions=[
                UserPortfolioPermissionChoices.VIEW_ALL_REQUESTS,
                UserPortfolioPermissionChoices.VIEW_MANAGED_DOMAINS,
            ],
        )
        form_data = {
            "portfolio": self.portfolio.id,
            "role": UserPortfolioRoleChoices.ORGANIZATION_ADMIN,
            "request_permissions": "view_all_requests",
            "domain_permissions": "view_all_domains",
            "member_permissions": "view_members",
            "user": self.user.id,
        }
        form = UserPortfolioPermissionsForm(data=form_data, instance=test_instance)
        self.assertTrue(form.is_valid())

        # Simulate form save to check cleaned data behavior
        cleaned_data = form.clean()
        self.assertEqual(cleaned_data["role"], UserPortfolioRoleChoices.ORGANIZATION_ADMIN)
        self.assertNotIn("request_permissions", cleaned_data["additional_permissions"])  # Permissions should be removed
        self.assertNotIn("domain_permissions", cleaned_data["additional_permissions"])
        self.assertNotIn("member_permissions", cleaned_data["additional_permissions"])

    def test_invalid_permission_choice(self):
        """Ensure invalid permissions are not accepted."""
        # Mock the instance or use a test instance
        test_instance = models.UserPortfolioPermission.objects.create(
            user=self.user,
            portfolio=self.portfolio,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER],
            additional_permissions=[
                UserPortfolioPermissionChoices.VIEW_ALL_REQUESTS,
                UserPortfolioPermissionChoices.VIEW_MANAGED_DOMAINS,
            ],
        )
        form_data = {
            "portfolio": self.portfolio.id,
            "role": UserPortfolioRoleChoices.ORGANIZATION_MEMBER,
            "request_permissions": "invalid_permission",  # Invalid choice
        }
        form = UserPortfolioPermissionsForm(data=form_data, instance=test_instance)
        self.assertFalse(form.is_valid())
        self.assertIn("request_permissions", form.errors)


class TestHostAdmin(TestCase):
    """Tests for the HostAdmin class as super user

    Notes:
      all tests share superuser; do not change this model in tests
      tests have available superuser, client, and admin
    """

    @classmethod
    def setUpClass(cls):
        cls.site = AdminSite()
        cls.factory = RequestFactory()
        cls.admin = MyHostAdmin(model=Host, admin_site=cls.site)
        cls.superuser = create_superuser()
        cls.staffuser = create_user()
        cls.omb_analyst = create_omb_analyst_user()

    def setUp(self):
        """Setup environment for a mock admin user"""
        super().setUp()
        self.client = Client(HTTP_HOST="localhost:8080")

    def tearDown(self):
        super().tearDown()
        Host.objects.all().delete()
        Domain.objects.all().delete()

    @classmethod
    def tearDownClass(cls):
        User.objects.all().delete()

    @less_console_noise_decorator
    def test_analyst_view(self):
        """Ensure analysts cannot view hosts list."""
        self.client.force_login(self.staffuser)
        response = self.client.get(reverse("admin:registrar_host_changelist"))
        self.assertEqual(response.status_code, 403)

    @less_console_noise_decorator
    def test_omb_analyst_view(self):
        """Ensure OMB analysts cannot view hosts list."""
        self.client.force_login(self.omb_analyst)
        response = self.client.get(reverse("admin:registrar_host_changelist"))
        self.assertEqual(response.status_code, 403)

    @less_console_noise_decorator
    def test_has_model_description(self):
        """Tests if this model has a model description on the table view"""
        self.client.force_login(self.superuser)
        response = self.client.get(
            "/admin/registrar/host/",
            follow=True,
        )

        # Make sure that the page is loaded correctly
        self.assertEqual(response.status_code, 200)

        # Test for a description snippet
        self.assertContains(response, "Entries in the Hosts table indicate the relationship between an approved domain")
        self.assertContains(response, "Show more")

    @less_console_noise_decorator
    def test_helper_text(self):
        """
        Tests for the correct helper text on this page
        """
        domain, _ = Domain.objects.get_or_create(name="fake.gov", state=Domain.State.READY)
        # Create a fake host
        host, _ = Host.objects.get_or_create(name="ns1.test.gov", domain=domain)

        self.client.force_login(self.superuser)
        response = self.client.get(
            "/admin/registrar/host/{}/change/".format(host.pk),
            follow=True,
        )

        # Make sure the page loaded
        self.assertEqual(response.status_code, 200)

        self.test_helper = GenericTestHelper(
            factory=self.factory,
            user=self.superuser,
            admin=self.admin,
            url="/admin/registrar/Host/",
            model=Host,
        )
        # These should exist in the response
        expected_values = [
            ("domain", "Domain associated with this host"),
        ]
        self.test_helper.assert_response_contains_distinct_values(response, expected_values)


class TestDomainInformationAdmin(TestCase):
    """Tests for the DomainInformationAdmin class as super or staff user

    Notes:
      all tests share superuser/staffuser; do not change these models in tests
      tests have available staffuser, superuser, client, test_helper and admin
    """

    @classmethod
    def setUpClass(cls):
        """Setup environment for a mock admin user"""
        cls.site = AdminSite()
        cls.factory = RequestFactory()
        cls.admin = DomainInformationAdmin(model=DomainInformation, admin_site=cls.site)
        cls.superuser = create_superuser()
        cls.staffuser = create_user()
        cls.omb_analyst = create_omb_analyst_user()
        cls.mock_data_generator = AuditedAdminMockData()
        cls.test_helper = GenericTestHelper(
            factory=cls.factory,
            user=cls.superuser,
            admin=cls.admin,
            url="/admin/registrar/DomainInformation/",
            model=DomainInformation,
        )

    def setUp(self):
        self.client = Client(HTTP_HOST="localhost:8080")
        self.nonfeddomain = Domain.objects.create(name="nonfeddomain.com")
        self.feddomain = Domain.objects.create(name="feddomain.com")
        self.fed_agency = FederalAgency.objects.create(
            agency="New FedExec Agency", federal_type=BranchChoices.EXECUTIVE
        )
        self.portfolio = Portfolio.objects.create(organization_name="new portfolio", requester=self.superuser)
        self.domain_info = DomainInformation.objects.create(
            domain=self.feddomain, portfolio=self.portfolio, requester=self.superuser
        )

    def tearDown(self):
        """Delete all Users, Domains, and UserDomainRoles"""
        DomainInformation.objects.all().delete()
        DomainRequest.objects.all().delete()
        Domain.objects.all().delete()
        DomainInformation.objects.all().delete()
        Portfolio.objects.all().delete()
        self.fed_agency.delete()
        Contact.objects.all().delete()

    @classmethod
    def tearDownClass(cls):
        User.objects.all().delete()
        SeniorOfficial.objects.all().delete()

    @less_console_noise_decorator
    def test_analyst_view(self):
        """Ensure regular analysts cannot view domain information list."""
        self.client.force_login(self.staffuser)
        response = self.client.get(reverse("admin:registrar_domaininformation_changelist"))
        self.assertEqual(response.status_code, 403)

    @less_console_noise_decorator
    def test_omb_analyst_view(self):
        """Ensure OMB analysts cannot view domain information list."""
        self.client.force_login(self.omb_analyst)
        response = self.client.get(reverse("admin:registrar_domaininformation_changelist"))
        self.assertEqual(response.status_code, 403)

    @less_console_noise_decorator
    def test_superuser_view(self):
        """Ensure superusers can view domain information list."""
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin:registrar_domaininformation_changelist"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.feddomain.name)

    @less_console_noise_decorator
    def test_analyst_change(self):
        """Ensure regular analysts cannot view/edit domain information directly."""
        self.client.force_login(self.staffuser)
        response = self.client.get(
            reverse("admin:registrar_domaininformation_change", args=[self.feddomain.domain_info.id])
        )
        self.assertEqual(response.status_code, 403)

    @less_console_noise_decorator
    def test_omb_analyst_change(self):
        """Ensure OMB analysts cannot view/edit domain information directly."""
        self.client.force_login(self.omb_analyst)
        response = self.client.get(
            reverse("admin:registrar_domaininformation_change", args=[self.feddomain.domain_info.id])
        )
        self.assertEqual(response.status_code, 403)

    @less_console_noise_decorator
    def test_superuser_change(self):
        """Ensure superusers can view/change domain information directly."""
        self.client.force_login(self.superuser)
        response = self.client.get(
            reverse("admin:registrar_domaininformation_change", args=[self.feddomain.domain_info.id])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.feddomain.name)

    @less_console_noise_decorator
    def test_domain_information_senior_official_is_alphabetically_sorted(self):
        """Tests if the senior offical dropdown is alphanetically sorted in the django admin display"""

        SeniorOfficial.objects.get_or_create(first_name="mary", last_name="joe", title="some other guy")
        SeniorOfficial.objects.get_or_create(first_name="alex", last_name="smoe", title="some guy")
        SeniorOfficial.objects.get_or_create(first_name="Zoup", last_name="Soup", title="title")

        contact, _ = Contact.objects.get_or_create(first_name="Henry", last_name="McFakerson")
        domain_request = completed_domain_request(
            name="city1244.gov", status=DomainRequest.DomainRequestStatus.IN_REVIEW
        )
        domain_request.approve()

        domain_info = DomainInformation.objects.get(domain_request=domain_request)
        request = self.factory.post("/admin/registrar/domaininformation/{}/change/".format(domain_info.pk))
        model_admin = AuditedAdmin(DomainInformation, self.site)

        # Get the queryset that would be returned for the list
        senior_offical_queryset = model_admin.formfield_for_foreignkey(
            DomainInformation.senior_official.field, request
        ).queryset

        # Make the list we're comparing on a bit prettier display-wise. Optional step.
        current_sort_order = []
        for official in senior_offical_queryset:
            current_sort_order.append(f"{official.first_name} {official.last_name}")

        expected_sort_order = ["alex smoe", "mary joe", "Zoup Soup"]

        self.assertEqual(current_sort_order, expected_sort_order)

    @less_console_noise_decorator
    def test_admin_can_see_cisa_region_federal(self):
        """Tests if admins can see CISA Region: N/A"""

        # Create a fake domain request
        _domain_request = completed_domain_request(status=DomainRequest.DomainRequestStatus.IN_REVIEW)
        _domain_request.approve()

        domain_information = DomainInformation.objects.filter(domain_request=_domain_request).get()

        self.client.force_login(self.superuser)
        response = self.client.get(
            "/admin/registrar/domaininformation/{}/change/".format(domain_information.pk),
            follow=True,
        )

        # Make sure the page loaded, and that we're on the right page
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, domain_information.domain.name)

        # Test if the page has the right CISA region
        expected_html = '<div class="flex-container margin-top-2"><span>CISA region: N/A</span></div>'
        # Remove whitespace from expected_html
        expected_html = "".join(expected_html.split())

        # Remove whitespace from response content
        response_content = "".join(response.content.decode().split())

        # Check if response contains expected_html
        self.assertIn(expected_html, response_content)

    @less_console_noise_decorator
    def test_admin_can_see_cisa_region_non_federal(self):
        """Tests if admins can see the correct CISA region"""

        # Create a fake domain request. State will be NY (2).
        _domain_request = completed_domain_request(
            status=DomainRequest.DomainRequestStatus.IN_REVIEW, organization_type="interstate"
        )
        _domain_request.approve()

        domain_information = DomainInformation.objects.filter(domain_request=_domain_request).get()
        self.client.force_login(self.superuser)
        response = self.client.get(
            "/admin/registrar/domaininformation/{}/change/".format(domain_information.pk),
            follow=True,
        )

        # Make sure the page loaded, and that we're on the right page
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, domain_information.domain.name)

        # Test if the page has the right CISA region
        expected_html = '<div class="flex-container margin-top-2"><span>CISA region: 2</span></div>'
        # Remove whitespace from expected_html
        expected_html = "".join(expected_html.split())

        # Remove whitespace from response content
        response_content = "".join(response.content.decode().split())

        # Check if response contains expected_html
        self.assertIn(expected_html, response_content)

    @less_console_noise_decorator
    def test_has_model_description(self):
        """Tests if this model has a model description on the table view"""
        self.client.force_login(self.superuser)
        response = self.client.get(
            "/admin/registrar/domaininformation/",
            follow=True,
        )

        # Make sure that the page is loaded correctly
        self.assertEqual(response.status_code, 200)

        # Test for a description snippet
        self.assertContains(response, "Domain information represents the basic metadata")
        self.assertContains(response, "Show more")

    @less_console_noise_decorator
    def test_helper_text(self):
        """
        Tests for the correct helper text on this page
        """

        # Create a fake domain request and domain
        domain_request = completed_domain_request(status=DomainRequest.DomainRequestStatus.IN_REVIEW)
        domain_request.approve()
        domain_info = DomainInformation.objects.filter(domain=domain_request.approved_domain).get()

        self.client.force_login(self.superuser)
        response = self.client.get(
            "/admin/registrar/domaininformation/{}/change/".format(domain_info.pk),
            follow=True,
        )

        # Make sure the page loaded, and that we're on the right page
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, domain_info.domain.name)

        # These should exist in the response
        expected_values = [
            ("requester", "Person who submitted the domain request"),
            ("domain_request", "Request associated with this domain"),
            ("no_other_contacts_rationale", "Required if requester does not list other employees"),
            ("urbanization", "Required for Puerto Rico only"),
        ]
        self.test_helper.assert_response_contains_distinct_values(response, expected_values)

    @less_console_noise_decorator
    def test_other_contacts_has_readonly_link(self):
        """Tests if the readonly other_contacts field has links"""

        # Create a fake domain request and domain
        domain_request = completed_domain_request(status=DomainRequest.DomainRequestStatus.IN_REVIEW)
        domain_request.approve()
        domain_info = DomainInformation.objects.filter(domain=domain_request.approved_domain).get()

        # Get the other contact
        other_contact = domain_info.other_contacts.all().first()

        self.client.force_login(self.superuser)

        response = self.client.get(
            "/admin/registrar/domaininformation/{}/change/".format(domain_info.pk),
            follow=True,
        )

        # Make sure the page loaded, and that we're on the right page
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, domain_info.domain.name)

        # Check that the page contains the url we expect
        expected_href = reverse("admin:registrar_contact_change", args=[other_contact.id])
        self.assertContains(response, expected_href)

        # Check that the page contains the link we expect.
        # Since the url is dynamic (populated by JS), we can test for its existence
        # by checking for the end tag.
        expected_url = "Testy Tester</a>"
        self.assertContains(response, expected_url)

    @less_console_noise_decorator
    def test_analyst_cant_access_domain_information(self):
        """Ensures that analysts can't directly access the DomainInformation page through /admin"""
        # Create fake requester
        _requester = User.objects.create(
            username="MrMeoward",
            first_name="Meoward",
            last_name="Jones",
        )

        # Create a fake domain request
        domain_request = completed_domain_request(status=DomainRequest.DomainRequestStatus.IN_REVIEW, user=_requester)
        domain_request.approve()
        domain_info = DomainInformation.objects.filter(domain=domain_request.approved_domain).get()

        self.client.force_login(self.staffuser)
        response = self.client.get(
            "/admin/registrar/domaininformation/{}/change/".format(domain_info.pk),
            follow=True,
        )

        # Make sure that we're denied access
        self.assertEqual(response.status_code, 403)

        # To make sure that its not a fluke, swap to an admin user
        # and try to access the same page. This should succeed.
        self.client.force_login(self.superuser)
        response = self.client.get(
            "/admin/registrar/domaininformation/{}/change/".format(domain_info.pk),
            follow=True,
        )

        # Make sure the page loaded, and that we're on the right page
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, domain_info.domain.name)

    @less_console_noise_decorator
    def test_contact_fields_have_detail_table(self):
        """Tests if the contact fields have the detail table which displays title, email, and phone"""

        # Create fake requester
        _requester = User.objects.create(
            username="MrMeoward",
            first_name="Meoward",
            last_name="Jones",
            email="meoward.jones@igorville.gov",
            phone="(555) 123 12345",
            title="Treat inspector",
        )

        # Create a fake domain request
        domain_request = completed_domain_request(status=DomainRequest.DomainRequestStatus.IN_REVIEW, user=_requester)
        domain_request.approve()
        domain_info = DomainInformation.objects.filter(domain=domain_request.approved_domain).get()

        self.client.force_login(self.superuser)
        response = self.client.get(
            "/admin/registrar/domaininformation/{}/change/".format(domain_info.pk),
            follow=True,
        )

        # Make sure the page loaded, and that we're on the right page
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, domain_info.domain.name)

        # Check that the modal has the right content
        # Check for the header

        # == Check for the requester == #

        # Check for the right title and phone number in the response.
        # We only need to check for the end tag
        # (Otherwise this test will fail if we change classes, etc)
        expected_requester_fields = [
            # Field, expected value
            ("title", "Treat inspector"),
            ("phone", "(555) 123 12345"),
        ]
        self.test_helper.assert_response_contains_distinct_values(response, expected_requester_fields)
        self.assertContains(response, "meoward.jones@igorville.gov")

        # Check for the field itself
        self.assertContains(response, "Meoward Jones")

        # == Check for the senior_official == #
        self.assertContains(response, "testy@town.com", count=2)
        expected_so_fields = [
            # Field, expected value
            ("title", "Chief Tester"),
            ("phone", "(555) 555 5555"),
        ]
        self.test_helper.assert_response_contains_distinct_values(response, expected_so_fields)

        self.assertContains(response, "Testy Tester", count=2)

        # == Test the other_employees field == #
        self.assertContains(response, "testy2@town.com", count=2)
        expected_other_employees_fields = [
            # Field, expected value
            ("title", "Another Tester"),
            ("phone", "(555) 555 5557"),
        ]
        self.test_helper.assert_response_contains_distinct_values(response, expected_other_employees_fields)

        # Test for the copy link
        # We expect 4 in the form + 2 from the js module copy-to-clipboard.js
        # that gets pulled in the test in django.contrib.staticfiles.finders.FileSystemFinder
        self.assertContains(response, "copy-to-clipboard", count=4)

        # cleanup this test
        domain_info.delete()
        domain_request.delete()
        _requester.delete()

    def test_readonly_fields_for_analyst(self):
        """Ensures that analysts have their permissions setup correctly"""
        with less_console_noise():
            request = self.factory.get("/")
            request.user = self.staffuser

            readonly_fields = self.admin.get_readonly_fields(request)

            expected_fields = [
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

            self.assertEqual(readonly_fields, expected_fields)

    def test_domain_sortable(self):
        """Tests if DomainInformation sorts by domain correctly"""
        with less_console_noise():
            self.client.force_login(self.superuser)

            # Assert that our sort works correctly
            self.test_helper.assert_table_sorted("1", ("domain__name",))

            # Assert that sorting in reverse works correctly
            self.test_helper.assert_table_sorted("-1", ("-domain__name",))

    def test_requester_sortable(self):
        """Tests if DomainInformation sorts by requester correctly"""
        with less_console_noise():
            self.client.force_login(self.superuser)

            # Assert that our sort works correctly
            self.test_helper.assert_table_sorted(
                "4",
                ("requester__first_name", "requester__last_name"),
            )

            # Assert that sorting in reverse works correctly
            self.test_helper.assert_table_sorted("-4", ("-requester__first_name", "-requester__last_name"))


class TestUserDomainRoleAdmin(WebTest):
    """Tests for the UserDomainRoleAdmin class as super user

    Notes:
      all tests share superuser; do not change this model in tests
      tests have available superuser, client, test_helper and admin
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.site = AdminSite()
        cls.factory = RequestFactory()
        cls.admin = UserDomainRoleAdmin(model=UserDomainRole, admin_site=cls.site)
        cls.superuser = create_superuser()
        cls.staffuser = create_user()
        cls.omb_analyst = create_omb_analyst_user()
        cls.test_helper = GenericTestHelper(
            factory=cls.factory,
            user=cls.superuser,
            admin=cls.admin,
            url="/admin/registrar/UserDomainRole/",
            model=UserDomainRole,
        )

    def setUp(self):
        """Setup environment for a mock admin user"""
        super().setUp()
        self.client = Client(HTTP_HOST="localhost:8080")
        self.client.force_login(self.superuser)
        self.app.set_user(self.superuser.username)

    def tearDown(self):
        """Delete all Users, Domains, and UserDomainRoles"""
        super().tearDown()
        UserDomainRole.objects.all().delete()
        Domain.objects.all().delete()
        User.objects.exclude(username="superuser").delete()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        User.objects.all().delete()

    @less_console_noise_decorator
    def test_analyst_view(self):
        """Ensure analysts cannot view user domain roles list."""
        self.client.force_login(self.staffuser)
        response = self.client.get(reverse("admin:registrar_userdomainrole_changelist"))
        self.assertEqual(response.status_code, 200)

    @less_console_noise_decorator
    def test_omb_analyst_view(self):
        """Ensure OMB analysts cannot view user domain roles list."""
        self.client.force_login(self.omb_analyst)
        response = self.client.get(reverse("admin:registrar_userdomainrole_changelist"))
        self.assertEqual(response.status_code, 403)

    @less_console_noise_decorator
    def test_omb_analyst_change(self):
        """Ensure OMB analysts cannot view/edit user domain roles list."""
        domain, _ = Domain.objects.get_or_create(name="anyrandomdomain.com")
        user_domain_role, _ = UserDomainRole.objects.get_or_create(
            user=self.superuser, domain=domain, role=[UserDomainRole.Roles.MANAGER]
        )
        self.client.force_login(self.omb_analyst)
        response = self.client.get(reverse("admin:registrar_userdomainrole_change", args=[user_domain_role.id]))
        self.assertEqual(response.status_code, 403)

    @less_console_noise_decorator
    def test_has_model_description(self):
        """Tests if this model has a model description on the table view"""
        self.client.force_login(self.superuser)
        response = self.client.get(
            "/admin/registrar/userdomainrole/",
            follow=True,
        )

        # Make sure that the page is loaded correctly
        self.assertEqual(response.status_code, 200)

        # Test for a description snippet
        self.assertContains(
            response, "This table represents the managers who are assigned to each domain in the registrar"
        )
        self.assertContains(response, "Show more")

    @less_console_noise_decorator
    def test_has_change_form_description(self):
        """Tests if this model has a model description on the change form view"""
        self.client.force_login(self.superuser)

        domain, _ = Domain.objects.get_or_create(name="systemofadown.com")

        user_domain_role, _ = UserDomainRole.objects.get_or_create(
            user=self.superuser, domain=domain, role=[UserDomainRole.Roles.MANAGER]
        )

        response = self.client.get(
            "/admin/registrar/userdomainrole/{}/change/".format(user_domain_role.pk),
            follow=True,
        )

        # Make sure that the page is loaded correctly
        self.assertEqual(response.status_code, 200)

        # Test for a description snippet
        self.assertContains(
            response,
            "If you add someone to a domain here, it won't trigger any email notifications.",
        )

    def test_domain_sortable(self):
        """Tests if the UserDomainrole sorts by domain correctly"""
        with less_console_noise():
            self.client.force_login(self.superuser)

            fake_user = User.objects.create(
                username="dummyuser", first_name="Stewart", last_name="Jones", email="AntarcticPolarBears@example.com"
            )

            # Create a list of UserDomainRoles that are in random order
            mocks_to_create = ["jkl.gov", "ghi.gov", "abc.gov", "def.gov"]
            for name in mocks_to_create:
                fake_domain = Domain.objects.create(name=name)
                UserDomainRole.objects.create(user=fake_user, domain=fake_domain, role="manager")

            # Assert that our sort works correctly
            self.test_helper.assert_table_sorted("2", ("domain__name",))

            # Assert that sorting in reverse works correctly
            self.test_helper.assert_table_sorted("-2", ("-domain__name",))

    def test_user_sortable(self):
        """Tests if the UserDomainrole sorts by user correctly"""
        with less_console_noise():
            self.client.force_login(self.superuser)

            mock_data_generator = AuditedAdminMockData()

            fake_domain = Domain.objects.create(name="igorville.gov")
            # Create a list of UserDomainRoles that are in random order
            mocks_to_create = ["jkl", "ghi", "abc", "def"]
            for name in mocks_to_create:
                # Creates a fake "User" object
                fake_user = mock_data_generator.dummy_user(name, "user")
                UserDomainRole.objects.create(user=fake_user, domain=fake_domain, role="manager")

            # Assert that our sort works correctly
            self.test_helper.assert_table_sorted("1", ("user__first_name", "user__last_name"))

            # Assert that sorting in reverse works correctly
            self.test_helper.assert_table_sorted("-1", ("-user__first_name", "-user__last_name"))

    def test_email_not_in_search(self):
        """Tests the search bar in Django Admin for UserDomainRoleAdmin.
        Should return no results for an invalid email."""
        with less_console_noise():
            # Have to get creative to get past linter
            self.client.force_login(self.superuser)

            fake_user = User.objects.create(
                username="dummyuser", first_name="Stewart", last_name="Jones", email="AntarcticPolarBears@example.com"
            )
            fake_domain = Domain.objects.create(name="test123")
            UserDomainRole.objects.create(user=fake_user, domain=fake_domain, role="manager")
            # Make the request using the Client class
            # which handles CSRF
            # Follow=True handles the redirect
            response = self.client.get(
                "/admin/registrar/userdomainrole/",
                {
                    "q": "testmail@igorville.com",
                },
                follow=True,
            )

            # Assert that the query is added to the extra_context
            self.assertIn("search_query", response.context)
            # Assert the content of filters and search_query
            search_query = response.context["search_query"]
            self.assertEqual(search_query, "testmail@igorville.com")

            # We only need to check for the end of the HTML string
            self.assertNotContains(response, "Stewart Jones antarcticpolarbears@example.com</a></th>")

    def test_email_in_search(self):
        """Tests the search bar in Django Admin for UserDomainRoleAdmin.
        Should return results for an valid email."""
        with less_console_noise():
            # Have to get creative to get past linter
            self.client.force_login(self.superuser)

            fake_user = User.objects.create(
                username="dummyuser", first_name="Joe", last_name="Jones", email="AntarcticPolarBears@example.com"
            )
            fake_domain = Domain.objects.create(name="fake")
            UserDomainRole.objects.create(user=fake_user, domain=fake_domain, role="manager")
            # Make the request using the Client class
            # which handles CSRF
            # Follow=True handles the redirect
            response = self.client.get(
                "/admin/registrar/userdomainrole/",
                {
                    "q": "AntarcticPolarBears@example.com",
                },
                follow=True,
            )

            # Assert that the query is added to the extra_context
            self.assertIn("search_query", response.context)

            search_query = response.context["search_query"]
            self.assertEqual(search_query, "AntarcticPolarBears@example.com")

            # We only need to check for the end of the HTML string
            self.assertContains(response, "Joe Jones antarcticpolarbears@example.com</a></th>", count=1)

    @less_console_noise_decorator
    def test_custom_delete_confirmation_page(self):
        """Tests if custom alerts display on User Domain Role delete page"""
        domain, _ = Domain.objects.get_or_create(name="user-domain-role-test.gov", state=Domain.State.READY)
        domain_role, _ = UserDomainRole.objects.get_or_create(domain=domain, user=self.superuser)

        domain_invitation_change_page = self.app.get(
            reverse("admin:registrar_userdomainrole_change", args=[domain_role.pk])
        )

        self.assertContains(domain_invitation_change_page, "user-domain-role-test.gov")
        # click the "Delete" link
        confirmation_page = domain_invitation_change_page.click("Delete", index=0)

        custom_alert_content = "If you remove someone from a domain here"
        self.assertContains(confirmation_page, custom_alert_content)

    @less_console_noise_decorator
    def test_custom_selected_delete_confirmation_page(self):
        """Tests if custom alerts display on selected delete page from User Domain Roles table"""
        domain, _ = Domain.objects.get_or_create(name="domain-invitation-test.gov", state=Domain.State.READY)
        domain_role, _ = UserDomainRole.objects.get_or_create(domain=domain, user=self.superuser)

        # Get the index. The post expects the index to be encoded as a string
        index = f"{domain_role.id}"

        test_helper = GenericTestHelper(
            factory=self.factory,
            user=self.superuser,
            admin=self.admin,
            url=reverse("admin:registrar_userdomainrole_changelist"),
            model=Domain,
            client=self.client,
        )

        # Simulate selecting a single record, then clicking "Delete selected domains"
        response = test_helper.get_table_delete_confirmation_page("0", index)

        # Check for custom alert message
        custom_alert_content = "If you remove someone from a domain here"
        self.assertContains(response, custom_alert_content)


class TestListHeaderAdmin(TestCase):
    """Tests for the ListHeaderAdmin class as super user

    Notes:
      all tests share superuser; do not change this model in tests
      tests have available superuser, client and admin
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.site = AdminSite()
        cls.factory = RequestFactory()
        cls.admin = ListHeaderAdmin(model=DomainRequest, admin_site=None)
        cls.superuser = create_superuser()

    def setUp(self):
        super().setUp()
        self.client = Client(HTTP_HOST="localhost:8080")

    def tearDown(self):
        # delete any domain requests too
        DomainInformation.objects.all().delete()
        DomainRequest.objects.all().delete()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        User.objects.all().delete()

    def test_changelist_view(self):
        with less_console_noise():
            self.client.force_login(self.superuser)
            # Mock a user
            user = mock_user()
            # Make the request using the Client class
            # which handles CSRF
            # Follow=True handles the redirect
            response = self.client.get(
                "/admin/registrar/domainrequest/",
                {
                    "status__exact": "started",
                    "investigator__id__exact": user.id,
                    "q": "Hello",
                },
                follow=True,
            )
            # Assert that the filters and search_query are added to the extra_context
            self.assertIn("filters", response.context)
            self.assertIn("search_query", response.context)
            # Assert the content of filters and search_query
            filters = response.context["filters"]
            search_query = response.context["search_query"]
            self.assertEqual(search_query, "Hello")
            self.assertEqual(
                filters,
                [
                    {"parameter_name": "status", "parameter_value": "started"},
                    {
                        "parameter_name": "investigator",
                        "parameter_value": user.first_name + " " + user.last_name,
                    },
                ],
            )

    def test_get_filters(self):
        with less_console_noise():
            # Create a mock request object
            request = self.factory.get("/admin/yourmodel/")
            # Set the GET parameters for testing
            request.GET = {
                "status": "started",
                "investigator": "Jeff Lebowski",
                "q": "search_value",
            }
            # Call the get_filters method
            filters = self.admin.get_filters(request)
            # Assert the filters extracted from the request GET
            self.assertEqual(
                filters,
                [
                    {"parameter_name": "status", "parameter_value": "started"},
                    {"parameter_name": "investigator", "parameter_value": "Jeff Lebowski"},
                ],
            )


class TestMyUserAdmin(MockDbForSharedTests, WebTest):
    """Tests for the MyUserAdmin class as super or staff user

    Notes:
      all tests share superuser/staffuser; do not change these models in tests
      all tests share MockDb; do not change models defined therein in tests
      tests have available staffuser, superuser, client, test_helper and admin
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        admin_site = AdminSite()
        cls.admin = MyUserAdmin(model=get_user_model(), admin_site=admin_site)
        cls.superuser = create_superuser()
        cls.staffuser = create_user()
        cls.omb_analyst = create_omb_analyst_user()
        cls.test_helper = GenericTestHelper(admin=cls.admin)

    def setUp(self):
        super().setUp()
        self.app.set_user(self.superuser.username)
        self.client = Client(HTTP_HOST="localhost:8080")

    def tearDown(self):
        super().tearDown()
        DomainRequest.objects.all().delete()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        User.objects.all().delete()

    @less_console_noise_decorator
    def test_omb_analyst_view(self):
        """Ensure OMB analysts cannot view users list."""
        self.client.force_login(self.omb_analyst)
        response = self.client.get(reverse("admin:registrar_user_changelist"))
        self.assertEqual(response.status_code, 403)

    @less_console_noise_decorator
    def test_has_model_description(self):
        """Tests if this model has a model description on the table view"""
        self.client.force_login(self.superuser)
        response = self.client.get(
            "/admin/registrar/user/",
            follow=True,
        )

        # Make sure that the page is loaded correctly
        self.assertEqual(response.status_code, 200)

        # Test for a description snippet
        self.assertContains(response, "A user is anyone who has access to the registrar.")
        self.assertContains(response, "Show more")

    @less_console_noise_decorator
    def test_helper_text(self):
        """
        Tests for the correct helper text on this page
        """
        user = self.staffuser

        self.client.force_login(self.superuser)
        response = self.client.get(
            "/admin/registrar/user/{}/change/".format(user.pk),
            follow=True,
        )

        # Make sure the page loaded
        self.assertEqual(response.status_code, 200)

        # These should exist in the response
        expected_values = [
            ("password", "Raw passwords are not stored, so they will not display here."),
            ("status", 'Users in "restricted" status cannot make updates in the registrar or start a new request.'),
            ("is_staff", "Designates whether the user can log in to this admin site"),
            ("is_superuser", "For development purposes only; provides superuser access on the database level"),
        ]
        self.test_helper.assert_response_contains_distinct_values(response, expected_values)

    @less_console_noise_decorator
    def test_list_display_without_username(self):
        request = self.client.request().wsgi_request
        request.user = self.staffuser

        list_display = self.admin.get_list_display(request)
        expected_list_display = [
            "email",
            "first_name",
            "last_name",
            "group",
            "status",
        ]

        self.assertEqual(list_display, expected_list_display)
        self.assertNotIn("username", list_display)

    def test_get_fieldsets_superuser(self):
        with less_console_noise():
            request = self.client.request().wsgi_request
            request.user = self.superuser
            fieldsets = self.admin.get_fieldsets(request)

            expected_fieldsets = super(MyUserAdmin, self.admin).get_fieldsets(request)
            self.assertEqual(fieldsets, expected_fieldsets)

    def test_get_fieldsets_cisa_analyst(self):
        with less_console_noise():
            request = self.client.request().wsgi_request
            request.user = self.staffuser
            fieldsets = self.admin.get_fieldsets(request)
            expected_fieldsets = (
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
            self.assertEqual(fieldsets, expected_fieldsets)

    @GenericTestHelper.switch_to_enterprise_mode_wrapper
    def test_get_fieldsets_cisa_analyst_organization(self):
        with less_console_noise():
            request = self.client.request().wsgi_request
            request.user = self.staffuser
            fieldsets = self.admin.get_fieldsets(request)
            expected_fieldsets = (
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
                ("Associated portfolios", {"fields": ("portfolios",)}),
            )

            self.assertEqual(fieldsets, expected_fieldsets)

    @less_console_noise_decorator
    def test_analyst_can_see_related_domains_and_requests_in_user_form(self):
        """Tests if an analyst can see the related domains and domain requests for a user in that user's form"""

        # From MockDb, we have self.meoward_user which we'll use as requester
        # Create fake domain requests
        domain_request_started = completed_domain_request(
            status=DomainRequest.DomainRequestStatus.STARTED, user=self.meoward_user, name="started.gov"
        )
        domain_request_submitted = completed_domain_request(
            status=DomainRequest.DomainRequestStatus.SUBMITTED, user=self.meoward_user, name="submitted.gov"
        )
        domain_request_in_review = completed_domain_request(
            status=DomainRequest.DomainRequestStatus.IN_REVIEW, user=self.meoward_user, name="in-review.gov"
        )
        domain_request_withdrawn = completed_domain_request(
            status=DomainRequest.DomainRequestStatus.WITHDRAWN, user=self.meoward_user, name="withdrawn.gov"
        )
        domain_request_approved = completed_domain_request(
            status=DomainRequest.DomainRequestStatus.APPROVED, user=self.meoward_user, name="approved.gov"
        )
        domain_request_rejected = completed_domain_request(
            status=DomainRequest.DomainRequestStatus.REJECTED, user=self.meoward_user, name="rejected.gov"
        )
        domain_request_ineligible = completed_domain_request(
            status=DomainRequest.DomainRequestStatus.INELIGIBLE, user=self.meoward_user, name="ineligible.gov"
        )

        # From MockDb, we have sel.meoward_user who's admin on
        # self.domain_1 - READY
        # self.domain_2 - DNS_NEEDED
        # self.domain_11 - READY
        # self.domain_12 - READY
        # DELETED:
        domain_deleted, _ = Domain.objects.get_or_create(
            name="domain_deleted.gov", state=Domain.State.DELETED, deleted=timezone.make_aware(datetime(2024, 4, 2))
        )
        role, _ = UserDomainRole.objects.get_or_create(
            user=self.meoward_user, domain=domain_deleted, role=UserDomainRole.Roles.MANAGER
        )

        self.client.force_login(self.staffuser)
        response = self.client.get(
            "/admin/registrar/user/{}/change/".format(self.meoward_user.id),
            follow=True,
        )

        # Make sure the page loaded and contains the expected domain request names and links to the domain requests
        self.assertEqual(response.status_code, 200)

        self.assertContains(response, domain_request_submitted.requested_domain.name)
        expected_href = reverse("admin:registrar_domainrequest_change", args=[domain_request_submitted.pk])
        self.assertContains(response, expected_href)

        self.assertContains(response, domain_request_in_review.requested_domain.name)
        expected_href = reverse("admin:registrar_domainrequest_change", args=[domain_request_in_review.pk])
        self.assertContains(response, expected_href)

        self.assertContains(response, domain_request_approved.requested_domain.name)
        expected_href = reverse("admin:registrar_domainrequest_change", args=[domain_request_approved.pk])
        self.assertContains(response, expected_href)

        self.assertContains(response, domain_request_rejected.requested_domain.name)
        expected_href = reverse("admin:registrar_domainrequest_change", args=[domain_request_rejected.pk])
        self.assertContains(response, expected_href)

        self.assertContains(response, domain_request_ineligible.requested_domain.name)
        expected_href = reverse("admin:registrar_domainrequest_change", args=[domain_request_ineligible.pk])
        self.assertContains(response, expected_href)

        # We filter out those requests
        # STARTED
        self.assertNotContains(response, domain_request_started.requested_domain.name)
        expected_href = reverse("admin:registrar_domainrequest_change", args=[domain_request_started.pk])
        self.assertNotContains(response, expected_href)

        # WITHDRAWN
        self.assertNotContains(response, domain_request_withdrawn.requested_domain.name)
        expected_href = reverse("admin:registrar_domainrequest_change", args=[domain_request_withdrawn.pk])
        self.assertNotContains(response, expected_href)

        # Make sure the page contains the expected domain names and links to the domains
        self.assertContains(response, self.domain_1.name)
        expected_href = reverse("admin:registrar_domain_change", args=[self.domain_1.pk])
        self.assertContains(response, expected_href)

        # We filter out DELETED
        self.assertNotContains(response, domain_deleted.name)
        expected_href = reverse("admin:registrar_domain_change", args=[domain_deleted.pk])
        self.assertNotContains(response, expected_href)

        # We have no pending invitations message for portfolio invites not invited
        self.assertContains(response, "Pending Invitation", count=2)

        # Portfolio name appears twice(once for domain requests, once for domains)
        self.assertContains(response, self.portfolio_1.organization_name, count=2)

        # Must clean up within test since MockDB is shared across tests for performance reasons
        domain_request_started_id = domain_request_started.id
        domain_request_submitted_id = domain_request_submitted.id
        domain_request_in_review_id = domain_request_in_review.id
        domain_request_withdrawn_id = domain_request_withdrawn.id
        domain_request_approved_id = domain_request_approved.id
        domain_request_rejected_id = domain_request_rejected.id
        domain_request_ineligible_id = domain_request_ineligible.id
        domain_request_ids = [
            domain_request_started_id,
            domain_request_submitted_id,
            domain_request_in_review_id,
            domain_request_withdrawn_id,
            domain_request_approved_id,
            domain_request_rejected_id,
            domain_request_ineligible_id,
        ]
        DomainRequest.objects.filter(id__in=domain_request_ids).delete()
        domain_deleted.delete()
        role.delete()

    def test_analyst_cannot_see_selects_for_portfolio_role_and_permissions_in_user_form(self):
        """Can only test for the presence of a base element. The multiselects and the h2->h3 conversion are all
        dynamically generated."""

        self.client.force_login(self.staffuser)
        response = self.client.get(
            "/admin/registrar/user/{}/change/".format(self.meoward_user.id),
            follow=True,
        )

        self.assertEqual(response.status_code, 200)

        self.assertNotContains(response, "Portfolio roles:")
        self.assertNotContains(response, "Portfolio additional permissions:")

    @less_console_noise_decorator
    def test_user_can_see_related_portfolios_and_no_requests_and_no_domains_tables(self):
        """Tests if a user can see the portfolios with no domains or domain requests"""
        portfolio, _ = Portfolio.objects.get_or_create(organization_name="TestForUser", requester=self.superuser)
        UserPortfolioPermission.objects.get_or_create(
            user=self.superuser, portfolio=portfolio, roles=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN]
        )
        response = self.app.get(reverse("admin:registrar_user_change", args=[self.superuser.pk]))
        expected_href = reverse("admin:registrar_portfolio_change", args=[portfolio.pk])
        self.assertContains(response, expected_href)

        # Check if the portfolio name appears once for domains and domain requests
        # it should indicate there are no domains and no domain requests
        self.assertContains(response, str(portfolio), count=2)
        self.assertContains(response, "No domains", count=1)
        self.assertContains(response, "No domain requests", count=1)
        self.assertNotContains(response, '<table class="usa-table">')

        # cleanup
        UserPortfolioPermission.objects.filter(portfolio=portfolio).delete()
        portfolio.delete()

    @less_console_noise_decorator
    def test_user_no_portfolio_does_not_appear_no_requests_and_no_domains_assoc_with_no_port(self):
        # Creating domain and domain requests with and without a portfolio
        draft_domain_port = DraftDomain.objects.create(name="testdomainrequestnoportfolio.gov")

        domain_req = DomainRequest.objects.create(
            requester=self.superuser,
            requested_domain=draft_domain_port,
            status=DomainRequest.DomainRequestStatus.IN_REVIEW,
            portfolio=self.portfolio_1,
        )

        perm = UserPortfolioPermission.objects.create(
            user=self.superuser, portfolio=self.portfolio_1, roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER]
        )
        domain_req.submit()
        # check that the "no portfolio" title does not appear since it has no domain requests or domains associated
        response = self.app.get(reverse("admin:registrar_user_change", args=[self.superuser.pk]))
        self.assertNotContains(response, "No portfolio")
        self.assertContains(response, draft_domain_port.name)
        self.assertContains(response, self.portfolio_1.organization_name)

        # cleanup
        domain_req.delete()
        draft_domain_port.delete()
        perm.delete()

    @less_console_noise_decorator
    def test_user_with_domains_and_requests_with_no_portfolio_and_with_portfolio(self):
        # No portfolio domains and domain requests
        draft_domain_no_port = DraftDomain.objects.create(name="testdomainrequestnoportfolio.gov")
        domain_req_no_port = DomainRequest.objects.create(
            requester=self.superuser,
            requested_domain=draft_domain_no_port,
            status=DomainRequest.DomainRequestStatus.SUBMITTED,
        )

        domain_no_portfolio = Domain.objects.create(name="domainnoportfolio.gov")
        domain_info = DomainInformation.objects.create(domain=domain_no_portfolio, requester=self.superuser)
        role = UserDomainRole.objects.create(domain=domain_no_portfolio, user=self.superuser)

        # Portfolio with domain
        # add user portfolio perm
        perm = UserPortfolioPermission.objects.create(
            user=self.superuser, portfolio=self.portfolio_1, roles=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN]
        )
        domain_portfolio = Domain.objects.create(name="domainportfolio.gov")
        domain_info_2 = DomainInformation.objects.create(
            domain=domain_portfolio, requester=self.superuser, portfolio=self.portfolio_1
        )
        role_2 = UserDomainRole.objects.create(domain=domain_portfolio, user=self.superuser)

        response = self.app.get(reverse("admin:registrar_user_change", args=[self.superuser.pk]))

        # No portfolio should have one domain and one domain request, it will appear twice
        self.assertContains(response, "No domain requests")
        self.assertContains(response, "No portfolio", count=2)
        self.assertContains(response, '<table class="usa-table">', count=3)

        # cleanup
        domain_req_no_port.delete()
        draft_domain_no_port.delete()
        domain_no_portfolio.delete()
        domain_portfolio.delete()
        domain_info.delete()
        domain_info_2.delete()
        role.delete()
        role_2.delete()
        perm.delete()


class AuditedAdminTest(TestCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.site = AdminSite()
        cls.factory = RequestFactory()

    def setUp(self):
        super().setUp()
        self.client = Client(HTTP_HOST="localhost:8080")
        self.staffuser = create_user()

    def tearDown(self):
        super().tearDown()
        DomainInformation.objects.all().delete()
        DomainRequest.objects.all().delete()
        DomainInvitation.objects.all().delete()

    def order_by_desired_field_helper(self, obj_to_sort: AuditedAdmin, request, field_name, *obj_names):
        with less_console_noise():
            formatted_sort_fields = []
            for obj in obj_names:
                formatted_sort_fields.append("{}__{}".format(field_name, obj))

            ordered_list = list(
                obj_to_sort.get_queryset(request).order_by(*formatted_sort_fields).values_list(*formatted_sort_fields)
            )

            return ordered_list

    @less_console_noise_decorator
    def test_alphabetically_sorted_domain_request_investigator(self):
        """Tests if the investigator field is alphabetically sorted by mimicking
        the call event flow"""
        # Creates multiple domain requests - review status does not matter
        domain_requests = multiple_unalphabetical_domain_objects("domain_request")

        # Create a mock request
        domain_request_request = self.factory.post(
            "/admin/registrar/domainrequest/{}/change/".format(domain_requests[0].pk)
        )

        # Get the formfield data from the domain request page
        domain_request_admin = AuditedAdmin(DomainRequest, self.site)
        field = DomainRequest.investigator.field
        domain_request_queryset = domain_request_admin.formfield_for_foreignkey(field, domain_request_request).queryset

        request = self.factory.post(
            "/admin/autocomplete/?app_label=registrar&model_name=domainrequest&field_name=investigator"
        )

        sorted_fields = ["first_name", "last_name", "email"]
        desired_sort_order = list(User.objects.filter(is_staff=True).order_by(*sorted_fields))

        # Grab the data returned from get search results
        admin = MyUserAdmin(User, self.site)
        search_queryset = admin.get_search_results(request, domain_request_queryset, None)[0]
        current_sort_order = list(search_queryset)

        self.assertEqual(
            desired_sort_order,
            current_sort_order,
            "Investigator is not ordered alphabetically",
        )

    # This test case should be refactored in general, as it is too overly specific and engineered
    def test_alphabetically_sorted_fk_fields_domain_request(self):
        with less_console_noise():
            tested_fields = [
                # Senior offical is commented out for now - this is alphabetized
                # and this test does not accurately reflect that.
                # DomainRequest.senior_official.field,
                # DomainRequest.investigator.field,
                DomainRequest.requester.field,
                DomainRequest.requested_domain.field,
            ]

            # Creates multiple domain requests - review status does not matter
            domain_requests = multiple_unalphabetical_domain_objects("domain_request")

            # Create a mock request
            request = self.factory.post("/admin/registrar/domainrequest/{}/change/".format(domain_requests[0].pk))

            model_admin = AuditedAdmin(DomainRequest, self.site)

            sorted_fields = []
            # Typically we wouldn't want two nested for fields,
            # but both fields are of a fixed length.
            # For test case purposes, this should be performant.
            for field in tested_fields:
                with self.subTest(field=field):
                    isNamefield: bool = field == DomainRequest.requested_domain.field
                    if isNamefield:
                        sorted_fields = ["name"]
                    else:
                        sorted_fields = ["first_name", "last_name"]
                    # We want both of these to be lists, as it is richer test wise.

                    desired_order = self.order_by_desired_field_helper(model_admin, request, field.name, *sorted_fields)
                    current_sort_order = list(model_admin.formfield_for_foreignkey(field, request).queryset)

                    # Conforms to the same object structure as desired_order
                    current_sort_order_coerced_type = []

                    # This is necessary as .queryset and get_queryset
                    # return lists of different types/structures.
                    # We need to parse this data and coerce them into the same type.
                    for contact in current_sort_order:
                        if not isNamefield:
                            first = contact.first_name
                            last = contact.last_name
                        else:
                            first = contact.name
                            last = None

                        name_tuple = self.coerced_fk_field_helper(first, last, field.name, ":")
                        if name_tuple is not None:
                            current_sort_order_coerced_type.append(name_tuple)

                    self.assertEqual(
                        desired_order,
                        current_sort_order_coerced_type,
                        "{} is not ordered alphabetically".format(field.name),
                    )

    def test_alphabetically_sorted_fk_fields_domain_information(self):
        with less_console_noise():
            tested_fields = [
                # Senior offical is commented out for now - this is alphabetized
                # and this test does not accurately reflect that.
                # DomainInformation.senior_official.field,
                # DomainInformation.requester.field,
                (DomainInformation.domain.field, ["name"]),
                (DomainInformation.domain_request.field, ["requested_domain__name"]),
            ]
            # Creates multiple domain requests - review status does not matter
            domain_requests = multiple_unalphabetical_domain_objects("information")

            # Create a mock request
            request = self.factory.post("/admin/registrar/domaininformation/{}/change/".format(domain_requests[0].pk))

            model_admin = AuditedAdmin(DomainInformation, self.site)

            sorted_fields = []
            # Typically we wouldn't want two nested for fields,
            # but both fields are of a fixed length.
            # For test case purposes, this should be performant.
            for field in tested_fields:
                isOtherOrderfield: bool = isinstance(field, tuple)
                field_obj = None
                if isOtherOrderfield:
                    sorted_fields = field[1]
                    field_obj = field[0]
                else:
                    sorted_fields = ["first_name", "last_name"]
                    field_obj = field
                # We want both of these to be lists, as it is richer test wise.
                desired_order = self.order_by_desired_field_helper(model_admin, request, field_obj.name, *sorted_fields)
                current_sort_order = list(model_admin.formfield_for_foreignkey(field_obj, request).queryset)

                # Conforms to the same object structure as desired_order
                current_sort_order_coerced_type = []
                # This is necessary as .queryset and get_queryset
                # return lists of different types/structures.
                # We need to parse this data and coerce them into the same type.
                for obj in current_sort_order:
                    last = None
                    if not isOtherOrderfield:
                        first = obj.first_name
                        last = obj.last_name
                    elif field_obj == DomainInformation.domain.field:
                        first = obj.name
                    elif field_obj == DomainInformation.domain_request.field:
                        first = obj.requested_domain.name

                    name_tuple = self.coerced_fk_field_helper(first, last, field_obj.name, ":")
                    if name_tuple is not None:
                        current_sort_order_coerced_type.append(name_tuple)

                self.assertEqual(
                    desired_order,
                    current_sort_order_coerced_type,
                    "{} is not ordered alphabetically".format(field_obj.name),
                )

    def test_alphabetically_sorted_fk_fields_domain_invitation(self):
        with less_console_noise():
            tested_fields = [DomainInvitation.domain.field]

            # Creates multiple domain requests - review status does not matter
            domain_requests = multiple_unalphabetical_domain_objects("invitation")

            # Create a mock request
            request = self.factory.post("/admin/registrar/domaininvitation/{}/change/".format(domain_requests[0].pk))

            model_admin = AuditedAdmin(DomainInvitation, self.site)

            sorted_fields = []
            # Typically we wouldn't want two nested for fields,
            # but both fields are of a fixed length.
            # For test case purposes, this should be performant.
            for field in tested_fields:
                sorted_fields = ["name"]
                # We want both of these to be lists, as it is richer test wise.

                desired_order = self.order_by_desired_field_helper(model_admin, request, field.name, *sorted_fields)
                current_sort_order = list(model_admin.formfield_for_foreignkey(field, request).queryset)

                # Conforms to the same object structure as desired_order
                current_sort_order_coerced_type = []

                # This is necessary as .queryset and get_queryset
                # return lists of different types/structures.
                # We need to parse this data and coerce them into the same type.
                for contact in current_sort_order:
                    first = contact.name
                    last = None

                    name_tuple = self.coerced_fk_field_helper(first, last, field.name, ":")
                    if name_tuple is not None:
                        current_sort_order_coerced_type.append(name_tuple)

                self.assertEqual(
                    desired_order,
                    current_sort_order_coerced_type,
                    "{} is not ordered alphabetically".format(field.name),
                )

    def coerced_fk_field_helper(self, first_name, last_name, field_name, queryset_shorthand):
        """Handles edge cases for test cases"""
        if first_name is None:
            raise ValueError("Invalid value for first_name, must be defined")

        returned_tuple = (first_name, last_name)
        # Handles edge case for names - structured strangely
        if last_name is None:
            return (first_name,)

        split_name = first_name.split(queryset_shorthand)
        if len(split_name) == 2 and split_name[1] == field_name:
            return returned_tuple
        else:
            return None


class DomainSessionVariableTest(TestCase):
    """Test cases for session variables in Django Admin"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.factory = RequestFactory()
        cls.admin = DomainAdmin(Domain, None)
        cls.superuser = create_superuser()

    def setUp(self):
        super().setUp()
        self.client = Client(HTTP_HOST="localhost:8080")

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        User.objects.all().delete()

    def test_session_vars_set_correctly(self):
        """Checks if session variables are being set correctly"""

        with less_console_noise():
            self.client.force_login(self.superuser)

            dummy_domain_information = generic_domain_object("information", "session")
            request = self.get_factory_post_edit_domain(dummy_domain_information.domain.pk)
            self.populate_session_values(request, dummy_domain_information.domain)
            self.assertEqual(request.session["analyst_action"], "edit")
            self.assertEqual(
                request.session["analyst_action_location"],
                dummy_domain_information.domain.pk,
            )

    def test_session_vars_set_correctly_hardcoded_domain(self):
        """Checks if session variables are being set correctly"""

        with less_console_noise():
            self.client.force_login(self.superuser)

            dummy_domain_information: Domain = generic_domain_object("information", "session")
            dummy_domain_information.domain.pk = 1

            request = self.get_factory_post_edit_domain(dummy_domain_information.domain.pk)
            self.populate_session_values(request, dummy_domain_information.domain)
            self.assertEqual(request.session["analyst_action"], "edit")
            self.assertEqual(request.session["analyst_action_location"], 1)

    def test_session_variables_reset_correctly(self):
        """Checks if incorrect session variables get overridden"""

        with less_console_noise():
            self.client.force_login(self.superuser)

            dummy_domain_information = generic_domain_object("information", "session")
            request = self.get_factory_post_edit_domain(dummy_domain_information.domain.pk)

            self.populate_session_values(request, dummy_domain_information.domain, preload_bad_data=True)

            self.assertEqual(request.session["analyst_action"], "edit")
            self.assertEqual(
                request.session["analyst_action_location"],
                dummy_domain_information.domain.pk,
            )

    def test_session_variables_retain_information(self):
        """Checks to see if session variables retain old information"""

        with less_console_noise():
            self.client.force_login(self.superuser)

            dummy_domain_information_list = multiple_unalphabetical_domain_objects("information")
            for item in dummy_domain_information_list:
                request = self.get_factory_post_edit_domain(item.domain.pk)
                self.populate_session_values(request, item.domain)

                self.assertEqual(request.session["analyst_action"], "edit")
                self.assertEqual(request.session["analyst_action_location"], item.domain.pk)

    def test_session_variables_concurrent_requests(self):
        """Simulates two requests at once"""

        with less_console_noise():
            self.client.force_login(self.superuser)

            info_first = generic_domain_object("information", "session")
            info_second = generic_domain_object("information", "session2")

            request_first = self.get_factory_post_edit_domain(info_first.domain.pk)
            request_second = self.get_factory_post_edit_domain(info_second.domain.pk)

            self.populate_session_values(request_first, info_first.domain, True)
            self.populate_session_values(request_second, info_second.domain, True)

            # Check if anything got nulled out
            self.assertNotEqual(request_first.session["analyst_action"], None)
            self.assertNotEqual(request_second.session["analyst_action"], None)
            self.assertNotEqual(request_first.session["analyst_action_location"], None)
            self.assertNotEqual(request_second.session["analyst_action_location"], None)

            # Check if they are both the same action 'type'
            self.assertEqual(request_first.session["analyst_action"], "edit")
            self.assertEqual(request_second.session["analyst_action"], "edit")

            # Check their locations, and ensure they aren't the same across both
            self.assertNotEqual(
                request_first.session["analyst_action_location"],
                request_second.session["analyst_action_location"],
            )

    def populate_session_values(self, request, domain_object, preload_bad_data=False):
        """Boilerplate for creating mock sessions"""
        request.user = self.client
        request.session = SessionStore()
        request.session.create()
        if preload_bad_data:
            request.session["analyst_action"] = "invalid"
            request.session["analyst_action_location"] = "bad location"
        self.admin.response_change(request, domain_object)

    def get_factory_post_edit_domain(self, primary_key):
        """Posts to registrar domain change
        with the edit domain button 'clicked',
        then returns the factory object"""
        return self.factory.post(
            reverse("admin:registrar_domain_change", args=(primary_key,)),
            {"_edit_domain": "true"},
            follow=True,
        )


class TestContactAdmin(TestCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.site = AdminSite()
        cls.factory = RequestFactory()
        cls.admin = ContactAdmin(model=Contact, admin_site=None)
        cls.superuser = create_superuser()
        cls.staffuser = create_user()
        cls.omb_analyst = create_omb_analyst_user()

    def setUp(self):
        super().setUp()
        self.client = Client(HTTP_HOST="localhost:8080")

    def tearDown(self):
        super().tearDown()
        DomainRequest.objects.all().delete()
        Contact.objects.all().delete()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        User.objects.all().delete()

    @less_console_noise_decorator
    def test_omb_analyst_view(self):
        """Ensure OMB analysts cannot view contact list."""
        self.client.force_login(self.omb_analyst)
        response = self.client.get(reverse("admin:registrar_contact_changelist"))
        self.assertEqual(response.status_code, 403)

    @less_console_noise_decorator
    def test_has_model_description(self):
        """Tests if this model has a model description on the table view"""
        self.client.force_login(self.superuser)
        response = self.client.get(
            "/admin/registrar/contact/",
            follow=True,
        )

        # Make sure that the page is loaded correctly
        self.assertEqual(response.status_code, 200)

        # Test for a description snippet
        self.assertContains(response, "This table contains anyone listed in a non-portfolio domain request")
        self.assertContains(response, "Show more")

    def test_readonly_when_restricted_staffuser(self):
        with less_console_noise():
            request = self.factory.get("/")
            request.user = self.staffuser

            readonly_fields = self.admin.get_readonly_fields(request)

            expected_fields = ["email"]

            self.assertEqual(readonly_fields, expected_fields)

    def test_readonly_when_restricted_superuser(self):
        with less_console_noise():
            request = self.factory.get("/")
            request.user = self.superuser

            readonly_fields = self.admin.get_readonly_fields(request)

            expected_fields = []

            self.assertEqual(readonly_fields, expected_fields)


class TestVerifiedByStaffAdmin(TestCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.site = AdminSite()
        cls.superuser = create_superuser()
        cls.omb_analyst = create_omb_analyst_user()
        cls.admin = VerifiedByStaffAdmin(model=VerifiedByStaff, admin_site=cls.site)
        cls.factory = RequestFactory()
        cls.test_helper = GenericTestHelper(admin=cls.admin)

    def setUp(self):
        super().setUp()
        self.client = Client(HTTP_HOST="localhost:8080")

    def tearDown(self):
        super().tearDown()
        VerifiedByStaff.objects.all().delete()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        User.objects.all().delete()

    @less_console_noise_decorator
    def test_omb_analyst_view(self):
        """Ensure OMB analysts cannot view verified by staff list."""
        self.client.force_login(self.omb_analyst)
        response = self.client.get(reverse("admin:registrar_verifiedbystaff_changelist"))
        self.assertEqual(response.status_code, 403)

    @less_console_noise_decorator
    def test_has_model_description(self):
        """Tests if this model has a model description on the table view"""
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin:registrar_verifiedbystaff_changelist"))
        # Make sure that the page is loaded correctly
        self.assertEqual(response.status_code, 200)
        # Test for a description snippet
        self.assertContains(
            response, "This table contains users who have been allowed to bypass " "identity proofing through Login.gov"
        )
        self.assertContains(response, "Show more")

    @less_console_noise_decorator
    def test_helper_text(self):
        """
        Tests for the correct helper text on this page
        """
        vip_instance, _ = VerifiedByStaff.objects.get_or_create(email="test@example.com", notes="Test Notes")

        self.client.force_login(self.superuser)
        response = self.client.get(
            "/admin/registrar/verifiedbystaff/{}/change/".format(vip_instance.pk),
            follow=True,
        )

        # Make sure the page loaded
        self.assertEqual(response.status_code, 200)

        # These should exist in the response
        expected_values = [
            ("requestor", "Person who verified this user"),
        ]
        self.test_helper.assert_response_contains_distinct_values(response, expected_values)

    def test_save_model_sets_user_field(self):
        with less_console_noise():
            self.client.force_login(self.superuser)

            # Create an instance of the admin class
            admin_instance = VerifiedByStaffAdmin(model=VerifiedByStaff, admin_site=None)

            # Create a VerifiedByStaff instance
            vip_instance = VerifiedByStaff(email="test@example.com", notes="Test Notes")

            # Create a request object
            request = self.factory.post("/admin/yourapp/VerifiedByStaff/add/")
            request.user = self.superuser

            # Call the save_model method
            admin_instance.save_model(request, vip_instance, None, None)

            # Check that the user field is set to the request.user
            self.assertEqual(vip_instance.requestor, self.superuser)


class TestWebsiteAdmin(TestCase):
    def setUp(self):
        super().setUp()
        self.site = AdminSite()
        self.superuser = create_superuser()
        self.omb_analyst = create_omb_analyst_user()
        self.admin = WebsiteAdmin(model=Website, admin_site=self.site)
        self.factory = RequestFactory()
        self.client = Client(HTTP_HOST="localhost:8080")
        self.test_helper = GenericTestHelper(admin=self.admin)

    def tearDown(self):
        super().tearDown()
        Website.objects.all().delete()
        User.objects.all().delete()

    @less_console_noise_decorator
    def test_omb_analyst_view(self):
        """Ensure OMB analysts cannot view website list."""
        self.client.force_login(self.omb_analyst)
        response = self.client.get(reverse("admin:registrar_website_changelist"))
        self.assertEqual(response.status_code, 403)

    @less_console_noise_decorator
    def test_has_model_description(self):
        """Tests if this model has a model description on the table view"""
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin:registrar_website_changelist"))
        # Make sure that the page is loaded correctly
        self.assertEqual(response.status_code, 200)

        # Test for a description snippet
        self.assertContains(response, "This table lists all the “current websites” and “alternative domains”")
        self.assertContains(response, "Show more")


class TestDraftDomainAdmin(TestCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.site = AdminSite()
        cls.superuser = create_superuser()
        cls.omb_analyst = create_omb_analyst_user()
        cls.admin = DraftDomainAdmin(model=DraftDomain, admin_site=cls.site)
        cls.factory = RequestFactory()
        cls.test_helper = GenericTestHelper(admin=cls.admin)

    def setUp(self):
        super().setUp()
        self.client = Client(HTTP_HOST="localhost:8080")

    def tearDown(self):
        super().tearDown()
        DraftDomain.objects.all().delete()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        User.objects.all().delete()

    @less_console_noise_decorator
    def test_omb_analyst_view(self):
        """Ensure OMB analysts cannot view draft domain list."""
        self.client.force_login(self.omb_analyst)
        response = self.client.get(reverse("admin:registrar_draftdomain_changelist"))
        self.assertEqual(response.status_code, 403)

    @less_console_noise_decorator
    def test_has_model_description(self):
        """Tests if this model has a model description on the table view"""
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin:registrar_draftdomain_changelist"))
        # Make sure that the page is loaded correctly
        self.assertEqual(response.status_code, 200)

        # Test for a description snippet
        self.assertContains(
            response, "This table represents all “requested domains” that have been saved within a domain"
        )
        self.assertContains(response, "Show more")


class TestFederalAgencyAdmin(TestCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.site = AdminSite()
        cls.superuser = create_superuser()
        cls.staffuser = create_user()
        cls.omb_analyst = create_omb_analyst_user()
        cls.non_feb_agency = FederalAgency.objects.create(
            agency="Fake judicial agency", federal_type=BranchChoices.JUDICIAL
        )
        cls.feb_agency = FederalAgency.objects.create(
            agency="Fake executive agency", federal_type=BranchChoices.EXECUTIVE
        )
        cls.admin = FederalAgencyAdmin(model=FederalAgency, admin_site=cls.site)
        cls.factory = RequestFactory()
        cls.test_helper = GenericTestHelper(admin=cls.admin)

    def setUp(self):
        self.client = Client(HTTP_HOST="localhost:8080")

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        User.objects.all().delete()

    @less_console_noise_decorator
    def test_analyst_view(self):
        """Ensure regular analysts can view federal agencies."""
        self.client.force_login(self.staffuser)
        response = self.client.get(reverse("admin:registrar_federalagency_changelist"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.non_feb_agency.agency)
        self.assertContains(response, self.feb_agency.agency)

    @less_console_noise_decorator
    def test_omb_analyst_view(self):
        """Ensure OMB analysts can view FEB agencies but not other branches."""
        self.client.force_login(self.omb_analyst)
        response = self.client.get(reverse("admin:registrar_federalagency_changelist"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, self.non_feb_agency.agency)
        self.assertContains(response, self.feb_agency.agency)

    @less_console_noise_decorator
    def test_superuser_view(self):
        """Ensure superusers can view domain invitations."""
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin:registrar_federalagency_changelist"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.non_feb_agency.agency)
        self.assertContains(response, self.feb_agency.agency)

    @less_console_noise_decorator
    def test_analyst_change(self):
        """Ensure regular analysts can view/edit federal agencies list."""
        self.client.force_login(self.staffuser)
        response = self.client.get(reverse("admin:registrar_federalagency_change", args=[self.non_feb_agency.id]))
        self.assertEqual(response.status_code, 200)
        response = self.client.get(reverse("admin:registrar_federalagency_change", args=[self.feb_agency.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.feb_agency.agency)
        # test whether fields are readonly or editable
        self.assertContains(response, "id_agency")
        self.assertContains(response, "id_federal_type")
        self.assertContains(response, "id_acronym")
        self.assertContains(response, "id_is_fceb")
        self.assertNotContains(response, "closelink")
        self.assertContains(response, "Save")
        self.assertContains(response, "Delete")

    @less_console_noise_decorator
    def test_omb_analyst_change(self):
        """Ensure OMB analysts can change FEB agencies but not others."""
        self.client.force_login(self.omb_analyst)
        response = self.client.get(reverse("admin:registrar_federalagency_change", args=[self.non_feb_agency.id]))
        self.assertEqual(response.status_code, 302)
        response = self.client.get(reverse("admin:registrar_federalagency_change", args=[self.feb_agency.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.feb_agency.agency)
        # test whether fields are readonly or editable
        self.assertNotContains(response, "id_agency")
        self.assertNotContains(response, "id_federal_type")
        self.assertNotContains(response, "id_acronym")
        self.assertNotContains(response, "id_is_fceb")
        self.assertContains(response, "closelink")
        self.assertNotContains(response, "Save")
        self.assertNotContains(response, "Delete")

    @less_console_noise_decorator
    def test_superuser_change(self):
        """Ensure superusers can change all federal agencies."""
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin:registrar_federalagency_change", args=[self.non_feb_agency.id]))
        self.assertEqual(response.status_code, 200)
        response = self.client.get(reverse("admin:registrar_federalagency_change", args=[self.feb_agency.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.feb_agency.agency)
        # test whether fields are readonly or editable
        self.assertContains(response, "id_agency")
        self.assertContains(response, "id_federal_type")
        self.assertContains(response, "id_acronym")
        self.assertContains(response, "id_is_fceb")
        self.assertNotContains(response, "closelink")
        self.assertContains(response, "Save")
        self.assertContains(response, "Delete")

    @less_console_noise_decorator
    def test_omb_analyst_filter_feb_agencies(self):
        """Ensure OMB analysts can apply filters and only federal agencies show."""
        self.client.force_login(self.omb_analyst)
        # in setup, created two agencies: Fake judicial agency and Fake executive agency
        # only executive agency should show up with the search for 'fake'
        response = self.client.get(
            reverse("admin:registrar_federalagency_changelist"),
            data={"q": "fake"},
        )
        self.assertNotContains(response, self.non_feb_agency.agency)
        self.assertContains(response, self.feb_agency.agency)

    @less_console_noise_decorator
    def test_has_model_description(self):
        """Tests if this model has a model description on the table view"""
        self.client.force_login(self.superuser)
        response = self.client.get(
            "/admin/registrar/federalagency/",
            follow=True,
        )

        # Make sure that the page is loaded correctly
        self.assertEqual(response.status_code, 200)

        # Test for a description snippet
        self.assertContains(response, "If a federal agency name is incorrect")
        self.assertContains(response, "Show more")


class TestPublicContactAdmin(TestCase):
    def setUp(self):
        super().setUp()
        self.site = AdminSite()
        self.superuser = create_superuser()
        self.omb_analyst = create_omb_analyst_user()
        self.admin = PublicContactAdmin(model=PublicContact, admin_site=self.site)
        self.factory = RequestFactory()
        self.client = Client(HTTP_HOST="localhost:8080")
        self.test_helper = GenericTestHelper(admin=self.admin)

    def tearDown(self):
        super().tearDown()
        PublicContact.objects.all().delete()
        User.objects.all().delete()

    @less_console_noise_decorator
    def test_omb_analyst_view(self):
        """Ensure OMB analysts cannot view public contact list."""
        self.client.force_login(self.omb_analyst)
        response = self.client.get(reverse("admin:registrar_publiccontact_changelist"))
        self.assertEqual(response.status_code, 403)

    @less_console_noise_decorator
    def test_has_model_description(self):
        """Tests if this model has a model description on the table view"""
        self.client.force_login(user=self.superuser)
        response = self.client.get(reverse("admin:registrar_publiccontact_changelist"))
        # Make sure that the page is loaded correctly
        self.assertEqual(response.status_code, 200)

        # Test for a description snippet
        self.assertContains(response, "Public contacts represent the three registry contact types")
        self.assertContains(response, "Show more")


class TestTransitionDomainAdmin(TestCase):
    def setUp(self):
        super().setUp()
        self.site = AdminSite()
        self.superuser = create_superuser()
        self.omb_analyst = create_omb_analyst_user()
        self.admin = TransitionDomainAdmin(model=TransitionDomain, admin_site=self.site)
        self.factory = RequestFactory()
        self.client = Client(HTTP_HOST="localhost:8080")
        self.test_helper = GenericTestHelper(admin=self.admin)

    def tearDown(self):
        super().tearDown()
        PublicContact.objects.all().delete()
        User.objects.all().delete()

    @less_console_noise_decorator
    def test_omb_analyst_view(self):
        """Ensure OMB analysts cannot view transition domain list."""
        self.client.force_login(self.omb_analyst)
        response = self.client.get(reverse("admin:registrar_transitiondomain_changelist"))
        self.assertEqual(response.status_code, 403)

    @less_console_noise_decorator
    def test_has_model_description(self):
        """Tests if this model has a model description on the table view"""
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin:registrar_transitiondomain_changelist"))
        # Make sure that the page is loaded correctly
        self.assertEqual(response.status_code, 200)

        # Test for a description snippet
        self.assertContains(response, "This table represents the domains that were transitioned from the old registry")
        self.assertContains(response, "Show more")


class TestUserGroupAdmin(TestCase):
    def setUp(self):
        super().setUp()
        self.site = AdminSite()
        self.superuser = create_superuser()
        self.omb_analyst = create_omb_analyst_user()
        self.admin = UserGroupAdmin(model=UserGroup, admin_site=self.site)
        self.factory = RequestFactory()
        self.client = Client(HTTP_HOST="localhost:8080")
        self.test_helper = GenericTestHelper(admin=self.admin)

    def tearDown(self):
        super().tearDown()
        User.objects.all().delete()

    @less_console_noise_decorator
    def test_omb_analyst_view(self):
        """Ensure OMB analysts cannot view user group list."""
        self.client.force_login(self.omb_analyst)
        response = self.client.get(reverse("admin:registrar_usergroup_changelist"))
        self.assertEqual(response.status_code, 403)

    @less_console_noise_decorator
    def test_has_model_description(self):
        """Tests if this model has a model description on the table view"""
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin:registrar_usergroup_changelist"))
        # Make sure that the page is loaded correctly
        self.assertEqual(response.status_code, 200)

        # Test for a description snippet
        self.assertContains(
            response, "Groups are a way to bundle admin permissions so they can be easily assigned to multiple users."
        )
        self.assertContains(response, "Show more")


class TestTribalPortfolioAdminForm(TestCase):

    @less_console_noise_decorator
    def test_select_federal_tribe(self):
        portfolio = Portfolio.objects.create(requester=create_user(), organization_name="Previous organization name")
        tribe = FederalTribe.objects.create(
            tribe_full_name="The Slim Tribe",
            address_line1="123 Main St",
            address_line2="",
            city="Test",
            state_territory="FL",
            zipcode="33776",
        )

        # admin.py does this with the fieldset, we do it here manually
        form_class = modelform_factory(
            Portfolio,
            form=TribalPortfolioAdminForm,
            fields=[
                "organization_type",
                "tribe",
                "organization_name",
                "address_line1",
                "address_line2",
                "city",
                "state_territory",
                "zipcode",
                "urbanization",
            ],
        )
        form = form_class(
            instance=portfolio,
            data={
                "organization_type": "tribal",
                "tribe": f"federal:{tribe.pk}",
                "organization_name": "Previous organization name",
            },
        )

        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        portfolio.refresh_from_db()

        self.assertEqual(portfolio.federal_tribe, tribe)
        self.assertIsNone(portfolio.state_tribe)
        self.assertEqual(portfolio.organization_name, "The Slim Tribe")
        self.assertEqual(portfolio.address_line1, "123 Main St")
        self.assertIsNone(portfolio.address_line2)
        self.assertEqual(portfolio.city, "Test")
        self.assertEqual(portfolio.state_territory, "FL")
        self.assertEqual(portfolio.zipcode, "33776")
        self.assertEqual(form.tribe_recognition_label, "Federally recognized tribe")
        self.assertEqual(form.tribe_recognition_value, "Yes")

    @less_console_noise_decorator
    def test_select_state_tribe(self):
        portfolio = Portfolio.objects.create(requester=create_user(), organization_name="Previous organization name")
        tribe = StateTribe.objects.create(
            tribe_name="The Shady Tribe",
            address_line1="123 Main St",
            city="Other Test",
            state_territory="CA",
            zipcode="94102",
        )

        # admin.py does this with the fieldset, we do it here manually
        form_class = modelform_factory(
            Portfolio,
            form=TribalPortfolioAdminForm,
            fields=[
                "organization_type",
                "tribe",
                "organization_name",
                "address_line1",
                "address_line2",
                "city",
                "state_territory",
                "zipcode",
                "urbanization",
            ],
        )
        form = form_class(
            instance=portfolio,
            data={
                "organization_type": "tribal",
                "tribe": f"state:{tribe.pk}",
                "organization_name": "Previous organization name",
            },
        )

        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        portfolio.refresh_from_db()

        self.assertEqual(portfolio.state_tribe, tribe)
        self.assertIsNone(portfolio.federal_tribe)
        self.assertEqual(portfolio.organization_name, "The Shady Tribe")
        self.assertEqual(portfolio.address_line1, "123 Main St")
        self.assertIsNone(portfolio.address_line2)
        self.assertEqual(portfolio.city, "Other Test")
        self.assertEqual(portfolio.state_territory, "CA")
        self.assertEqual(portfolio.zipcode, "94102")
        self.assertEqual(form.tribe_recognition_label, "State recognized tribe")
        self.assertEqual(form.tribe_recognition_value, "Yes")


class TestPortfolioAdmin(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.site = AdminSite()
        cls.superuser = create_superuser()
        cls.staffuser = create_user()
        cls.omb_analyst = create_omb_analyst_user()
        cls.admin = PortfolioAdmin(model=Portfolio, admin_site=cls.site)
        cls.factory = RequestFactory()

    def setUp(self):
        self.client = Client(HTTP_HOST="localhost:8080")
        self.portfolio = Portfolio.objects.create(organization_name="Test portfolio", requester=self.superuser)
        self.feb_agency = FederalAgency.objects.create(
            agency="Test FedExec Agency", federal_type=BranchChoices.EXECUTIVE
        )
        self.feb_portfolio = Portfolio.objects.create(
            organization_name="Test FEB portfolio",
            requester=self.superuser,
            federal_agency=self.feb_agency,
            organization_type=DomainRequest.OrganizationChoices.FEDERAL,
        )

    def tearDown(self):
        Suborganization.objects.all().delete()
        DomainInformation.objects.all().delete()
        DomainRequest.objects.all().delete()
        Domain.objects.all().delete()
        Portfolio.objects.all().delete()
        self.feb_agency.delete()
        User.objects.all().delete()

    @less_console_noise_decorator
    def test_analyst_view(self):
        """Ensure regular analysts can view portfolios."""
        self.client.force_login(self.staffuser)
        response = self.client.get(reverse("admin:registrar_portfolio_changelist"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.portfolio.organization_name)
        self.assertContains(response, self.feb_portfolio.organization_name)

    @less_console_noise_decorator
    def test_omb_analyst_view(self):
        """Ensure OMB analysts can view FEB portfolios but not others."""
        self.client.force_login(self.omb_analyst)
        response = self.client.get(reverse("admin:registrar_portfolio_changelist"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, self.portfolio.organization_name)
        self.assertContains(response, self.feb_portfolio.organization_name)

    @less_console_noise_decorator
    def test_superuser_view(self):
        """Ensure superusers can view portfolios."""
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin:registrar_portfolio_changelist"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.portfolio.organization_name)
        self.assertContains(response, self.feb_portfolio.organization_name)

    @less_console_noise_decorator
    def test_analyst_change(self):
        """Ensure regular analysts can view/edit portfolios."""
        self.client.force_login(self.staffuser)
        response = self.client.get(reverse("admin:registrar_portfolio_change", args=[self.portfolio.id]))
        self.assertEqual(response.status_code, 200)
        response = self.client.get(reverse("admin:registrar_portfolio_change", args=[self.feb_portfolio.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.feb_portfolio.organization_name)
        # test whether fields are readonly or editable
        self.assertContains(response, "id_organization_name")
        self.assertContains(response, "id_notes")
        self.assertContains(response, "id_organization_type")
        self.assertContains(response, "id_state_territory")
        self.assertContains(response, "id_address_line1")
        self.assertContains(response, "id_address_line2")
        self.assertContains(response, "id_city")
        self.assertContains(response, "id_zipcode")
        self.assertContains(response, "id_urbanization")
        self.assertNotContains(response, "closelink")
        self.assertContains(response, "Save")
        self.assertContains(response, "Delete")

    @less_console_noise_decorator
    def test_omb_analyst_change(self):
        """Ensure OMB analysts can change FEB portfolios but not others."""
        self.client.force_login(self.omb_analyst)
        response = self.client.get(reverse("admin:registrar_portfolio_change", args=[self.portfolio.id]))
        self.assertEqual(response.status_code, 302)
        response = self.client.get(reverse("admin:registrar_portfolio_change", args=[self.feb_portfolio.id]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.feb_portfolio.organization_name)
        # test whether fields are readonly or editable
        self.assertNotContains(response, "id_organization_name")
        self.assertNotContains(response, "id_notes")
        self.assertNotContains(response, "id_organization_type")
        self.assertNotContains(response, "id_state_territory")
        self.assertNotContains(response, "id_address_line1")
        self.assertNotContains(response, "id_address_line2")
        self.assertNotContains(response, "id_city")
        self.assertNotContains(response, "id_zipcode")
        self.assertNotContains(response, "id_urbanization")
        self.assertContains(response, "closelink")
        self.assertNotContains(response, "Save")
        self.assertNotContains(response, "Delete")

    @less_console_noise_decorator
    def test_superuser_change(self):
        """Ensure superusers can change all portfolios."""
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin:registrar_portfolio_change", args=[self.portfolio.id]))
        self.assertEqual(response.status_code, 200)
        response = self.client.get(reverse("admin:registrar_portfolio_change", args=[self.feb_portfolio.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.feb_portfolio.organization_name)
        # test whether fields are readonly or editable
        self.assertContains(response, "id_organization_name")
        self.assertContains(response, "id_notes")
        self.assertContains(response, "id_organization_type")
        self.assertContains(response, "id_state_territory")
        self.assertContains(response, "id_address_line1")
        self.assertContains(response, "id_address_line2")
        self.assertContains(response, "id_city")
        self.assertContains(response, "id_zipcode")
        self.assertContains(response, "id_urbanization")
        self.assertNotContains(response, "closelink")
        self.assertContains(response, "Save")
        self.assertContains(response, "Delete")

    @override_flag("is_embd_tribal", active=True)
    @less_console_noise_decorator
    def test_tribal_portfolio_change(self):
        """Verify the saved tribe, recognition, and edit/view controls in portfolio admin."""
        tribe = FederalTribe.objects.create(tribe_full_name="The Slim Tribe")
        self.portfolio.organization_type = Portfolio.OrganizationChoices.TRIBAL
        self.portfolio.federal_tribe = tribe
        self.portfolio.save()

        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin:registrar_portfolio_change", args=[self.portfolio.id]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, tribe.tribe_full_name)
        self.assertContains(response, "id_tribe")
        self.assertContains(response, "change_id_tribe_federal")
        self.assertContains(response, "view_id_tribe_federal")
        self.assertContains(response, "Federally recognized tribe")

    @override_flag("is_embd_tribal", active=False)
    @less_console_noise_decorator
    def test_tribal_portfolio_change_flag_off(self):
        """Keep the normal portfolio fields when the tribal flag is off."""
        self.portfolio.organization_type = Portfolio.OrganizationChoices.TRIBAL
        self.portfolio.save()

        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin:registrar_portfolio_change", args=[self.portfolio.id]))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "id_tribe")
        self.assertNotContains(response, "field-tribe_recognition")
        self.assertContains(response, "id_organization_name")

    @less_console_noise_decorator
    def test_omb_analyst_filter_feb_portfolios(self):
        """Ensure OMB analysts can apply filters and only feb portfolios show."""
        self.client.force_login(self.omb_analyst)
        # in setup, created two portfolios: Test portfolio and Test FEB portfolio
        # only executive portfolio should show up with the search for 'portfolio'
        response = self.client.get(
            reverse("admin:registrar_portfolio_changelist"),
            data={"q": "test"},
        )
        self.assertNotContains(response, self.portfolio.organization_name)
        self.assertContains(response, self.feb_portfolio.organization_name)

    @less_console_noise_decorator
    def test_created_on_display(self):
        """Tests the custom created on which is a reskin of the created_at field"""
        created_on = self.admin.created_on(self.portfolio)
        expected_date = self.portfolio.created_at.strftime("%b %d, %Y")
        self.assertEqual(created_on, expected_date)

    @less_console_noise_decorator
    def test_suborganizations_display(self):
        """Tests the custom suborg field which displays all related suborgs"""
        Suborganization.objects.create(name="Sub2", portfolio=self.portfolio)
        Suborganization.objects.create(name="Sub1", portfolio=self.portfolio)
        Suborganization.objects.create(name="Sub5", portfolio=self.portfolio)
        Suborganization.objects.create(name="Sub3", portfolio=self.portfolio)
        Suborganization.objects.create(name="Sub4", portfolio=self.portfolio)

        suborganizations = self.admin.suborganizations(self.portfolio)
        self.assertIn("Sub1", suborganizations)
        self.assertIn("Sub2", suborganizations)
        self.assertIn('<ul class="add-list-reset">', suborganizations)

        # Ensuring alphabetical display of Suborgs
        soup = BeautifulSoup(suborganizations, "html.parser")
        suborg_names = [li.text for li in soup.find_all("li")]
        self.assertEqual(suborg_names, ["Sub1", "Sub2", "Sub3", "Sub4", "Sub5"])

    def test_cannot_have_dup_suborganizations_with_same_portfolio(self):
        portfolio = Portfolio.objects.create(organization_name="Test portfolio too", requester=self.superuser)
        Suborganization.objects.create(name="Sub1", portfolio=portfolio)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Suborganization.objects.create(name="Sub1", portfolio=portfolio)

    def test_can_have_dup_suborganizations_with_diff_portfolio(self):
        portfolio = Portfolio.objects.create(organization_name="Test portfolio too", requester=self.superuser)
        Suborganization.objects.create(name="Sub1", portfolio=portfolio)
        Suborganization.objects.create(name="Sub1", portfolio=self.portfolio)
        num_of_subs = Suborganization.objects.filter(name="Sub1").count()
        self.assertEqual(num_of_subs, 2)

    @less_console_noise_decorator
    def test_domains_display(self):
        """Tests the custom domains field which displays all related domains"""
        request_1 = completed_domain_request(
            name="request1.gov", portfolio=self.portfolio, status=DomainRequest.DomainRequestStatus.IN_REVIEW
        )
        request_2 = completed_domain_request(
            name="request2.gov", portfolio=self.portfolio, status=DomainRequest.DomainRequestStatus.IN_REVIEW
        )

        # Create some domain objects
        request_1.approve()
        request_2.approve()

        domain_1 = DomainInformation.objects.get(domain_request=request_1).domain
        domain_1.name = "domain1.gov"
        domain_1.save()
        domain_2 = DomainInformation.objects.get(domain_request=request_2).domain
        domain_2.name = "domain2.gov"
        domain_2.save()

        domains = self.admin.domains(self.portfolio)
        self.assertIn("2 domains", domains)

    @less_console_noise_decorator
    def test_domain_requests_display(self):
        """Tests the custom domains requests field which displays all related requests"""
        completed_domain_request(name="request1.gov", portfolio=self.portfolio)
        completed_domain_request(name="request2.gov", portfolio=self.portfolio)

        domain_requests = self.admin.domain_requests(self.portfolio)
        self.assertIn("2 domain requests", domain_requests)

    @less_console_noise_decorator
    def test_portfolio_members_display(self):
        """Tests the custom portfolio members field, admin and member sections"""
        admin_user_1 = User.objects.create(
            username="testuser1",
            first_name="Gerald",
            last_name="Meoward",
            title="Captain",
            email="meaoward@gov.gov",
        )

        UserPortfolioPermission.objects.all().create(
            user=admin_user_1, portfolio=self.portfolio, roles=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN]
        )

        admin_user_2 = User.objects.create(
            username="testuser2",
            first_name="Arnold",
            last_name="Poopy",
            title="Major",
            email="poopy@gov.gov",
        )

        UserPortfolioPermission.objects.all().create(
            user=admin_user_2, portfolio=self.portfolio, roles=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN]
        )

        admin_user_3 = User.objects.create(
            username="testuser3",
            first_name="Mad",
            last_name="Max",
            title="Road warrior",
            email="madmax@gov.gov",
        )

        UserPortfolioPermission.objects.all().create(
            user=admin_user_3, portfolio=self.portfolio, roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER]
        )

        admin_user_4 = User.objects.create(
            username="testuser4",
            first_name="Agent",
            last_name="Smith",
            title="Program",
            email="thematrix@gov.gov",
        )

        user_portfolo_perm_4 = UserPortfolioPermission.objects.all().create(
            user=admin_user_4,
            portfolio=self.portfolio,
            additional_permissions=[
                UserPortfolioPermissionChoices.VIEW_PORTFOLIO,
                UserPortfolioPermissionChoices.EDIT_REQUESTS,
            ],
        )

        admin_url = (
            reverse("admin:registrar_userportfoliopermission_changelist")
            + f"?portfolio={self.portfolio.id}&member_type={UserPortfolioPermissionAdmin.MEMBER_TYPE_ADMIN}"
        )
        member_url = (
            reverse("admin:registrar_userportfoliopermission_changelist")
            + f"?portfolio={self.portfolio.id}&member_type={UserPortfolioPermissionAdmin.MEMBER_TYPE_BASIC}"
        )
        user4_portfolio_perm_url = reverse(
            "admin:registrar_userportfoliopermission_change", args=[user_portfolo_perm_4.id]
        )

        self.client.force_login(self.staffuser)
        portfolio_change_form = self.client.get(reverse("admin:registrar_portfolio_change", args=[self.portfolio.id]))

        # members with edit requests should have a asterisk to indicate that
        self.assertContains(portfolio_change_form, f"<a href={user4_portfolio_perm_url}>Agent Smith</a>")
        self.assertContains(portfolio_change_form, "*", count=2)

        # copy all button appears on page
        self.assertContains(portfolio_change_form, "Copy all", count=2)

        self.assertContains(portfolio_change_form, f'<a href="{admin_url}">2 admins</a>')
        self.assertContains(portfolio_change_form, f'<a href="{member_url}">2 basic members</a>')

    @less_console_noise_decorator
    def test_senior_official_readonly_for_federal_org(self):
        """Test that senior_official field is readonly for federal organizations"""
        request = self.factory.get("/")
        request.user = self.superuser

        # Create a federal portfolio
        portfolio = Portfolio.objects.create(
            organization_name="Test Federal Org",
            organization_type=DomainRequest.OrganizationChoices.FEDERAL,
            requester=self.superuser,
        )

        readonly_fields = self.admin.get_readonly_fields(request, portfolio)
        self.assertIn("senior_official", readonly_fields)

        # Change to non-federal org
        portfolio.organization_type = DomainRequest.OrganizationChoices.CITY
        readonly_fields = self.admin.get_readonly_fields(request, portfolio)
        self.assertNotIn("senior_official", readonly_fields)

    @less_console_noise_decorator
    def test_senior_official_auto_assignment(self):
        """Test automatic senior official assignment based on organization type and federal agency"""
        request = self.factory.get("/")
        request.user = self.superuser

        # Create a federal agency with a senior official
        federal_agency = FederalAgency.objects.create(agency="Test Agency")
        senior_official = SeniorOfficial.objects.create(
            first_name="Test",
            last_name="Official",
            title="Some guy",
            email="test@example.gov",
            federal_agency=federal_agency,
        )

        # Create a federal portfolio
        portfolio = Portfolio.objects.create(
            organization_name="Test Federal Org",
            organization_type=DomainRequest.OrganizationChoices.FEDERAL,
            requester=self.superuser,
        )

        # Test that the federal org gets senior official from agency when federal
        portfolio.federal_agency = federal_agency
        self.admin.save_model(request, portfolio, form=None, change=False)
        self.assertEqual(portfolio.senior_official, senior_official)

        # Test non-federal org clears senior official when not city
        portfolio.organization_type = DomainRequest.OrganizationChoices.CITY
        self.admin.save_model(request, portfolio, form=None, change=True)
        self.assertIsNone(portfolio.senior_official)
        self.assertEqual(portfolio.federal_agency.agency, "Non-Federal Agency")

        # Cleanup
        senior_official.delete()
        federal_agency.delete()
        portfolio.delete()

    @less_console_noise_decorator
    def test_duplicate_portfolio(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Portfolio.objects.create(organization_name="Test portfolio", requester=self.superuser)


class TestTransferUser(WebTest):
    """User transfer custom admin page"""

    # csrf checks do not work well with WebTest.
    # We disable them here.
    csrf_checks = False

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.site = AdminSite()
        cls.superuser = create_superuser()
        cls.omb_analyst = create_omb_analyst_user()
        cls.admin = PortfolioAdmin(model=Portfolio, admin_site=cls.site)
        cls.factory = RequestFactory()

    def setUp(self):
        self.app.set_user(self.superuser)
        self.user1, _ = User.objects.get_or_create(
            username="madmax", first_name="Max", last_name="Rokatanski", title="Road warrior"
        )
        self.user2, _ = User.objects.get_or_create(
            username="furiosa", first_name="Furiosa", last_name="Jabassa", title="Imperator"
        )

    def tearDown(self):
        Suborganization.objects.all().delete()
        DomainInformation.objects.all().delete()
        DomainRequest.objects.all().delete()
        Domain.objects.all().delete()
        Portfolio.objects.all().delete()
        UserDomainRole.objects.all().delete()

    @less_console_noise_decorator
    def test_omb_analyst(self):
        """Ensure OMB analysts cannot view transfer_user."""
        self.client.force_login(self.omb_analyst)
        response = self.client.get(reverse("transfer_user", args=[self.user1.pk]))
        self.assertEqual(response.status_code, 403)

    @less_console_noise_decorator
    def test_transfer_user_shows_current_and_selected_user_information(self):
        """Assert we pull the current user info and display it on the transfer page"""
        completed_domain_request(user=self.user1, name="wasteland.gov")
        domain_request = completed_domain_request(
            user=self.user1, name="citadel.gov", status=DomainRequest.DomainRequestStatus.SUBMITTED
        )
        domain_request.status = DomainRequest.DomainRequestStatus.APPROVED
        domain_request.save()
        portfolio1 = Portfolio.objects.create(organization_name="Hotel California", requester=self.user2)
        UserPortfolioPermission.objects.create(
            user=self.user1, portfolio=portfolio1, roles=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN]
        )
        portfolio2 = Portfolio.objects.create(organization_name="Tokyo Hotel", requester=self.user2)
        UserPortfolioPermission.objects.create(
            user=self.user2, portfolio=portfolio2, roles=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN]
        )

        user_transfer_page = self.app.get(reverse("transfer_user", args=[self.user1.pk]))

        self.assertContains(user_transfer_page, "madmax")
        self.assertContains(user_transfer_page, "Max")
        self.assertContains(user_transfer_page, "Rokatanski")
        self.assertContains(user_transfer_page, "Road warrior")
        self.assertContains(user_transfer_page, "wasteland.gov")
        self.assertContains(user_transfer_page, "citadel.gov")
        self.assertContains(user_transfer_page, "Hotel California")

        select_form = user_transfer_page.forms[0]
        select_form["selected_user"] = str(self.user2.id)
        preview_result = select_form.submit()

        self.assertContains(preview_result, "furiosa")
        self.assertContains(preview_result, "Furiosa")
        self.assertContains(preview_result, "Jabassa")
        self.assertContains(preview_result, "Imperator")
        self.assertContains(preview_result, "Tokyo Hotel")

    @less_console_noise_decorator
    def test_transfer_user_transfers_user_portfolio_roles(self):
        """Assert that a portfolio user role gets transferred"""
        portfolio = Portfolio.objects.create(organization_name="Hotel California", requester=self.user2)
        user_portfolio_permission = UserPortfolioPermission.objects.create(
            user=self.user2, portfolio=portfolio, roles=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN]
        )

        user_transfer_page = self.app.get(reverse("transfer_user", args=[self.user1.pk]))

        submit_form = user_transfer_page.forms[1]
        submit_form["selected_user"] = self.user2.pk
        submit_form.submit()

        user_portfolio_permission.refresh_from_db()

        self.assertEqual(user_portfolio_permission.user, self.user1)

    @less_console_noise_decorator
    def test_transfer_user_transfers_user_portfolio_roles_no_error_when_duplicates(self):
        """Assert that duplicate portfolio user roles do not throw errors"""
        portfolio1 = Portfolio.objects.create(organization_name="Hotel California", requester=self.user2)
        UserPortfolioPermission.objects.create(
            user=self.user1, portfolio=portfolio1, roles=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN]
        )
        UserPortfolioPermission.objects.create(
            user=self.user2, portfolio=portfolio1, roles=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN]
        )

        with patch.object(messages, "error"):
            user_transfer_page = self.app.get(reverse("transfer_user", args=[self.user1.pk]))

            submit_form = user_transfer_page.forms[1]
            submit_form["selected_user"] = self.user2.pk
            submit_form.submit()

            # Verify portfolio permissions remain valid for the original user
            self.assertTrue(
                UserPortfolioPermission.objects.filter(
                    user=self.user1, portfolio=portfolio1, roles=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN]
                ).exists()
            )

            messages.error.assert_not_called()

    @less_console_noise_decorator
    def test_transfer_user_transfers_domain_request_requester_and_investigator(self):
        """Assert that domain request fields get transferred"""
        domain_request = completed_domain_request(user=self.user2, name="wasteland.gov", investigator=self.user2)

        self.assertEqual(domain_request.requester, self.user2)
        self.assertEqual(domain_request.investigator, self.user2)

        user_transfer_page = self.app.get(reverse("transfer_user", args=[self.user1.pk]))
        submit_form = user_transfer_page.forms[1]
        submit_form["selected_user"] = self.user2.pk
        submit_form.submit()
        domain_request.refresh_from_db()

        self.assertEqual(domain_request.requester, self.user1)
        self.assertEqual(domain_request.investigator, self.user1)

    @less_console_noise_decorator
    def test_transfer_user_transfers_domain_information_requester(self):
        """Assert that domain fields get transferred"""
        domain_information, _ = DomainInformation.objects.get_or_create(requester=self.user2)

        self.assertEqual(domain_information.requester, self.user2)

        user_transfer_page = self.app.get(reverse("transfer_user", args=[self.user1.pk]))
        submit_form = user_transfer_page.forms[1]
        submit_form["selected_user"] = self.user2.pk
        submit_form.submit()
        domain_information.refresh_from_db()

        self.assertEqual(domain_information.requester, self.user1)

    @less_console_noise_decorator
    def test_transfer_user_transfers_domain_role(self):
        """Assert that user domain role get transferred"""
        domain_1, _ = Domain.objects.get_or_create(name="chrome.gov", state=Domain.State.READY)
        domain_2, _ = Domain.objects.get_or_create(name="v8.gov", state=Domain.State.READY)
        user_domain_role1, _ = UserDomainRole.objects.get_or_create(
            user=self.user2, domain=domain_1, role=UserDomainRole.Roles.MANAGER
        )
        user_domain_role2, _ = UserDomainRole.objects.get_or_create(
            user=self.user2, domain=domain_2, role=UserDomainRole.Roles.MANAGER
        )

        user_transfer_page = self.app.get(reverse("transfer_user", args=[self.user1.pk]))
        submit_form = user_transfer_page.forms[1]
        submit_form["selected_user"] = self.user2.pk
        submit_form.submit()
        user_domain_role1.refresh_from_db()
        user_domain_role2.refresh_from_db()

        self.assertEqual(user_domain_role1.user, self.user1)
        self.assertEqual(user_domain_role2.user, self.user1)

    @less_console_noise_decorator
    def test_transfer_user_transfers_domain_role_no_error_when_duplicate(self):
        """Assert that duplicate user domain roles do not throw errors"""
        domain_1, _ = Domain.objects.get_or_create(name="chrome.gov", state=Domain.State.READY)
        domain_2, _ = Domain.objects.get_or_create(name="v8.gov", state=Domain.State.READY)
        UserDomainRole.objects.get_or_create(user=self.user1, domain=domain_1, role=UserDomainRole.Roles.MANAGER)
        UserDomainRole.objects.get_or_create(user=self.user2, domain=domain_1, role=UserDomainRole.Roles.MANAGER)
        UserDomainRole.objects.get_or_create(user=self.user2, domain=domain_2, role=UserDomainRole.Roles.MANAGER)

        with patch.object(messages, "error"):

            user_transfer_page = self.app.get(reverse("transfer_user", args=[self.user1.pk]))
            submit_form = user_transfer_page.forms[1]
            submit_form["selected_user"] = self.user2.pk
            submit_form.submit()

            self.assertTrue(
                UserDomainRole.objects.filter(
                    user=self.user1, domain=domain_1, role=UserDomainRole.Roles.MANAGER
                ).exists()
            )
            self.assertTrue(
                UserDomainRole.objects.filter(
                    user=self.user1, domain=domain_2, role=UserDomainRole.Roles.MANAGER
                ).exists()
            )

            messages.error.assert_not_called()

    @less_console_noise_decorator
    def test_transfer_user_transfers_verified_by_staff_requestor(self):
        """Assert that verified by staff requester gets transferred"""
        vip, _ = VerifiedByStaff.objects.get_or_create(requestor=self.user2, email="immortan.joe@citadel.com")

        user_transfer_page = self.app.get(reverse("transfer_user", args=[self.user1.pk]))
        submit_form = user_transfer_page.forms[1]
        submit_form["selected_user"] = self.user2.pk
        submit_form.submit()
        vip.refresh_from_db()

        self.assertEqual(vip.requestor, self.user1)

    @less_console_noise_decorator
    def test_transfer_user_deletes_old_user(self):
        """Assert that the slected user gets deleted"""
        user_transfer_page = self.app.get(reverse("transfer_user", args=[self.user1.pk]))
        submit_form = user_transfer_page.forms[1]
        submit_form["selected_user"] = self.user2.pk
        submit_form.submit()
        # Refresh user2 from the database and check if it still exists
        with self.assertRaises(User.DoesNotExist):
            self.user2.refresh_from_db()

    @less_console_noise_decorator
    def test_transfer_user_throws_transfer_and_delete_success_messages(self):
        """Test that success messages for data transfer and user deletion are displayed."""
        # Ensure the setup for VerifiedByStaff
        VerifiedByStaff.objects.get_or_create(requestor=self.user2, email="immortan.joe@citadel.com")

        # Access the transfer user page
        user_transfer_page = self.app.get(reverse("transfer_user", args=[self.user1.pk]))

        with patch("django.contrib.messages.success") as mock_success_message:

            # Fill the form with the selected user and submit
            submit_form = user_transfer_page.forms[1]
            submit_form["selected_user"] = self.user2.pk
            after_submit = submit_form.submit().follow()

            self.assertContains(after_submit, "<h1>Change user</h1>")

            mock_success_message.assert_any_call(
                ANY,
                (
                    "Data transferred successfully for the following objects: ['Changed requestor "
                    + "from Furiosa Jabassa  to Max Rokatanski  on immortan.joe@citadel.com']"
                ),
            )

            mock_success_message.assert_any_call(ANY, f"Deleted {self.user2} {self.user2.username}")

    @less_console_noise_decorator
    def test_transfer_user_throws_error_message(self):
        """Test that an error message is thrown if the transfer fails."""
        with patch(
            "registrar.views.TransferUserView.transfer_related_fields_and_log", side_effect=Exception("Simulated Error")
        ):
            with patch("django.contrib.messages.error") as mock_error:
                # Access the transfer user page
                user_transfer_page = self.app.get(reverse("transfer_user", args=[self.user1.pk]))

                # Fill the form with the selected user and submit
                submit_form = user_transfer_page.forms[1]
                submit_form["selected_user"] = self.user2.pk
                submit_form.submit().follow()

                # Assert that the error message was called with the correct argument
                mock_error.assert_called_once_with(ANY, "An error occurred during the transfer: Simulated Error")

    @less_console_noise_decorator
    def test_transfer_user_modal(self):
        """Assert modal on page"""
        user_transfer_page = self.app.get(reverse("transfer_user", args=[self.user1.pk]))
        self.assertContains(user_transfer_page, "This action cannot be undone.")


class TestDomainAdminState(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.superuser = create_superuser()

    def setUp(self):
        super().setUp()
        self.client = Client(HTTP_HOST="localhost:8080")
        self.client.force_login(user=self.superuser)

    def test_domain_state_remains_unknown_on_refresh(self):
        """
        Making sure we do NOT do a domain registry lookup or creation
        when we click into the domain in /admin
        """

        # 1. Create domain request
        domain_request = completed_domain_request(
            status=DomainRequest.DomainRequestStatus.IN_REVIEW, name="domain_stays_unknown.gov"
        )

        # 2. Approve the request + retrieve the domain
        domain_request.approve()
        domain_stays_unknown = domain_request.approved_domain

        # 3. Confirm it's UNKNOWN state after approval
        self.assertEqual(domain_stays_unknown.state, Domain.State.UNKNOWN)

        # 4. Go to the admin "change" page for this domain
        url = reverse("admin:registrar_domain_change", args=[domain_stays_unknown.pk])

        response = self.client.get(url)
        self.assertContains(response, "Unknown")

        # 5. Refresh and check that the state is still UNKNOWN
        response = self.client.get(url)
        self.assertContains(response, "Unknown")
        self.assertNotContains(response, "dns needed")


class TestSuborganizationAdmin(TestCase):

    def setUp(self):
        super().setUp()
        self.factory = RequestFactory()
        self.superuser = create_superuser()
        self.site = AdminSite()
        self.admin = SuborganizationAdmin(model=Suborganization, admin_site=self.site)

        self.portfolio = Portfolio.objects.create(organization_name="test portfolio", requester=self.superuser)

        self.sub_orgs = [
            Suborganization.objects.create(name="test_sub_org1", portfolio=self.portfolio),
            Suborganization.objects.create(name="test_sub_org2", portfolio=self.portfolio),
        ]

        domain_1 = Domain.objects.create(name="test_suborg.gov")
        domain_2 = Domain.objects.create(name="test_suborg2.gov")

        self.domain_infos = [
            DomainInformation.objects.create(domain=domain_1, requester=self.superuser),
            DomainInformation.objects.create(domain=domain_2, requester=self.superuser),
        ]

        draft_domain_1 = DraftDomain.objects.create(name="testdomainrequest1.gov")
        draft_domain_2 = DraftDomain.objects.create(name="testdomainrequest2.gov")

        self.domain_reqs = [
            DomainRequest.objects.create(
                requester=self.superuser,
                requested_domain=draft_domain_1,
                status=DomainRequest.DomainRequestStatus.SUBMITTED,
            ),
            DomainRequest.objects.create(
                requester=self.superuser,
                requested_domain=draft_domain_2,
                status=DomainRequest.DomainRequestStatus.SUBMITTED,
            ),
        ]

    def tearDown(self):
        LogEntry.objects.all().delete()

    def test_logs_delete_suborg_with_a_single_item(self):
        """
        Test deleting a suborg with a single domain request that has this suborg
        A log should be generated that indicates the domain request indicating the Suborg has been removed
        """
        request = self.factory.get("/")
        request.user = self.superuser
        self.domain_req = self.domain_reqs[1]

        self.domain_req.sub_organization = self.sub_orgs[0]
        self.domain_req.save()

        self.admin.delete_model(request, self.sub_orgs[0])

        self.domain_req.refresh_from_db()

        log = LogEntry.objects.filter(object_pk=str(self.domain_req.id)).first()

        self.assertEqual(log.changes, {"sub_organization": ["test_sub_org1", None]})
        self.assertEqual(self.domain_req.sub_organization, None)
        self.assertEqual(log.object_id, self.domain_req.id)
        self.assertEqual(log.object_repr, str(self.domain_req))

    def test_logs_delete_suborg_with_multiple_domains_and_domain_requests(self):
        """
        Test deleting a single suborg with multiple domains and domain requests
        A log should be generated for each domain and domain request indicating the Suborg has been removed
        """
        request = self.factory.get("/")
        request.user = self.superuser

        self.domain_reqs[0].sub_organization = self.sub_orgs[1]
        self.domain_reqs[1].sub_organization = self.sub_orgs[1]

        self.domain_reqs[0].save()
        self.domain_reqs[1].save()

        self.domain_infos[0].sub_organization = self.sub_orgs[1]
        self.domain_infos[1].sub_organization = self.sub_orgs[1]

        self.domain_infos[0].save()
        self.domain_infos[1].save()

        self.admin.delete_model(request, self.sub_orgs[1])

        # get fresh copy of domain_info and domains requests
        all_domain_and_domain_requests = list(DomainRequest.objects.all()) + list(DomainInformation.objects.all())

        for obj in all_domain_and_domain_requests:
            ct = ContentType.objects.get_for_model(obj)
            log = LogEntry.objects.filter(object_pk=str(obj.id), content_type=ct).first()
            self.assertEqual(log.changes, {"sub_organization": ["test_sub_org2", None]})
            self.assertEqual(obj.sub_organization, None)
            self.assertEqual(log.object_id, obj.id)
            self.assertEqual(log.object_repr, str(obj))

    def test_logs_delete_queryset_with_multiple_domains_and_domain_requests(self):
        """
        Test deleting via delete_queryset multiple suborgs with multiple domains and domain requests
        A log should be generated for each domain and domain request indicating the Suborg has been removed
        """
        request = self.factory.get("/")
        request.user = self.superuser

        self.domain_reqs[0].sub_organization = self.sub_orgs[0]
        self.domain_reqs[1].sub_organization = self.sub_orgs[1]

        self.domain_reqs[0].save()
        self.domain_reqs[1].save()

        self.domain_infos[0].sub_organization = self.sub_orgs[0]
        self.domain_infos[1].sub_organization = self.sub_orgs[1]

        self.domain_infos[0].save()
        self.domain_infos[1].save()

        queryset = Suborganization.objects.filter(id__in=[self.sub_orgs[0].id, self.sub_orgs[1].id])
        self.admin.delete_queryset(request, queryset)

        # get fresh copy of domain_info and domains requests
        all_domain_and_domain_requests = list(DomainRequest.objects.all()) + list(DomainInformation.objects.all())
        sub_org_1_log = {"sub_organization": ["test_sub_org2", None]}
        sub_org_2_log = {"sub_organization": ["test_sub_org1", None]}
        for obj in all_domain_and_domain_requests:
            ct = ContentType.objects.get_for_model(obj)
            log = LogEntry.objects.filter(object_pk=str(obj.id), content_type=ct).first()

            was_sub_org_deleted_log = log.changes == sub_org_1_log or log.changes == sub_org_2_log
            self.assertEqual(obj.sub_organization, None)
            self.assertEqual(was_sub_org_deleted_log, True)
            self.assertEqual(log.object_id, obj.id)
            self.assertEqual(log.object_repr, str(obj))


class TestAdminLogin(TestCase):
    """Test /admin/login/ unauthenticated users are redirected to
    Login.gov, staff go to the admin index, and non-staff see the admin login
    page showing who they are authenticated as."""

    def setUp(self):
        self.client = Client()
        self.superuser = create_superuser()

    def tearDown(self):
        User.objects.all().delete()

    def test_unauthenticated_redirects_to_login_gov(self):
        response = self.client.get("/admin/login/")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith("/openid/login"))

    def test_staff_redirects_to_admin_index(self):
        self.client.force_login(self.superuser)
        response = self.client.get("/admin/login/")
        self.assertRedirects(response, "/admin/")

    def test_non_staff_sees_their_user_id(self):
        user = create_test_user()
        self.client.force_login(user)
        response = self.client.get("/admin/login/")
        self.assertContains(response, user.get_username(), status_code=200)


class TestDnsRecordAdmin(TestCase):
    """DNS Records in /admin are read-only"""

    def setUp(self):
        super().setUp()
        self.admin = DnsRecordAdmin(model=DnsRecord, admin_site=AdminSite())
        self.request = RequestFactory().get("/admin/registrar/dnsrecord/")
        self.mx_record = DnsRecord(type=DNSRecordTypes.MX, name="example.gov", priority=10)
        self.a_record = DnsRecord(type=DNSRecordTypes.A, name="www")

    def test_all_displayed_fields_are_read_only_success(self):
        for record in (self.mx_record, self.a_record):
            fields = self.admin.get_fields(self.request, record)
            readonly = self.admin.get_readonly_fields(self.request, record)
            self.assertEqual(set(fields) - set(readonly), set())

    def test_mx_record_displays_priority_success(self):
        fields = self.admin.get_fields(self.request, self.mx_record)
        self.assertIn("priority", fields)

    def test_a_record_does_not_display_priority_success(self):
        fields = self.admin.get_fields(self.request, self.a_record)
        self.assertNotIn("priority", fields)
