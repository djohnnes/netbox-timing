"""Rules 6 to 8, and rule 11 for ports: interface, master_only, intervals, address and quality levels.

Every check reads the clock and the domain from ``port.clock``, so a caller can judge a stored port
against a clock whose changes are not stored yet. An error belongs to the field of the port it is about.
"""

from copy import copy

from dcim.models import Interface
from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from utilities.exceptions import AbortRequest

from .. import lookup
from ..models import ClockNode, TimingPort
from ..profiles import (
    INTERVAL_DELAY_MECHANISMS,
    INTERVAL_FIELDS,
    INTERVAL_RANGES,
    MASTER_ONLY,
    MULTICAST_ADDRESS_PROFILES,
    PORT_LOCAL_PRIORITY_PROFILES,
    QUALITY_LEVELS,
    SINGLE_PORT_ROLES,
    TRANSPORT_IP_VERSIONS,
)
from .base import stored

# Also the answer when the database refuses the second of two that are stored at the same moment.
DUPLICATE_PORT = gettext_lazy("The clock already has a port on this interface.")


def validate(port: TimingPort) -> None:
    """Run every check of a port; the first that fails raises ``ValidationError``.

    The empty values the profile prescribes have been filled before.
    """
    check_unique(port)
    check_frozen_fields(port)
    check_interface(port)
    check_master_only(port)
    check_single_port(port)
    check_profile_fields(port)
    check_intervals(port)
    check_ip_address(port)
    check_quality_levels(port)


def refuse_on_save(port: TimingPort) -> None:
    """Judge again, behind the lock of the domain, what other rows of the plan can have changed since ``validate``.

    These are the other ports and the sources, the role of the clock and the SyncE option of the
    domain. A clock without ports can also have moved to another device or domain; then nothing the
    port was filled and validated with holds, and it is refused. Interfaces and addresses are changed
    in NetBox without the plugin. A second port of the clock on the interface is left to the
    constraint of the database. A refusal raises ``AbortRequest``, which
    the pages and the REST API turn into a message. Returns None.
    """
    if port.clock_id is None:
        return
    clock = ClockNode.objects.select_related("domain").filter(pk=port.clock_id).order_by("pk").first()
    if clock is None:
        raise AbortRequest(_("The clock of the port no longer exists."))
    if _place(clock) != _place(port.clock):
        raise AbortRequest(_("The clock of the port was moved at the same time. Please try again."))
    judged = copy(port)
    judged.clock = clock
    try:
        check_unique_in_domain(judged)
        check_frozen_fields(judged)
        check_master_only(judged)
        check_single_port(judged)
        check_quality_levels(judged)
    except ValidationError as error:
        raise AbortRequest(" ".join(error.messages)) from error


def _place(clock: ClockNode) -> tuple[object, ...]:
    """Return the device of a clock, and its domain with the values that are fixed while the domain has clocks."""
    domain = clock.domain
    return clock.device_id, domain.pk, domain.profile, domain.transport, domain.delay_mechanism


def check_unique(port: TimingPort) -> None:
    """Refuse a second port of the clock on the interface, and a second port of the domain on it.

    Both are checked by queries of their own (rule 6). Returns None.
    """
    others = TimingPort.objects.filter(interface_id=port.interface_id).exclude(pk=port.pk)
    if others.filter(clock_id=port.clock_id).exists():
        raise ValidationError({"interface": DUPLICATE_PORT})
    check_unique_in_domain(port)


def check_unique_in_domain(port: TimingPort) -> None:
    """Refuse a port on an interface that has a port of another clock of the domain (rule 6). Returns None."""
    others = TimingPort.objects.filter(interface_id=port.interface_id, clock__domain_id=port.clock.domain_id)
    if others.exclude(clock_id=port.clock_id).exclude(pk=port.pk).exists():
        raise ValidationError(
            {"interface": _("Another clock of the same domain already has a port on this interface.")}
        )


def is_in_use(port: TimingPort) -> bool:
    """Return True when a source receives on the stored port or takes time from it."""
    return port.sources.exists() or port.downstream_sources.exists()


def check_frozen_fields(port: TimingPort) -> None:
    """Refuse a changed clock or interface while a source uses the port, at either end (rule 11). Returns None."""
    before = stored(port)
    if before is None:
        return
    errors = {}
    if before.clock_id != port.clock_id:
        errors["clock"] = _("The clock cannot change while a source uses the port.")
    if before.interface_id != port.interface_id:
        errors["interface"] = _("The interface cannot change while a source uses the port.")
    if errors and is_in_use(before):
        raise ValidationError(errors)


def check_interface(port: TimingPort) -> None:
    """Refuse an interface for which ``interface_problem`` gives a reason (rule 6). Returns None."""
    if problem := interface_problem(port):
        raise ValidationError({"interface": problem})


def check_master_only(port: TimingPort) -> None:
    """Refuse a ``master_only`` value the role does not allow, or yes on a receiving port (rule 6). Returns None."""
    clock = port.clock
    if port.master_only and clock.slave_only:
        raise ValidationError({"master_only": _("A port of a slave-only clock cannot be master only.")})
    allowed = MASTER_ONLY.get((clock.domain.profile, clock.role))
    if allowed is not None and port.master_only != allowed:
        message = (
            _("A port of a clock with the role %(role)s has to be master only under %(profile)s.")
            if allowed
            else _("A port of a clock with the role %(role)s cannot be master only.")
        )
        params = {"role": clock.get_role_display(), "profile": clock.domain.get_profile_display()}
        raise ValidationError({"master_only": message % params})
    if port.master_only and port.pk is not None and port.sources.exists():
        raise ValidationError(
            {"master_only": _("The port cannot be master only while it is the receiving port of a source.")}
        )


def check_single_port(port: TimingPort) -> None:
    """Refuse a second port of a clock whose role has one port only (rule 6). Returns None."""
    if port.clock.role not in SINGLE_PORT_ROLES:
        return
    if TimingPort.objects.filter(clock_id=port.clock_id).exclude(pk=port.pk).exists():
        role = port.clock.get_role_display()
        raise ValidationError({"clock": _("A clock with the role %(role)s has one port only.") % {"role": role}})


def check_profile_fields(port: TimingPort) -> None:
    """Refuse a local priority or a multicast address under a profile that does not know it. Returns None."""
    domain = port.clock.domain
    params = {"profile": domain.get_profile_display()}
    errors = {}
    if port.local_priority is not None and domain.profile not in PORT_LOCAL_PRIORITY_PROFILES:
        errors["local_priority"] = _("A port has no local priority under %(profile)s.") % params
    if port.multicast_address and domain.profile not in MULTICAST_ADDRESS_PROFILES:
        errors["multicast_address"] = _("A port has no multicast address under %(profile)s.") % params
    if errors:
        raise ValidationError(errors)


def check_intervals(port: TimingPort) -> None:
    """Refuse a message interval that the profile or the delay mechanism does not allow (rule 7). Returns None."""
    domain = port.clock.domain
    ranges = INTERVAL_RANGES.get(domain.profile, {})
    errors = {}
    for field in INTERVAL_FIELDS:
        value = getattr(port, field)
        if value is None:
            continue
        mechanism = INTERVAL_DELAY_MECHANISMS.get(field, domain.delay_mechanism)
        if mechanism != domain.delay_mechanism:
            errors[field] = _("This interval is not used with the delay mechanism %(mechanism)s.") % {
                "mechanism": domain.get_delay_mechanism_display()
            }
        elif field in ranges and not ranges[field][0] <= value <= ranges[field][1]:
            low, high = ranges[field]
            message = (
                _("Under %(profile)s the value has to be %(low)s.")
                if low == high
                else _("Under %(profile)s the value has to be from %(low)s to %(high)s.")
            )
            errors[field] = message % {"profile": domain.get_profile_display(), "low": low, "high": high}
    if errors:
        raise ValidationError(errors)


def check_ip_address(port: TimingPort) -> None:
    """Refuse an IP address for which ``ip_address_problem`` gives a reason (rule 8). Returns None."""
    if problem := ip_address_problem(port):
        raise ValidationError({"ip_address": problem})


def check_quality_levels(port: TimingPort) -> None:
    """Refuse quality levels without SyncE, without the domain's option or of the other option (rule 8).

    Returns None.
    """
    domain = port.clock.domain
    errors = {}
    for field in ("synce_ql_out", "synce_ql_in_expected"):
        level = getattr(port, field)
        if not level:
            continue
        if not port.synce_enabled:
            errors[field] = _("A quality level needs SyncE to be enabled on the port.")
        elif not domain.synce_option:
            errors[field] = _("A quality level needs a SyncE option on the domain.")
        elif level not in QUALITY_LEVELS[domain.synce_option]:
            errors[field] = _("%(option)s, the SyncE option of the domain, does not have this quality level.") % {
                "option": domain.get_synce_option_display()
            }
    if errors:
        raise ValidationError(errors)


def interface_problem(port: TimingPort) -> str | None:
    """Return why the interface does not belong to the clock's device or virtual chassis, or None.

    The rule and the warning about ports that were moved in NetBox share this answer.
    """
    if lookup.on_same_chassis(port.clock.device, port.interface.device):
        return None
    return _("The interface belongs neither to the device of the clock nor to a member of its virtual chassis.")


def ip_address_problem(port: TimingPort) -> str | None:
    """Return why the IP address does not fit the port, or None; a port without an address has no problem.

    The address has to be assigned to an interface of the clock's device or virtual chassis, and
    to have the family of the domain's transport. The rule and the warning about ports that were
    moved in NetBox share this answer.
    """
    address = port.ip_address
    if address is None:
        return None
    domain = port.clock.domain
    version = TRANSPORT_IP_VERSIONS.get(domain.transport)
    if version is None:
        return _("A port has an IP address only with a UDP transport.")
    interface = address.assigned_object
    if not isinstance(interface, Interface) or not lookup.on_same_chassis(port.clock.device, interface.device):
        return _(
            "The IP address is assigned neither to an interface of the clock's device "
            "nor to one of a member of its virtual chassis."
        )
    if address.family != version:
        return _("The transport %(transport)s needs an IPv%(version)s address.") % {
            "transport": domain.get_transport_display(),
            "version": version,
        }
    return None
