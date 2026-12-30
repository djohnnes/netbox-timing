"""The filter set of timing domains, for the list page and the REST API."""

from netbox.filtersets import PrimaryModelFilterSet
from tenancy.filtersets import TenancyFilterSet
from utilities.filters import MultiValueCharFilter
from utilities.filtersets import register_filterset

from ..choices import DelayMechanismChoices, ProfileChoices, SynceOptionChoices, TransportChoices
from ..models import TimingDomain
from ..search import TimingDomainIndex
from .base import TextSearchMixin, choice_filter


@register_filterset
class TimingDomainFilterSet(TextSearchMixin, TenancyFilterSet, PrimaryModelFilterSet):
    """Filter timing domains."""

    index = TimingDomainIndex

    profile = choice_filter(ProfileChoices)
    transport = choice_filter(TransportChoices)
    delay_mechanism = choice_filter(DelayMechanismChoices)
    synce_option = choice_filter(SynceOptionChoices)
    comments = MultiValueCharFilter()

    class Meta:
        """The fields that are filtered by their value."""

        model = TimingDomain
        fields = (
            "id",
            "name",
            "domain_number",
            "network_limit_ns",
            "dynamic_allowance_ns",
            "description",
        )
