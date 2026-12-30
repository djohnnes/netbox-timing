"""Global search indexes of netbox-timing.

NetBox reads ``indexes``. The text search of the lists uses the fields of the same indexes, so that
a list and the global search find the same rows.
"""

from collections.abc import Mapping
from typing import Any, ClassVar

from dcim.models import Device, Interface
from django.db.models import Q, QuerySet
from django.db.models.signals import post_save
from django.dispatch import receiver
from netbox.search import SearchIndex
from netbox.search.backends import search_backend

from .models import ClockNode, TimingDomain, TimingPort, TimingSource


class TimingIndex(SearchIndex):
    """A search index that can hold a name of a related row.

    The search page shows the values of ``display_attrs`` beside a found row and asks for no permission
    on them. So they name only fields of the row itself and never a related row.

    Attributes:
        paths: foreign key in ``fields`` -> lookup path of the text that is indexed for it.

    """

    paths: ClassVar[Mapping[str, str]] = {}

    @classmethod
    def lookup_paths(cls) -> list[str]:
        """Return the lookup paths of all indexed texts, seen from the model of the index."""
        return [cls.paths.get(name, name) for name, _weight in cls.fields]

    @classmethod
    def get_field_value(cls, instance: Any, field_name: str) -> str | None:
        """Return the text to index for a field, or None when there is none."""
        value = instance
        for name in cls.paths.get(field_name, field_name).split("__"):
            value = getattr(value, name)
        return str(value) if value else None


class TimingDomainIndex(TimingIndex):
    """Find a domain by name, description and comments."""

    model = TimingDomain
    fields = (
        ("name", 100),
        ("description", 500),
        ("comments", 5000),
    )
    display_attrs = ("profile", "domain_number", "description")


class ClockNodeIndex(TimingIndex):
    """Find a clock by the name of its device, holdover specification, description and comments."""

    model = ClockNode
    fields = (
        ("device", 100),
        ("holdover_spec", 300),
        ("description", 500),
        ("comments", 5000),
    )
    paths = {"device": "device__name"}
    display_attrs = ("status", "role", "description")


class TimingPortIndex(TimingIndex):
    """Find a port by the name of its interface."""

    model = TimingPort
    fields = (("interface", 100),)
    paths = {"interface": "interface__name"}


class TimingSourceIndex(TimingIndex):
    """Find a source by the name of the device of its clock."""

    model = TimingSource
    fields = (("clock", 100),)
    paths = {"clock": "clock__device__name"}


indexes: list[type[TimingIndex]] = [TimingDomainIndex, ClockNodeIndex, TimingPortIndex, TimingSourceIndex]


def filter_by_text(queryset: QuerySet, index: type[TimingIndex], text: str) -> QuerySet:
    """Return the rows that hold the text in a field of the index; a blank text filters nothing."""
    if not text.strip():
        return queryset
    condition = Q()
    for path in index.lookup_paths():
        condition |= Q(**{f"{path}__icontains": text})
    return queryset.filter(condition)


@receiver(post_save, sender=Device)
def index_renamed_device(instance: Device, created: bool, raw: bool = False, **kwargs: Any) -> None:
    """Index the clocks and sources of a changed device again, because they are found by its name."""
    if created or raw:
        return
    clocks = list(ClockNode.objects.filter(device=instance).select_related("device"))
    if clocks:
        search_backend.cache(clocks)
        search_backend.cache(TimingSource.objects.filter(clock__in=clocks).select_related("clock__device"))


@receiver(post_save, sender=Interface)
def index_renamed_interface(instance: Interface, created: bool, raw: bool = False, **kwargs: Any) -> None:
    """Index the ports on a changed interface again, because they are found by its name."""
    if created or raw:
        return
    search_backend.cache(TimingPort.objects.filter(interface=instance).select_related("interface"))
