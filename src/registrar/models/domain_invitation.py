"""People are invited by email to administer domains."""

import logging

from django.contrib.auth import get_user_model
from django.db import models

from django_fsm import FSMField, transition  # type: ignore
from registrar.utility.errors import MultipleUsersWithEmailError

from .utility.time_stamped_model import TimeStampedModel
from .user_domain_role import UserDomainRole
from django.utils import timezone
from datetime import timedelta

from registrar.utility.constants import INVITATION_EXPIRATION_DAYS

logger = logging.getLogger(__name__)


class DomainInvitation(TimeStampedModel):
    class Meta:
        """Contains meta information about this class"""

        indexes = [
            models.Index(fields=["status"]),
        ]

    # Constants for status field
    class DomainInvitationStatus(models.TextChoices):
        INVITED = "invited", "Invited"
        RETRIEVED = "retrieved", "Retrieved"
        CANCELED = "canceled", "Canceled"
        EXPIRED = "expired", "Expired"

    email = models.EmailField(
        null=False,
        blank=False,
    )

    domain = models.ForeignKey(
        "registrar.Domain",
        on_delete=models.CASCADE,  # delete domain, then get rid of invitations
        null=False,
        related_name="invitations",
    )

    status = FSMField(
        choices=DomainInvitationStatus.choices,
        default=DomainInvitationStatus.INVITED,
        protected=True,  # can't alter state except through transition methods!
    )

    def default_expire_date():  # type: ignore[misc]
        return timezone.localdate() + timedelta(days=INVITATION_EXPIRATION_DAYS)

    expire_at = models.DateTimeField(null=False, blank=False, default=default_expire_date)

    def __str__(self):
        return f"Invitation for {self.email} on {self.domain} is {self.status}"

    @transition(field="status", source=DomainInvitationStatus.INVITED, target=DomainInvitationStatus.RETRIEVED)
    def retrieve(self, user=None):
        """When an invitation is retrieved, create the corresponding permission.

        Raises:
            RuntimeError if no matching user can be found.
            MultipleUsersWithEmailError if the email matches multiple users.
        """

        if user is None:
            User = get_user_model()
            users = list(User.objects.filter(email__iexact=self.email).order_by("pk")[:2])
            if len(users) > 1:
                raise MultipleUsersWithEmailError(self.email)
            if not users:
                # should not happen because a matching user should exist before
                # we retrieve this invitation
                raise RuntimeError("Cannot find the user to retrieve this domain invitation.")
            user = users[0]

        # and create a role for that user on this domain
        domain_role, created = UserDomainRole.objects.get_or_create(
            user=user, domain=self.domain, role=UserDomainRole.Roles.MANAGER
        )
        if not created:
            # something strange happened and this role already existed when
            # the invitation was retrieved. Log that this occurred.
            logger.warning("Invitation %s was retrieved for a role that already exists.", self)
        return domain_role

    @transition(field="status", source=DomainInvitationStatus.INVITED, target=DomainInvitationStatus.CANCELED)
    def cancel_invitation(self):
        """When an invitation is canceled, change the status to canceled"""
        pass

    @transition(field="status", source=DomainInvitationStatus.CANCELED, target=DomainInvitationStatus.INVITED)
    def update_cancellation_status(self):
        """When an invitation is canceled but reinvited, update the status to invited"""
        pass

    @transition(field="status", source=DomainInvitationStatus.INVITED, target=DomainInvitationStatus.EXPIRED)
    def update_expired_status(self):
        """When an invitation is expired, update the status to expired"""
        pass

    def is_expired(self) -> bool:
        if self.expire_at:
            return timezone.localdate() > self.expire_at
        return False
