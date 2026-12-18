from django.db import models
from django.db.models import Q

from .utility.time_stamped_model import TimeStampedModel
from phonenumber_field.modelfields import PhoneNumberField  # type: ignore


class SeniorOfficial(TimeStampedModel):
    """
    Senior Official is a distinct Contact-like entity (NOT to be inherited
    from Contacts) developed for the unique role these individuals have in
    managing Portfolios. For senior officials linked to tribal leaders, a
    database trigger maintains the fields.

    """

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(state_tribe__isnull=True) | Q(federal_tribe__isnull=True),
                name="senior_official_single_tribe_reference",
            ),
            models.UniqueConstraint(
                fields=["state_tribe"],
                condition=Q(state_tribe__isnull=False),
                name="senior_official_unique_state_tribe",
            ),
            models.UniqueConstraint(
                fields=["federal_tribe"],
                condition=Q(federal_tribe__isnull=False),
                name="senior_official_unique_federal_tribe",
            ),
        ]

    first_name = models.CharField(
        null=True,
        blank=True,
        verbose_name="first name",
    )

    last_name = models.CharField(
        null=True,
        blank=True,
        verbose_name="last name",
    )

    title = models.CharField(
        null=True,
        blank=True,
        verbose_name="title / role",
    )

    phone = PhoneNumberField(
        null=True,
        blank=True,
    )

    email = models.EmailField(
        null=True,
        blank=True,
        max_length=320,
    )

    federal_agency = models.ForeignKey(
        "registrar.FederalAgency",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="so_federal_agency",
        help_text="The federal agency this user is associated with",
    )

    state_tribe = models.ForeignKey(
        "registrar.StateTribe",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="senior_official",
        verbose_name="State recognized tribe",
        help_text="The state recognized tribe the senior official is associated with",
    )

    federal_tribe = models.ForeignKey(
        "registrar.FederalTribe",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="senior_official",
        verbose_name="Federally recognized tribe",
        help_text="The federally recognized tribe the senior official is associated with",
    )

    suffix = models.CharField(
        null=True,
        blank=True,
        help_text="Name suffix (ie jr, sr, III)",
    )

    tribal_leader_updated_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Tribal leader last updated",
        help_text="When this record was last updated from the linked tribe's leader information",
    )

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if self.federal_tribe_id or self.state_tribe_id:
            # In the case of tribal Senior Officials, refresh the data values for this object
            # since the trigger has changed them.
            self.refresh_from_db()

    def get_formatted_name(self):
        """Returns the contact's name in Western order."""
        names = [n for n in [self.first_name, self.last_name] if n]
        return " ".join(names) if names else "Unknown"

    def __str__(self):
        if self.federal_agency and (self.first_name or self.last_name):
            return self.get_formatted_name() + " of " + self.federal_agency.__str__()
        elif self.first_name or self.last_name:
            return self.get_formatted_name()
        elif self.pk:
            return str(self.pk)
        else:
            return ""

    @property
    def linked_tribe(self):
        """The federal or state tribe this Senior Official is linked to, if it is a tribal Senior Official."""
        if self.federal_tribe_id:
            return self.federal_tribe
        if self.state_tribe_id:
            return self.state_tribe
        return None

    @property
    def tribal_leader_is_stale(self):
        """True when the linked tribe changed after this Senior Official was last synced."""
        tribe = self.linked_tribe
        if not tribe:
            return False
        if not self.tribal_leader_updated_at:
            return True
        return tribe.updated_at > self.tribal_leader_updated_at
