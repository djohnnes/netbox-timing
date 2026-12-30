"""The filter set of clocks, for the list page and the REST API."""

import django_filters
from dcim.models import Device
from django.utils.translation import gettext_lazy as _
from netbox.filtersets import PrimaryModelFilterSet
from utilities.filters import MultiValueCharFilter
from utilities.filtersets import register_filterset

from ..choices import ClockStatusChoices, PerformanceClassChoices, PrimaryReferenceChoices, RoleChoices
from ..models import ClockNode, TimingDomain
from ..search import ClockNodeIndex
from .base import TextSearchMixin, choice_filter


@register_filterset
class ClockNodeFilterSet(TextSearchMixin, PrimaryModelFilterSet):
    """Filter clocks."""

    index = ClockNodeIndex

    device_id = django_filters.ModelMultipleChoiceFilter(
        queryset=Device.objects.all(),
        distinct=False,
        label=_("Device (ID)"),
    )
    device = django_filters.ModelMultipleChoiceFilter(
        field_name="device__name",
        queryset=Device.objects.all(),
        to_field_name="name",
        distinct=False,
        label=_("Device (name)"),
    )
    domain_id = django_filters.ModelMultipleChoiceFilter(
        queryset=TimingDomain.objects.all(),
        distinct=False,
        label=_("Timing domain (ID)"),
    )
    domain = django_filters.ModelMultipleChoiceFilter(
        field_name="domain__name",
        queryset=TimingDomain.objects.all(),
        to_field_name="name",
        distinct=False,
        label=_("Timing domain (name)"),
    )
    status = choice_filter(ClockStatusChoices)
    role = choice_filter(RoleChoices)
    primary_reference = choice_filter(PrimaryReferenceChoices)
    performance_class = choice_filter(PerformanceClassChoices)
    comments = MultiValueCharFilter()

    class Meta:
        """The fields that are filtered by their value."""

        model = ClockNode
        fields = (
            "id",
            "slave_only",
            "clock_class",
            "clock_accuracy",
            "offset_scaled_log_variance",
            "priority1",
            "priority2",
            "local_priority",
            "holdover_spec",
            "description",
        )
