"""Finding devices, interfaces, clocks and ports by name.

The CSV import uses these functions, and the drift check follows the same rules for a whole list at
once. Every name is compared exactly.

No search asks for an order, because it has one result at most: the usual order of clocks, ports and
interfaces would join the tables of their devices for every name.

Each function can be given the rows the asking user may view. Then the others count as not there: a
name that only they have is unknown, and only a clash among the rows given is reported.
"""

from dcim.models import Device, Interface
from django.core.exceptions import ValidationError
from django.db.models import QuerySet
from django.utils.translation import gettext as _

from .models import ClockNode, TimingDomain, TimingPort


class NameNotFound(ValidationError):
    """No row has the name."""


class NameAmbiguous(ValidationError):
    """Several rows have the name, so it does not say which one is meant."""


def chassis_devices(device: Device) -> QuerySet[Device]:
    """Return the device and, when it is in a virtual chassis, all other members of the chassis."""
    if device.virtual_chassis_id is None:
        return Device.objects.filter(pk=device.pk)
    return Device.objects.filter(virtual_chassis_id=device.virtual_chassis_id)


def on_same_chassis(device: Device, other: Device) -> bool:
    """Return True when both are the same device or members of the same virtual chassis."""
    if device.pk == other.pk:
        return True
    return device.virtual_chassis_id is not None and device.virtual_chassis_id == other.virtual_chassis_id


def find_device(name: str, devices: QuerySet[Device] | None = None) -> Device:
    """Return the only device with this name.

    Args:
        name: the name.
        devices: the devices the asking user may view; without it every device counts.

    Raises ``NameNotFound`` when there is none and ``NameAmbiguous`` when there are several.

    """
    if not name:
        raise NameNotFound(_("A device without a name cannot be named here."))
    rows = Device.objects.all() if devices is None else devices
    found = list(rows.filter(name=name)[:2])
    if not found:
        raise NameNotFound(_("No device is named %(name)s."), params={"name": name})
    if len(found) > 1:
        raise NameAmbiguous(_("Several devices are named %(name)s."), params={"name": name})
    return found[0]


def find_clock(domain: TimingDomain, device_name: str, clocks: QuerySet[ClockNode] | None = None) -> ClockNode:
    """Return the only clock of the domain whose device has this name.

    Args:
        domain: the domain.
        device_name: the name of the device.
        clocks: the clocks the asking user may view; without it every clock counts.

    Raises ``NameNotFound`` when there is none and ``NameAmbiguous`` when there are several.

    """
    if not device_name:
        raise NameNotFound(_("A device without a name cannot be named here."))
    rows = ClockNode.objects.all() if clocks is None else clocks
    found = list(rows.filter(domain=domain, device__name=device_name).order_by()[:2])
    params = {"name": device_name, "domain": domain}
    if not found:
        raise NameNotFound(_("Domain %(domain)s has no clock on a device named %(name)s."), params=params)
    if len(found) > 1:
        raise NameAmbiguous(_("Domain %(domain)s has several clocks on devices named %(name)s."), params=params)
    return found[0]


def _own_interface(device: Device, name: str) -> Interface | None:
    """Return the interface with this name on the device itself, whoever may view it, or None.

    It goes before an interface of another member of the virtual chassis. A user who may not view it
    has to be told that the name is unknown: the interface of the other member is not the one meant.
    """
    return Interface.objects.filter(device=device, name=name).order_by("pk").first()


def _several_members(device: Device, name: str) -> NameAmbiguous:
    """Return the error for an interface name that several other members of a virtual chassis have."""
    return NameAmbiguous(
        _("Several members of the virtual chassis of %(device)s have an interface named %(name)s."),
        params={"name": name, "device": device},
    )


def find_interface(device: Device, name: str, interfaces: QuerySet[Interface] | None = None) -> Interface:
    """Return the interface with this name on the device, or else on another member of its virtual chassis.

    Args:
        device: the device.
        name: the name of the interface.
        interfaces: the interfaces the asking user may view; without it every interface counts.

    Raises ``NameNotFound`` when there is none and ``NameAmbiguous`` when it is not on the device
    itself but on several other members.

    """
    rows = Interface.objects.all() if interfaces is None else interfaces
    own = _own_interface(device, name)
    if own is not None:
        found = list(rows.filter(pk=own.pk).order_by())
    else:
        found = list(rows.filter(device__in=chassis_devices(device), name=name).order_by()[:2])
    if not found:
        raise NameNotFound(
            _("Neither %(device)s nor its virtual chassis has an interface named %(name)s."),
            params={"name": name, "device": device},
        )
    if len(found) > 1:
        raise _several_members(device, name)
    return found[0]


def find_port(clock: ClockNode, interface_name: str, ports: QuerySet[TimingPort] | None = None) -> TimingPort:
    """Return the port of the clock on the interface with this name.

    The interface is the one on the device of the clock, or else one on another member of its virtual
    chassis on which the clock has a port.

    Args:
        clock: the clock.
        interface_name: the name of the interface.
        ports: the ports the asking user may view; without it every port counts.

    Raises ``NameNotFound`` when there is no such port and ``NameAmbiguous`` when the clock has ports
    on interfaces with this name of several other members.

    """
    rows = (TimingPort.objects.all() if ports is None else ports).filter(clock=clock)
    own = _own_interface(clock.device, interface_name)
    if own is not None:
        rows = rows.filter(interface=own)
    else:
        rows = rows.filter(interface__device__in=chassis_devices(clock.device), interface__name=interface_name)
    found = list(rows.order_by()[:2])
    if not found:
        raise NameNotFound(
            _("Clock %(clock)s has no port on interface %(name)s."), params={"clock": clock, "name": interface_name}
        )
    if len(found) > 1:
        raise _several_members(clock.device, interface_name)
    return found[0]
