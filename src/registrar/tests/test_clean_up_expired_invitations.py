import logging

from .common import create_user
from registrar.models import (
    Domain,
    Portfolio,
    DomainRequest,
    UserDomainRole,
    UserPortfolioPermission,
    DomainInvitation,
    PortfolioInvitation,
    User,
)

from registrar.models.utility.portfolio_helper import UserPortfolioRoleChoices

from django.core.management import call_command

from django.test import TestCase

from django.utils import timezone
from datetime import timedelta

logger = logging.getLogger(__name__)


class TestInvitationExpirationCleanup(TestCase):
    def setUp(self):
        super().setUp()
        self.user_one = create_user(username="testuserone", email="testuserone@example.gov")
        self.user_two = create_user(username="testusertwo", email="testusertwo@example.gov")
        self.user_three = create_user(username="testuserthree", email="testusethree@example.gov")
        self.domain_one = Domain.objects.create(name="example.gov")

        self.portfolio_one = Portfolio.objects.create(
            organization_name="Test Organization",
            organization_type=DomainRequest.OrganizationChoices.FEDERAL,
            requester=self.user_one,
        )

        self.domain_invitation_one = UserDomainRole.objects.create(
            email="invite_one@testdomain.com",
            domain=self.domain_one,
            status=UserDomainRole.Status.INVITED,
            expire_at=timezone.localdate() - timedelta(days=30),
            user=self.user_one,
        )

        self.domain_invitation_two = UserDomainRole.objects.create(
            email="invite_two@testdomain.com",
            domain=self.domain_one,
            status=UserDomainRole.Status.INVITED,
            expire_at=timezone.localdate(),
            user=self.user_two,
        )

        self.domain_invitation_three = UserDomainRole.objects.create(
            email="invite_three@testdomain.com",
            domain=self.domain_one,
            status=UserDomainRole.Status.INVITED,
            user=self.user_three,
        )

        self.portfolio_invitation_one = UserPortfolioPermission.objects.create(
            email="invite_one@testportfolio.com",
            portfolio=self.portfolio_one,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER],
            status=UserPortfolioPermission.Status.INVITED,
            expire_at=timezone.localdate() - timedelta(days=30),
            user=self.user_one,
        )

        self.portfolio_invitation_two = UserPortfolioPermission.objects.create(
            email="invite_two@testportfolio.com",
            portfolio=self.portfolio_one,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER],
            status=UserPortfolioPermission.Status.INVITED,
            expire_at=timezone.localdate(),
            user=self.user_two,
        )

        self.portfolio_invitation_three = UserPortfolioPermission.objects.create(
            email="invite_three@testportfolio.com",
            portfolio=self.portfolio_one,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER],
            status=UserPortfolioPermission.Status.INVITED,
            user=self.user_three,
        )

        self.legacy_domain_invitation_one = DomainInvitation.objects.create(
            email="legacy_invite_one@testdomain.com",
            domain=self.domain_one,
            status=DomainInvitation.DomainInvitationStatus.INVITED,
            expire_at=timezone.localdate() - timedelta(days=30),
        )

        self.portfolio_invitation_one = PortfolioInvitation.objects.create(
            email="legacy_invite_one@testportfolio.com",
            portfolio=self.portfolio_one,
            roles=[UserPortfolioRoleChoices.ORGANIZATION_MEMBER],
            status=PortfolioInvitation.PortfolioInvitationStatus.INVITED,
            expire_at=timezone.localdate() - timedelta(days=30),
        )

    def test_command_cleanup_domain_invitations(self):
        self.assertEqual(UserDomainRole.objects.all().count(), 3)
        self.assertEqual(DomainInvitation.objects.all().count(), 1)
        call_command("clean_up_expired_invitations", target_type="domain", dry_run=False)
        self.assertEqual(UserDomainRole.objects.all().filter(status=UserDomainRole.Status.EXPIRED).count(), 2)
        logger.debug(DomainInvitation.objects.all())
        self.assertEqual(
            DomainInvitation.objects.all().filter(status=DomainInvitation.DomainInvitationStatus.EXPIRED).count(), 1
        )

    def test_command_cleanup_portfolio_invitations(self):
        self.assertEqual(UserPortfolioPermission.objects.all().count(), 3)
        self.assertEqual(PortfolioInvitation.objects.all().count(), 1)
        call_command("clean_up_expired_invitations", target_type="portfolio", dry_run=False)
        self.assertEqual(
            UserPortfolioPermission.objects.all().filter(status=UserPortfolioPermission.Status.EXPIRED).count(), 2
        )
        self.assertEqual(
            PortfolioInvitation.objects.all()
            .filter(status=PortfolioInvitation.PortfolioInvitationStatus.EXPIRED)
            .count(),
            1,
        )
