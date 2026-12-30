from django.db import models
from django.db.models import Q
from django.utils import timezone
from datetime import timedelta
from django.core.exceptions import ValidationError

from .utility.time_stamped_model import TimeStampedModel

from registrar.utility.constants import INVITATION_EXPIRATION_DAYS


class UserDomainRole(TimeStampedModel):
    """This is a linking table that connects a user with a role on a domain."""

    class Meta:
        constraints = [
            # a user can have only one role on a given domain, that is, there can
            # be only a single row with a certain (user, domain) pair.
            models.UniqueConstraint(fields=["user", "domain"], name="unique_user_domain_role"),
            # a user can be null only if the invitation is in INVITED status
            models.CheckConstraint(
                condition=Q(status="invited") | Q(status=None) | Q(user__isnull=False),
                name="user_domain_role_user_id_null_condition_by_status",
            ),
        ]

    class Roles(models.TextChoices):
        """The possible roles are listed here.

        Implementation of the named roles for allowing particular operations happens
        elsewhere.
        """

        MANAGER = "manager"

    class Status(models.TextChoices):
        INVITED = "invited", "Invited"
        ACCEPTED = "accepted", "Accepted"
        REJECTED = "rejected", "Rejected"
        EXPIRED = "expired", "Expired"

    user = models.ForeignKey(
        "registrar.User",
        null=True,
        blank=True,
        on_delete=models.CASCADE,  # when a user is deleted, permissions are too
        related_name="permissions",
    )

    domain = models.ForeignKey(
        "registrar.Domain",
        null=False,
        on_delete=models.CASCADE,  # when a domain is deleted, permissions are too
        related_name="permissions",
    )

    role = models.TextField(
        choices=Roles.choices,
        null=False,
        blank=False,
    )

    # Invitation fields
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        null=True,
        help_text="Status of the invitation",
    )

    invited_by = models.ForeignKey(
        "registrar.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="domain_roles_invited",
        help_text="User who created the invitation",
    )

    invited_at = models.DateTimeField(null=True, blank=True)

    email = models.EmailField(null=True, blank=True)

    accepted_at = models.DateTimeField(null=True, blank=True)

    revoked_at = models.DateTimeField(null=True, blank=True)

    revocation_reason = models.TextField(null=True, blank=True)

    def default_expire_date():  # type: ignore[misc]
        return timezone.localdate() + timedelta(days=INVITATION_EXPIRATION_DAYS)

    expire_at = models.DateTimeField(null=False, blank=False, default=default_expire_date)

    # End Invitation fields

    def save(self, *args, **kwargs):
        if self.email:
            self.email = self.email.lower()
        super().save(*args, **kwargs)

    def __str__(self):
        identity = "Unknown user"
        if self.user:
            identity = self.user
        elif self.email:
            identity = f"Invite to {self.email.lower()}"

        return f"User {identity} is {self.role} on domain {self.domain}"

    def clean(self):
        # Ensure user is present for any non-invited status
        super().clean()
        if self.status != self.Status.INVITED and self.user_id is None:
            raise ValidationError({"user": "User is required when status is not 'invited'."})

    def is_expired(self) -> bool:
        if self.expire_at:
            return timezone.localdate() > self.expire_at
        return False
