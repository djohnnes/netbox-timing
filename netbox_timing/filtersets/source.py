"""The filter set of timing sources, for the list page and the REST API."""

import django_filters
from django.utils.translation import gettext_lazy as _
from netbox.filtersets import NetBoxModelFilterSet
from utilities.filtersets import register_filterset

from ..models import TimingPort, TimingSource
from ..search import TimingSourceIndex
from .base import ClockRowFilterSet, TextSearchMixin


@register_filterset
class TimingSourceFilterSet(TextSearchMixin, ClockRowFilterSet, NetBoxModelFilterSet):
    """Filter timing sources."""

    index = TimingSourceIndex

    port_id = django_filters.ModelMultipleChoiceFilter(
        queryset=TimingPort.objects.all(),
        distinct=False,
        label=_("Receiving port (ID)"),
    )
    upstream_id = django_filters.ModelMultipleChoiceFilter(
        queryset=TimingPort.objects.all(),
        distinct=False,
        label=_("Upstream port (ID)"),
    )

    class Meta:
        """The fields that are filtered by their value."""

        model = TimingSource
        fields = (
            "id",
            "rank",
            "link_time_error_ns",
        )
