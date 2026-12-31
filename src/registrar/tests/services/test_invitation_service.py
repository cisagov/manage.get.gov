from django.test import TestCase
from unittest.mock import patch
from waffle.testutils import override_flag

from registrar.models import (
    Domain,
    DomainInvitation,
    Portfolio,
    PortfolioInvitation,
    User,
    UserDomainRole,
    UserPortfolioPermission,
)
from registrar.services.invitation_service import (
    create_domain_role_or_invitation,
    create_portfolio_permission_or_invitation,
    invite_to_portfolio,
    invite_to_domain,
    invite_to_domains_bulk,
    get_pending_invitations,
    accept_portfolio_invitation,
    accept_domain_invitation,
    cancel_domain_invitation,
    cancel_portfolio_invitation,
    reactivate_domain_invitation,
    check_duplicate_domain_invitation,
    check_duplicate_portfolio_invitation,
)
from registrar.models.utility.portfolio_helper import UserPortfolioRoleChoices
from registrar.utility.email import EmailSendingError
from registrar.utility.errors import InvitationError


class TestInvitationService(TestCase):
    """Test suite for invitation service layer functions."""

    def setUp(self):
        """Set up test data."""
        self.user = User.objects.create(username="test_invitee", email="invitee@example.com")
        self.requestor = User.objects.create(username="test_requestor", email="requestor@example.com")
        self.portfolio = Portfolio.objects.create(
            requester=self.requestor,
            organization_name="Test Organization",
            organization_type="federal",
        )
        self.domain = Domain.objects.create(name="test.gov")

    @patch("registrar.services.invitation_service." "send_portfolio_invitation_email")
    @override_flag("user_portfolio_permission_invitations", active=True)
    def test_invite_to_portfolio_creates_permission(self, mock_send_email):
        """invite_to_portfolio creates a UserPortfolioPermission."""
        mock_send_email.return_value = True
        email = "invitee@example.com"
        roles = [UserPortfolioRoleChoices.ORGANIZATION_MEMBER]

        permission, admin_notifications_sent = invite_to_portfolio(
            email=email,
            portfolio=self.portfolio,
            requestor=self.requestor,
            roles=roles,
        )

        self.assertIsNotNone(permission)
        self.assertEqual(permission.email, email)
        self.assertEqual(permission.user, self.user)
        self.assertEqual(permission.portfolio, self.portfolio)
        self.assertEqual(permission.roles, roles)
        self.assertEqual(permission.status, UserPortfolioPermission.Status.ACCEPTED)
        self.assertEqual(permission.invited_by, self.requestor)
        self.assertTrue(admin_notifications_sent)
        mock_send_email.assert_called_once()

    @patch("registrar.services.invitation_service." "send_portfolio_invitation_email")
    @override_flag("user_portfolio_permission_invitations", active=False)
    def test_invite_to_portfolio_preserves_legacy_invitation_flow(self, mock_send_email):
        """invite_to_portfolio still creates legacy portfolio invitations when the flag is off."""
        mock_send_email.return_value = True

        invitation, portfolio_admin_notifications_sent = invite_to_portfolio(
            email=self.user.email,
            portfolio=self.portfolio,
            requestor=self.requestor,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER],
        )

        self.assertIsInstance(invitation, PortfolioInvitation)
        self.assertEqual(invitation.email, self.user.email)
        self.assertEqual(invitation.portfolio, self.portfolio)
        self.assertEqual(invitation.status, PortfolioInvitation.PortfolioInvitationStatus.RETRIEVED)
        self.assertTrue(portfolio_admin_notifications_sent)
        self.assertFalse(
            UserPortfolioPermission.objects.filter(portfolio=self.portfolio, email=self.user.email).exists()
        )
        mock_send_email.assert_called_once()

    @patch("registrar.services.invitation_service." "send_portfolio_invitation_email")
    def test_create_portfolio_permission_for_existing_user_without_email(self, mock_send_email):
        """create_portfolio_permission_or_invitation can add existing users without email."""
        roles = [UserPortfolioRoleChoices.ORGANIZATION_MEMBER]

        permission, admin_notifications_sent = create_portfolio_permission_or_invitation(
            email=self.user.email,
            portfolio=self.portfolio,
            requestor=self.requestor,
            roles=roles,
            send_email=False,
        )

        self.assertEqual(permission.user, self.user)
        self.assertEqual(permission.email, self.user.email)
        self.assertEqual(permission.status, UserPortfolioPermission.Status.ACCEPTED)
        self.assertIsNone(permission.invited_by)
        self.assertTrue(admin_notifications_sent)
        mock_send_email.assert_not_called()

    @patch("registrar.services.invitation_service." "send_portfolio_invitation_email")
    def test_create_portfolio_invitation_for_unknown_email_forces_email(self, mock_send_email):
        """create_portfolio_permission_or_invitation always sends email for unknown users."""
        mock_send_email.return_value = True
        email = "new-invitee@example.com"
        roles = [UserPortfolioRoleChoices.ORGANIZATION_ADMIN]

        permission, admin_notifications_sent = create_portfolio_permission_or_invitation(
            email=email,
            portfolio=self.portfolio,
            requestor=self.requestor,
            roles=roles,
            send_email=False,
        )

        self.assertIsNone(permission.user)
        self.assertEqual(permission.email, email)
        self.assertEqual(permission.status, UserPortfolioPermission.Status.INVITED)
        self.assertEqual(permission.invited_by, self.requestor)
        self.assertTrue(admin_notifications_sent)
        mock_send_email.assert_called_once()

    def test_create_portfolio_permission_uses_user_email_before_invitation_email(self):
        """create_portfolio_permission_or_invitation prefers user email once an invitation has a user."""
        permission = UserPortfolioPermission(
            user=self.user,
            email="old-invitee@example.com",
            portfolio=self.portfolio,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER],
            status=UserPortfolioPermission.Status.ACCEPTED,
        )

        saved_permission, admin_notifications_sent = create_portfolio_permission_or_invitation(
            email=None,
            portfolio=self.portfolio,
            requestor=self.requestor,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER],
            send_email=False,
            permission=permission,
        )

        self.assertEqual(saved_permission.email, self.user.email)
        self.assertTrue(admin_notifications_sent)

    @patch("registrar.services.invitation_service.send_portfolio_invitation_email")
    def test_create_portfolio_permission_rejects_duplicate_user_emails(self, mock_send_email):
        """Duplicate user records produce a clear invitation error."""
        User.objects.create(username="duplicate_invitee", email=self.user.email.upper())

        with self.assertRaises(InvitationError) as context:
            create_portfolio_permission_or_invitation(
                email=self.user.email,
                portfolio=self.portfolio,
                requestor=self.requestor,
                roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER],
                send_email=False,
            )

        self.assertIn("More than one user account exists", str(context.exception))
        self.assertFalse(UserPortfolioPermission.objects.filter(portfolio=self.portfolio).exists())
        mock_send_email.assert_not_called()

    @patch("registrar.services.invitation_service." "send_portfolio_invitation_email")
    def test_create_portfolio_invitation_does_not_set_details_when_email_fails(self, mock_send_email):
        """create_portfolio_permission_or_invitation records invite details only after email succeeds."""
        mock_send_email.side_effect = EmailSendingError("Could not send email.")
        permission = UserPortfolioPermission(
            email="new-invitee@example.com",
            portfolio=self.portfolio,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN],
            status=UserPortfolioPermission.Status.INVITED,
        )

        with self.assertRaises(EmailSendingError):
            create_portfolio_permission_or_invitation(
                email=None,
                portfolio=self.portfolio,
                requestor=self.requestor,
                roles=[UserPortfolioRoleChoices.ORGANIZATION_ADMIN],
                send_email=True,
                permission=permission,
            )

        self.assertIsNone(permission.invited_by)
        self.assertIsNone(permission.invited_at)

    def test_create_portfolio_permission_duplicate_raises_invitation_error(self):
        """create_portfolio_permission_or_invitation rejects duplicate portfolio access."""
        roles = [UserPortfolioRoleChoices.ORGANIZATION_MEMBER]
        UserPortfolioPermission.objects.create(
            user=self.user,
            email=self.user.email,
            portfolio=self.portfolio,
            roles=roles,
            status=UserPortfolioPermission.Status.ACCEPTED,
        )

        with self.assertRaises(InvitationError) as context:
            create_portfolio_permission_or_invitation(
                email=self.user.email,
                portfolio=self.portfolio,
                requestor=self.requestor,
                roles=roles,
            )

        self.assertIn("existing invitation or is already a member", str(context.exception))

    @patch("registrar.services.invitation_service." "send_domain_invitation_email")
    def test_invite_to_domain_creates_role(self, mock_send_email):
        """invite_to_domain creates a UserDomainRole."""
        email = "invitee@example.com"
        role = UserDomainRole.Roles.MANAGER

        domain_role = invite_to_domain(
            email=email,
            domain=self.domain,
            requestor=self.requestor,
            role=role,
        )

        self.assertIsNotNone(domain_role)
        self.assertEqual(domain_role.email, email)
        self.assertEqual(domain_role.user, self.user)
        self.assertEqual(domain_role.domain, self.domain)
        self.assertEqual(domain_role.role, role)
        self.assertEqual(domain_role.status, UserDomainRole.Status.ACCEPTED)
        self.assertEqual(domain_role.invited_by, self.requestor)
        mock_send_email.assert_called_once()

    @patch("registrar.services.invitation_service." "send_domain_invitation_email")
    def test_create_domain_role_for_existing_user_without_email(self, mock_send_email):
        """create_domain_role_or_invitation can add existing users without email."""
        domain_role, email_was_sent = create_domain_role_or_invitation(
            email=self.user.email,
            domain=self.domain,
            requestor=self.requestor,
            role=UserDomainRole.Roles.MANAGER,
            send_email=False,
        )

        self.assertEqual(domain_role.user, self.user)
        self.assertEqual(domain_role.email, self.user.email)
        self.assertEqual(domain_role.status, UserDomainRole.Status.ACCEPTED)
        self.assertIsNone(domain_role.invited_by)
        self.assertTrue(email_was_sent)
        mock_send_email.assert_not_called()

    @patch("registrar.services.invitation_service.send_domain_invitation_email")
    def test_create_domain_role_rejects_duplicate_user_emails(self, mock_send_email):
        """Duplicate user records produce a clear invitation error."""
        User.objects.create(username="duplicate_invitee", email=self.user.email.upper())

        with self.assertRaises(InvitationError) as context:
            create_domain_role_or_invitation(
                email=self.user.email,
                domain=self.domain,
                requestor=self.requestor,
                role=UserDomainRole.Roles.MANAGER,
                send_email=False,
            )

        self.assertIn("More than one user account exists", str(context.exception))
        self.assertFalse(UserDomainRole.objects.filter(domain=self.domain).exists())
        mock_send_email.assert_not_called()

    @patch("registrar.utility.email_invitations._send_domain_invitation_update_emails_to_domain_managers")
    @patch("registrar.utility.email_invitations.send_templated_email")
    @override_flag("legacy_invitations", active=True)
    def test_create_domain_invitation_for_unknown_email_forces_email(
        self, mock_send_templated_email, mock_send_manager_updates
    ):
        """create_domain_role_or_invitation always sends email for unknown users."""
        mock_send_manager_updates.return_value = True
        email = "new-invitee@example.com"

        domain_role, email_was_sent = create_domain_role_or_invitation(
            email=email,
            domain=self.domain,
            requestor=self.requestor,
            role=UserDomainRole.Roles.MANAGER,
            send_email=False,
        )

        self.assertIsNone(domain_role.user)
        self.assertEqual(domain_role.email, email)
        self.assertEqual(domain_role.status, UserDomainRole.Status.INVITED)
        self.assertEqual(domain_role.invited_by, self.requestor)
        self.assertTrue(email_was_sent)
        self.assertTrue(DomainInvitation.objects.filter(email__iexact=email, domain=self.domain).exists())
        mock_send_templated_email.assert_called_once()
        mock_send_manager_updates.assert_called_once()

    @patch("registrar.services.invitation_service." "send_domain_invitation_email")
    def test_invite_to_domains_bulk_creates_multiple_roles(self, mock_send_email):
        """invite_to_domains_bulk creates multiple UserDomainRole objects."""
        email = "invitee@example.com"
        domain2 = Domain.objects.create(name="test2.gov")
        domain3 = Domain.objects.create(name="test3.gov")
        domains = [self.domain, domain2, domain3]

        domain_roles = invite_to_domains_bulk(
            email=email,
            domains=domains,
            requestor=self.requestor,
            role=UserDomainRole.Roles.MANAGER,
        )

        self.assertEqual(len(domain_roles), 3)
        for domain_role in domain_roles:
            self.assertEqual(domain_role.email, email)
            self.assertEqual(domain_role.status, UserDomainRole.Status.INVITED)
        mock_send_email.assert_called_once()

    @patch("registrar.services.invitation_service.send_portfolio_invitation_email")
    @override_flag("user_portfolio_permission_invitations", active=True)
    def test_get_pending_invitations_returns_invitations(self, mock_send_email):
        """get_pending_invitations returns user's invitations."""
        mock_send_email.return_value = True
        email = "pending@example.com"

        # Create invitation
        invite_to_portfolio(
            email=email,
            portfolio=self.portfolio,
            requestor=self.requestor,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER],
        )
        pending_user = User.objects.create(username="pending_user", email=email)

        result = get_pending_invitations(pending_user)

        self.assertEqual(len(result["portfolio_permissions"]), 1)
        self.assertEqual(result["portfolio_permissions"][0].email, email)

    def test_accept_portfolio_invitation_updates_status(self):
        """accept_portfolio_invitation updates status to ACCEPTED."""
        # Create invitation
        permission = UserPortfolioPermission.objects.create(
            email=self.user.email,
            portfolio=self.portfolio,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER],
            status=UserPortfolioPermission.Status.INVITED,
            invited_by=self.requestor,
        )

        result = accept_portfolio_invitation(self.user, self.portfolio)

        self.assertIsNotNone(result)
        permission.refresh_from_db()
        self.assertEqual(permission.status, UserPortfolioPermission.Status.ACCEPTED)
        self.assertEqual(permission.user, self.user)

    def test_accept_domain_invitation_updates_status(self):
        """accept_domain_invitation updates status to ACCEPTED."""
        # Create invitation
        domain_role = UserDomainRole.objects.create(
            email=self.user.email,
            domain=self.domain,
            role=UserDomainRole.Roles.MANAGER,
            status=UserDomainRole.Status.INVITED,
            invited_by=self.requestor,
        )

        result = accept_domain_invitation(self.user, self.domain)

        self.assertIsNotNone(result)
        domain_role.refresh_from_db()
        self.assertEqual(domain_role.status, UserDomainRole.Status.ACCEPTED)
        self.assertEqual(domain_role.user, self.user)

    def test_cancel_domain_invitation_updates_status(self):
        """cancel_domain_invitation updates status to REJECTED."""
        email = "invitee@example.com"
        user = User.get_default_user()
        UserDomainRole.objects.create(
            email=email,
            domain=self.domain,
            role=UserDomainRole.Roles.MANAGER,
            status=UserDomainRole.Status.INVITED,
            invited_by=self.requestor,
            user=user,
        )

        result = cancel_domain_invitation(email, self.domain)

        self.assertTrue(result)
        domain_role = UserDomainRole.objects.get(email__iexact=email, domain=self.domain)
        self.assertEqual(domain_role.status, UserDomainRole.Status.REJECTED)

    def test_cancel_portfolio_invitation_updates_status(self):
        """cancel_portfolio_invitation updates status to REJECTED."""
        email = "invitee@example.com"
        user = User.get_default_user()
        UserPortfolioPermission.objects.create(
            email=email,
            portfolio=self.portfolio,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER],
            status=UserPortfolioPermission.Status.INVITED,
            invited_by=self.requestor,
            user=user,
        )

        result = cancel_portfolio_invitation(email, self.portfolio)

        self.assertTrue(result)
        permission = UserPortfolioPermission.objects.get(email__iexact=email, portfolio=self.portfolio)
        self.assertEqual(permission.status, UserPortfolioPermission.Status.REJECTED)

    def test_reactivate_domain_invitation_updates_status(self):
        """reactivate_domain_invitation updates status to INVITED."""
        email = "invitee@example.com"
        user = User.get_default_user()
        UserDomainRole.objects.create(
            email=email,
            domain=self.domain,
            role=UserDomainRole.Roles.MANAGER,
            status=UserDomainRole.Status.REJECTED,
            invited_by=self.requestor,
            user=user,
        )

        result = reactivate_domain_invitation(email, self.domain)

        self.assertTrue(result)
        domain_role = UserDomainRole.objects.get(email__iexact=email, domain=self.domain)
        self.assertEqual(domain_role.status, UserDomainRole.Status.INVITED)

    def test_check_duplicate_domain_invitation_returns_true(self):
        """check_duplicate_domain_invitation finds existing invitation."""
        email = "invitee@example.com"
        UserDomainRole.objects.create(
            email=email,
            domain=self.domain,
            role=UserDomainRole.Roles.MANAGER,
            status=UserDomainRole.Status.INVITED,
            invited_by=self.requestor,
        )

        result = check_duplicate_domain_invitation(email, self.domain)

        self.assertTrue(result)

    def test_check_duplicate_portfolio_invitation_returns_true(self):
        """check_duplicate_portfolio_invitation finds existing invitation."""
        email = "invitee@example.com"
        UserPortfolioPermission.objects.create(
            email=email,
            portfolio=self.portfolio,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER],
            status=UserPortfolioPermission.Status.INVITED,
            invited_by=self.requestor,
        )

        result = check_duplicate_portfolio_invitation(email, self.portfolio)

        self.assertTrue(result)

    # ------ LEGACY TESTS ------
    # These tests are for the legacy invitation models and
    # can be removed once the legacy models are fully deprecated.
    # (Created with github copilot)
    def test_camelcase_portfolio_invitation(self):
        """Test that get_pending_invitations finds legacy portfolio invitations
        regardless of email case (camelCase vs lowercase)."""
        # Create a camelcased invitation
        PortfolioInvitation.objects.create(
            email="InvitEe2@Example.com",  # camelCase
            portfolio=self.portfolio,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER],
            status=PortfolioInvitation.PortfolioInvitationStatus.INVITED,
        )

        # User has lowercase email
        user = User.objects.create(username="test_invitee2", email="invitee2@example.com")

        # Should find the invitation despite case difference
        result = get_pending_invitations(user)
        self.assertEqual(len(result["legacy_portfolio_invitations"]), 1)

        # User with lowercase email accepts
        result = accept_portfolio_invitation(user, self.portfolio)

        # Should successfully find and accept
        self.assertIsNotNone(result)
        invitation = PortfolioInvitation.objects.get(portfolio=self.portfolio)
        self.assertEqual(invitation.status, PortfolioInvitation.PortfolioInvitationStatus.RETRIEVED)

    def test_camelcase_domain_invitation(self):
        """Test that get_pending_invitations finds legacy domain invitations
        regardless of email case."""
        # Create a camelcased invitation
        DomainInvitation.objects.create(
            email="MaNaGeR@Example.com",  # mixed case
            domain=self.domain,
            status=DomainInvitation.DomainInvitationStatus.INVITED,
        )

        # User has lowercase email
        user = User.objects.create(username="test_manager", email="manager@example.com")

        # Should find the invitation despite case difference
        pending_invites = get_pending_invitations(user)
        self.assertEqual(len(pending_invites["legacy_domain_invitations"]), 1)

        # User with lowercase email accepts
        accepted_invite_user_domain_role = accept_domain_invitation(user, self.domain)

        # Should successfully find and accept
        self.assertIsNotNone(accepted_invite_user_domain_role)
        invitation = DomainInvitation.objects.get(domain=self.domain)
        self.assertEqual(invitation.status, DomainInvitation.DomainInvitationStatus.RETRIEVED)

    def test_cancel_portfolio_invitation_with_camelcase_email(self):
        """Test that cancel_portfolio_invitation works with camelcased stored emails."""
        # Create invitation with camelCase
        PortfolioInvitation.objects.create(
            email="MeMbEr2@Example.com",
            portfolio=self.portfolio,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER],
            status=PortfolioInvitation.PortfolioInvitationStatus.INVITED,
        )

        # Cancel with lowercase
        result = cancel_portfolio_invitation("member2@example.com", self.portfolio)

        # Note: PortfolioInvitation doesn't have CANCELED status
        # so it is deleted instead
        self.assertTrue(result)
        with self.assertRaises(PortfolioInvitation.DoesNotExist):
            PortfolioInvitation.objects.get(portfolio=self.portfolio)

    def test_cancel_domain_invitation_with_camelcase_email(self):
        """Test that cancel_portfolio_invitation works with camelcased stored emails."""
        # Create invitation with camelCase
        invite, _ = DomainInvitation.objects.get_or_create(
            email="MaNaGeR2@Example.com",  # mixed case
            domain=self.domain,
            status=DomainInvitation.DomainInvitationStatus.INVITED,
        )

        # Cancel with lowercase
        result = cancel_domain_invitation("manager2@example.com", self.domain)

        # Should successfully find and cancel
        self.assertTrue(result)
        invitation = DomainInvitation.objects.get(pk=invite.pk)
        self.assertEqual(invitation.status, DomainInvitation.DomainInvitationStatus.CANCELED)
