from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from registrar.models import DomainRequest, Portfolio, SeniorOfficial


def create_tribal_portfolio(domain_request):
    """Create a new portfolio and the linked tribal Senior Official from a domain request."""
    validation_error = None

    # First perform validation checks before creating
    if not domain_request.pk:
        validation_error = (
            "The domain request has not been saved. It must be saved before " "creating a tribal portfolio."
        )
    elif domain_request.organization_type != DomainRequest.OrganizationChoices.TRIBAL:
        validation_error = "Creating a tribal portfolio is only possible with a Tribal domain request."
    elif domain_request.portfolio_id:
        validation_error = "Cannot create a tribal portfolio, this domain request is already " "linked to a portfolio."

    if validation_error is not None:
        raise ValidationError(validation_error)

    # Finished validation checks, get tribe from request
    tribe, tribe_type = _get_request_tribe(domain_request)

    # Try to create the portfolio and Senior Official
    try:
        with transaction.atomic():
            # Keep both in the same transaction so a failed Portfolio save
            # does not leave an extra Senior Official.
            if _portfolio_exists_for_tribe(tribe, tribe_type):
                raise ValidationError("A portfolio already exists for this tribe.")
            else:
                senior_official = _create_senior_official(tribe, tribe_type)
                portfolio = _create_portfolio(domain_request, tribe, tribe_type, senior_official)
    except IntegrityError as error:
        # After rollback, if the issue was that a portfolio exists then report that more readable message,
        # otherwise, just report the db error
        if _portfolio_exists_for_tribe(tribe, tribe_type):
            raise ValidationError("A portfolio already exists for this tribe.") from error
        else:
            raise

    return portfolio


def _get_request_tribe(domain_request):
    validation_error = None
    tribe = None
    tribe_type = None

    if domain_request.federal_tribe_id and domain_request.state_tribe_id:
        validation_error = "A tribal domain request can only be linked to one tribe."
    elif domain_request.federal_tribe_id:
        tribe = domain_request.federal_tribe
        tribe_type = "federal"
    elif domain_request.state_tribe_id:
        tribe = domain_request.state_tribe
        tribe_type = "state"
    else:
        validation_error = "A tribal portfolio can only be created if linked to a state or federal tribe."

    if validation_error is not None:
        raise ValidationError(validation_error)

    return tribe, tribe_type


def _portfolio_exists_for_tribe(tribe, tribe_type):
    if tribe_type == "federal":
        portfolio_exists = Portfolio.objects.filter(federal_tribe_id=tribe.pk).exists()
    elif tribe_type == "state":
        portfolio_exists = Portfolio.objects.filter(state_tribe_id=tribe.pk).exists()
    else:
        raise ValueError("Tribe type must be federal or state.")

    return portfolio_exists


def _create_senior_official(tribe, tribe_type):
    created = False

    if tribe_type == "federal":
        try:
            senior_official = SeniorOfficial.objects.get(federal_tribe=tribe)
        except SeniorOfficial.DoesNotExist:
            senior_official = SeniorOfficial(federal_tribe=tribe)
            created = True
    elif tribe_type == "state":
        try:
            senior_official = SeniorOfficial.objects.get(state_tribe=tribe)
        except SeniorOfficial.DoesNotExist:
            senior_official = SeniorOfficial(state_tribe=tribe)
            created = True
    else:
        raise ValueError("Tribe type must be federal or state.")

    if created:
        senior_official.save()

    return senior_official


def _create_portfolio(domain_request, tribe, tribe_type, senior_official):
    """Copy the tribe's current mailing address and link the portfolio to its source records."""
    federal_tribe = None
    state_tribe = None

    if tribe_type == "federal":
        federal_tribe = tribe
        organization_name = tribe.tribe_full_name
    elif tribe_type == "state":
        state_tribe = tribe
        organization_name = tribe.tribe_name
    else:
        raise ValueError("Tribe type must be federal or state.")

    portfolio = Portfolio(
        requester=domain_request.requester,
        organization_name=organization_name,
        organization_type=DomainRequest.OrganizationChoices.TRIBAL,
        federal_tribe=federal_tribe,
        state_tribe=state_tribe,
        senior_official=senior_official,
        address_line1=tribe.address_line1,
        address_line2=tribe.address_line2,
        city=tribe.city,
        state_territory=tribe.state_territory,
        zipcode=tribe.zipcode,
        urbanization=tribe.urbanization,
    )

    portfolio.full_clean()
    portfolio.save()

    return portfolio
