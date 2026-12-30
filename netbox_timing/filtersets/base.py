"""What several filter sets of netbox-timing share."""

from typing import ClassVar

import django_filters
from dcim.models import Device
from django.db.models import QuerySet
from django.utils.translation import gettext_lazy as _
from utilities.choices import ChoiceSet

from ..models import ClockNode, TimingDomain
from ..search import TimingIndex, filter_by_text


def choice_filter(choices: type[ChoiceSet]) -> django_filters.MultipleChoiceFilter:
    """Return a filter that takes one or more values of a choice set."""
    return django_filters.MultipleChoiceFilter(choices=choices, distinct=False, null_value=None)


class TextSearchMixin:
    """Search a list for a text in the fields of the global search."""

    index: ClassVar[type[TimingIndex]]

    def search(self, queryset: QuerySet, name: str, value: str) -> QuerySet:
        """Return the rows that hold the text; a blank text filters nothing."""
        return filter_by_text(queryset, self.index, value)


class ClockRowFilterSet(django_filters.FilterSet):
    """Filter the rows of a clock, its ports or its sources, by the clock, its device and its domain."""

    clock_id = django_filters.ModelMultipleChoiceFilter(
        queryset=ClockNode.objects.all(),
        distinct=False,
        label=_("Clock (ID)"),
    )
    device_id = django_filters.ModelMultipleChoiceFilter(
        field_name="clock__device",
        queryset=Device.objects.all(),
        distinct=False,
        label=_("Device of the clock (ID)"),
    )
    device = django_filters.ModelMultipleChoiceFilter(
        field_name="clock__device__name",
        queryset=Device.objects.all(),
        to_field_name="name",
        distinct=False,
        label=_("Device of the clock (name)"),
    )
    domain_id = django_filters.ModelMultipleChoiceFilter(
        field_name="clock__domain",
        queryset=TimingDomain.objects.all(),
        distinct=False,
        label=_("Timing domain (ID)"),
    )
    domain = django_filters.ModelMultipleChoiceFilter(
        field_name="clock__domain__name",
        queryset=TimingDomain.objects.all(),
        to_field_name="name",
        distinct=False,
        label=_("Timing domain (name)"),
    )
