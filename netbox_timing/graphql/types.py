"""GraphQL object types of netbox-timing.

A related object the user may not view is null, also where the model requires it, and the lists of
related objects leave such objects out. The ``display`` text of a row is made of the names of related
objects; it says that one of them is hidden instead of naming it.
"""

from collections.abc import Callable
from typing import TYPE_CHECKING, Annotated, Any

import strawberry
import strawberry_django
from dcim.models import Device, Interface
from django.db.models import Prefetch, QuerySet, prefetch_related_objects
from django.utils.translation import gettext as _
from netbox.graphql.types import NetBoxObjectType, PrimaryObjectType
from strawberry.types import Info

from .. import models
from .filters import ClockNodeFilter, TimingDomainFilter, TimingPortFilter, TimingSourceFilter

if TYPE_CHECKING:
    from dcim.graphql.types import DeviceType, InterfaceType
    from ipam.graphql.types import IPAddressType
    from tenancy.graphql.types import TenantType

__all__ = (
    "ClockNodeType",
    "TimingDomainType",
    "TimingPortType",
    "TimingSourceType",
)


def _visible(relation: str, rows: Callable[[Info], QuerySet]) -> Callable[[Info], Prefetch]:
    """Return a prefetch that stores the related object as ``visible_<relation>``, or None when it is hidden."""
    return lambda info: Prefetch(relation, queryset=rows(info), to_attr=f"visible_{relation}")


def _devices(info: Info) -> QuerySet:
    """Return the devices the user may view, with what the text of an unnamed device needs."""
    devices = Device.objects.restrict(info.context.request.user, "view")
    return devices.select_related("device_type__manufacturer", "virtual_chassis")


def _domains(info: Info) -> QuerySet:
    """Return the timing domains the user may view."""
    return models.TimingDomain.objects.restrict(info.context.request.user, "view")


def _interfaces(info: Info) -> QuerySet:
    """Return the interfaces the user may view."""
    return Interface.objects.restrict(info.context.request.user, "view")


def _clocks(info: Info) -> QuerySet:
    """Return the clocks the user may view, with the parts of their texts."""
    clocks = models.ClockNode.objects.restrict(info.context.request.user, "view")
    return clocks.prefetch_related(_visible("device", _devices)(info), _visible("domain", _domains)(info))


def _part(row: Any, relation: str, rows: Callable[[Info], QuerySet], info: Info) -> Any:
    """Return a related object of a row, or None when it is hidden from the user.

    The hints of the ``display`` fields fetch it for all rows at once. The optimizer leaves them out where
    a query asks the same relation twice, or reaches a row again from its own related rows; then it is
    fetched here.
    """
    prefetch = _visible(relation, rows)(info)
    if not hasattr(row, prefetch.to_attr):
        prefetch_related_objects([row], prefetch)
    return getattr(row, prefetch.to_attr)


def _clock_text(clock: Any, info: Info) -> str:
    """Return the text of a clock, in which hidden parts are not named; None stands for a hidden clock."""
    if clock is None:
        return _("hidden clock")
    device = _part(clock, "device", _devices, info) or _("hidden device")
    domain = _part(clock, "domain", _domains, info) or _("hidden domain")
    return f"{device} ({domain})"


@strawberry_django.type(models.TimingDomain, fields="__all__", filters=TimingDomainFilter, pagination=True)
class TimingDomainType(PrimaryObjectType):
    """A timing domain with its clocks."""

    tenant: Annotated["TenantType", strawberry.lazy("tenancy.graphql.types")] | None

    clocks: list[Annotated["ClockNodeType", strawberry.lazy("netbox_timing.graphql.types")]]


@strawberry_django.type(models.ClockNode, fields="__all__", filters=ClockNodeFilter, pagination=True)
class ClockNodeType(PrimaryObjectType):
    """A clock with its ports and its sources."""

    device: Annotated["DeviceType", strawberry.lazy("dcim.graphql.types")] | None
    domain: Annotated["TimingDomainType", strawberry.lazy("netbox_timing.graphql.types")] | None

    ports: list[Annotated["TimingPortType", strawberry.lazy("netbox_timing.graphql.types")]]
    sources: list[Annotated["TimingSourceType", strawberry.lazy("netbox_timing.graphql.types")]]

    @strawberry_django.field(
        only=["device", "domain"],
        prefetch_related=[_visible("device", _devices), _visible("domain", _domains)],
    )
    def display(self, info: Info) -> str:
        """Return the device and the domain of the clock."""
        return _clock_text(self, info)


@strawberry_django.type(models.TimingPort, fields="__all__", filters=TimingPortFilter, pagination=True)
class TimingPortType(NetBoxObjectType):
    """A timing port with the sources that receive on it and those that take time from it."""

    clock: Annotated["ClockNodeType", strawberry.lazy("netbox_timing.graphql.types")] | None
    interface: Annotated["InterfaceType", strawberry.lazy("dcim.graphql.types")] | None
    ip_address: Annotated["IPAddressType", strawberry.lazy("ipam.graphql.types")] | None

    sources: list[Annotated["TimingSourceType", strawberry.lazy("netbox_timing.graphql.types")]]
    downstream_sources: list[Annotated["TimingSourceType", strawberry.lazy("netbox_timing.graphql.types")]]

    @strawberry_django.field(
        only=["clock", "interface"],
        prefetch_related=[_visible("clock", _clocks), _visible("interface", _interfaces)],
    )
    def display(self, info: Info) -> str:
        """Return the clock and the interface of the port."""
        clock = _clock_text(_part(self, "clock", _clocks, info), info)
        return f"{clock} {_part(self, 'interface', _interfaces, info) or _('hidden interface')}"


@strawberry_django.type(models.TimingSource, fields="__all__", filters=TimingSourceFilter, pagination=True)
class TimingSourceType(NetBoxObjectType):
    """A timing source with its clock and the two ports it joins."""

    clock: Annotated["ClockNodeType", strawberry.lazy("netbox_timing.graphql.types")] | None
    port: Annotated["TimingPortType", strawberry.lazy("netbox_timing.graphql.types")] | None
    upstream: Annotated["TimingPortType", strawberry.lazy("netbox_timing.graphql.types")] | None

    @strawberry_django.field(only=["clock", "rank"], prefetch_related=[_visible("clock", _clocks)])
    def display(self, info: Info) -> str:
        """Return the clock and the rank of the source."""
        return f"{_clock_text(_part(self, 'clock', _clocks, info), info)} rank {self.rank}"
