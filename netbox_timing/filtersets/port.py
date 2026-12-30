"""The filter set of timing ports, for the list page and the REST API."""

import django_filters
from dcim.models import Interface
from django.utils.translation import gettext_lazy as _
from ipam.models import IPAddress
from netbox.filtersets import NetBoxModelFilterSet
from utilities.filters import MultiValueCharFilter
from utilities.filtersets import register_filterset

from ..choices import MulticastAddressChoices, QualityLevelChoices
from ..models import TimingPort
from ..search import TimingPortIndex
from .base import ClockRowFilterSet, TextSearchMixin, choice_filter


@register_filterset
class TimingPortFilterSet(TextSearchMixin, ClockRowFilterSet, NetBoxModelFilterSet):
    """Filter timing ports."""

    index = TimingPortIndex

    interface_id = django_filters.ModelMultipleChoiceFilter(
        queryset=Interface.objects.all(),
        distinct=False,
        label=_("Interface (ID)"),
    )
    interface = MultiValueCharFilter(
        field_name="interface__name",
        label=_("Interface (name)"),
    )
    ip_address_id = django_filters.ModelMultipleChoiceFilter(
        queryset=IPAddress.objects.all(),
        distinct=False,
        label=_("IP address (ID)"),
    )
    multicast_address = choice_filter(MulticastAddressChoices)
    synce_ql_out = choice_filter(QualityLevelChoices)
    synce_ql_in_expected = choice_filter(QualityLevelChoices)

    class Meta:
        """The fields that are filtered by their value."""

        model = TimingPort
        fields = (
            "id",
            "master_only",
            "local_priority",
            "log_announce_interval",
            "log_sync_interval",
            "log_min_delay_req_interval",
            "log_min_pdelay_req_interval",
            "delay_asymmetry_ns",
            "synce_enabled",
        )
