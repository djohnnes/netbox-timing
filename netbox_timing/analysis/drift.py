"""The drift check: a list of observed port states is compared with the plan. Nothing is stored."""

import json
from collections import defaultdict
from collections.abc import Collection, Iterable
from dataclasses import dataclass

from dcim.models import Device, Interface
from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _
from users.models import User

from ..choices import ClockStatusChoices, PortStateChoices
from ..models import ClockNode, TimingDomain, TimingPort, TimingSource
from ..profiles import FREE_RUNNING_ROLES, TRANSPARENT_ROLES
from ..reading import with_related
from .chain import SourcePlan

REQUIRED_KEYS = ("device", "interface", "domain_number", "state")
PARENT_KEYS = ("parent_device", "parent_interface")


@dataclass(frozen=True)
class DriftEntry:
    """One entry of the list, that is one PTP port as the network reports it.

    Attributes:
        position: the place of the entry in the list, starting at 1; messages name it.
        device: name of the device.
        interface: name of the interface.
        domain_number: PTP domain number.
        state: a value of ``PortStateChoices``.
        parent_device: name of the parent's device; only in state ``slave``.
        parent_interface: name of the parent's interface; only in state ``slave``.

    """

    position: int
    device: str
    interface: str
    domain_number: int
    state: str
    parent_device: str | None = None
    parent_interface: str | None = None


@dataclass(frozen=True)
class DriftClock:
    """One active clock in the result.

    Attributes:
        clock: the clock.
        rank: the rank of the source it follows, or None when it follows none of its plan.
        entries: the entries of the list that belong to the clock.

    """

    clock: ClockNode
    rank: int | None = None
    entries: tuple[DriftEntry, ...] = ()


@dataclass(frozen=True)
class DriftNotJudged:
    """An entry for a port whose clock the check does not judge.

    Attributes:
        entry: the entry.
        clock: the clock of the port.
        reason: why the clock is not judged, for example because it is only planned.

    """

    entry: DriftEntry
    clock: ClockNode
    reason: str


@dataclass(frozen=True)
class DriftResult:
    """The outcome of a drift check; every judged clock is in exactly one of the first five groups.

    The groups hold only clocks, and entries for rows, that the user may view.

    Attributes:
        primary: clocks that follow their rank 1 source.
        fallback: clocks that follow a source of a higher rank.
        not_in_plan: clocks that follow a parent that is not in their source plan.
        no_slave_port: clocks with entries, but without a port in state ``slave``.
        no_entries: clocks without entries.
        unknown_entries: entries whose device, interface or port is not in the plan.
        not_judged: entries for ports of clocks that are in none of the groups.
        ignored: number of entries with another domain number.
        hidden_rows: True when rows the user may not view took part or entries for them were left out.

    """

    primary: tuple[DriftClock, ...] = ()
    fallback: tuple[DriftClock, ...] = ()
    not_in_plan: tuple[DriftClock, ...] = ()
    no_slave_port: tuple[DriftClock, ...] = ()
    no_entries: tuple[DriftClock, ...] = ()
    unknown_entries: tuple[DriftEntry, ...] = ()
    not_judged: tuple[DriftNotJudged, ...] = ()
    ignored: int = 0
    hidden_rows: bool = False


def load_text(text: str | bytes) -> object:
    """Return the data of an uploaded file or pasted text; text that is not JSON raises ``ValidationError``.

    Text above the size that NetBox accepts for a request is refused before it is read.
    """
    limit = settings.DATA_UPLOAD_MAX_MEMORY_SIZE
    size = len(text if isinstance(text, bytes) else text.encode(errors="surrogatepass"))
    if limit is not None and size > limit:
        raise ValidationError(
            _("The list has %(size)d bytes; NetBox accepts at most %(limit)d."), params={"size": size, "limit": limit}
        )
    try:
        return json.loads(text)
    except (ValueError, RecursionError) as error:
        raise ValidationError(_("The text is not valid JSON.")) from error


def _is_text(value: object) -> bool:
    """Return True for a text that the database can look for: no null character and no half of a character pair."""
    if not isinstance(value, str) or "\x00" in value:
        return False
    try:
        value.encode()
    except UnicodeEncodeError:
        return False
    return True


def _entry_problems(item: object) -> list[str]:
    """Return what is wrong with one entry of the list; an empty list means that it can be read."""
    if not isinstance(item, dict):
        return [_("it is not an object with the keys of an entry")]
    is_slave = item.get("state") == PortStateChoices.SLAVE
    expected = REQUIRED_KEYS + (PARENT_KEYS if is_slave else ())
    problems = [_("the key %(key)s is missing") % {"key": key} for key in expected if key not in item]
    for key in item:
        if key in PARENT_KEYS:
            if not is_slave:
                problems.append(_("the key %(key)s belongs only to an entry with state slave") % {"key": key})
        elif key not in REQUIRED_KEYS:
            problems.append(_("the key %(key)s is unknown") % {"key": ascii(key)})
    problems += [
        _("%(key)s is not a text") % {"key": key}
        for key in expected
        if key in item and key != "domain_number" and not _is_text(item[key])
    ]
    number = item.get("domain_number", 0)
    if isinstance(number, bool) or not isinstance(number, int):
        problems.append(_("domain_number is not a whole number"))
    state = item.get("state")
    if _is_text(state) and state not in PortStateChoices.values():
        problems.append(
            _("the state %(state)s is unknown; it has to be one of %(states)s")
            % {"state": state, "states": ", ".join(PortStateChoices.values())}
        )
    return problems


def _refuse(errors: Collection[str]) -> None:
    """Raise all messages in one ``ValidationError`` when there are any."""
    if errors:
        raise ValidationError(list(errors))


def _positions(entries: Iterable[DriftEntry]) -> str:
    """Return the places of several entries as one enumeration."""
    return ", ".join(str(entry.position) for entry in entries)


def parse_entries(data: object) -> list[DriftEntry]:
    """Return the entries of a list as read from JSON.

    Data that is not a list of entries, a missing or unknown key, a value of the wrong type, an
    unknown state, a parent in an entry that is not ``slave``, and two entries for the same device,
    interface and domain number raise ``ValidationError``; its messages name the entries.
    """
    if not isinstance(data, list):
        raise ValidationError(_("The data is not a list of entries."))
    entries = []
    errors = []
    for position, item in enumerate(data, start=1):
        problems = _entry_problems(item)
        if problems:
            errors.append(
                _("Entry %(position)d: %(problems)s.") % {"position": position, "problems": "; ".join(problems)}
            )
        else:
            entries.append(DriftEntry(position=position, **item))
    _refuse(errors)
    same = defaultdict(list)
    for entry in entries:
        same[entry.device, entry.interface, entry.domain_number].append(entry)
    _refuse(
        [
            _("Entries %(positions)s name the same device, interface and domain number.")
            % {"positions": _positions(group)}
            for group in same.values()
            if len(group) > 1
        ]
    )
    return entries


class _AmbiguousName(Exception):
    """A device or interface name fits several rows the user may view; the text says which."""


def _visible_ids(model: type[Device] | type[Interface], user: User | None, ids: Collection[int]) -> set[int]:
    """Return those of the given IDs whose rows the user may view; without a user these are all."""
    if user is None:
        return set(ids)
    return set(model.objects.restrict(user, "view").filter(pk__in=ids).order_by().values_list("pk", flat=True))


@dataclass(frozen=True)
class _Meaning:
    """What the names of a device and an interface mean.

    Attributes:
        interfaces: the interface; none when no row has these names. Several only when the names fit
            several rows and the user may view none of them, which no message may tell.
        hidden: True when the names stand for a row the user may not view.

    """

    interfaces: tuple[Interface, ...] = ()
    hidden: bool = False


class _Names:
    """The devices and interfaces a list names, read at once.

    A device name means the clock of the domain on a device with this name, or else the only device
    with it. An interface is looked for on the device itself first and then on the other members of
    its virtual chassis. The CSV import finds rows in the same way, with the functions of ``lookup``.

    Rows the user may view go before the others, and only a clash among them is reported.
    """

    def __init__(self, plan: SourcePlan, names: Collection[tuple[str, str]], user: User | None = None) -> None:
        """Read every device and interface that the pairs of names can mean, and which the user may view."""
        self.devices: dict[str, list[Device]] = defaultdict(list)
        for device in Device.objects.filter(name__in={device for device, _interface in names}):
            self.devices[device.name].append(device)
        # Device ID -> True when the user may view the clock of the domain on this device.
        self.with_clock = {clock.device_id: plan.is_visible(clock) for clock in plan.clocks.values()}
        found = [device for devices in self.devices.values() for device in devices]
        chassis = {device.virtual_chassis_id for device in found if device.virtual_chassis_id is not None}
        self.by_device: dict[tuple[int, str], Interface] = {}
        self.by_chassis: dict[tuple[int, str], list[Interface]] = defaultdict(list)
        members = Device.objects.filter(virtual_chassis__in=chassis).order_by().values_list("pk", flat=True)
        interfaces = Interface.objects.filter(
            name__in={interface for _device, interface in names}, device__in={*members, *(row.pk for row in found)}
        )
        for interface in with_related(interfaces.order_by("pk"), "device"):
            self.by_device[interface.device_id, interface.name] = interface
            if interface.device.virtual_chassis_id is not None:
                self.by_chassis[interface.device.virtual_chassis_id, interface.name].append(interface)
        self.seen_devices = _visible_ids(Device, user, {device.pk for device in found})
        self.seen_interfaces = _visible_ids(Interface, user, {row.pk for row in self.by_device.values()})

    def _candidates(self, name: str) -> list[Device]:
        """Return the device a name means, or none; several only when the user may view none of them."""
        # A device without a name has none that could be written here.
        devices = self.devices.get(name, []) if name else []
        with_clock = [device for device in devices if device.pk in self.with_clock]
        seen = [device for device in with_clock if self.with_clock[device.pk]]
        if len(seen) > 1:
            raise _AmbiguousName(_("several clocks of the domain are on devices named %(name)s") % {"name": name})
        if seen:
            return seen
        meant = with_clock or devices
        seen = [device for device in meant if device.pk in self.seen_devices]
        if len(seen) > 1:
            raise _AmbiguousName(_("several devices are named %(name)s") % {"name": name})
        return seen or meant

    def _interfaces(self, device: Device, name: str) -> list[Interface]:
        """Return the interface a name means on a device, or none; several only as for devices."""
        own = self.by_device.get((device.pk, name))
        if own is not None:
            return [own]
        if device.virtual_chassis_id is None:
            return []
        others = self.by_chassis.get((device.virtual_chassis_id, name), [])
        seen = [interface for interface in others if interface.pk in self.seen_interfaces]
        if len(seen) > 1 and (device.pk in self.seen_devices or self.with_clock.get(device.pk)):
            raise _AmbiguousName(
                _("several members of the virtual chassis of %(device)s have an interface named %(name)s")
                % {"device": device.name, "name": name}
            )
        return seen or others

    def meaning(self, device_name: str, interface_name: str) -> _Meaning:
        """Return what a pair of names means; names that fit several visible rows raise ``_AmbiguousName``."""
        devices = self._candidates(device_name)
        interfaces = {row.pk: row for device in devices for row in self._interfaces(device, interface_name)}
        hidden = any(device.pk not in self.seen_devices for device in devices) or any(
            pk not in self.seen_interfaces for pk in interfaces
        )
        return _Meaning(interfaces=tuple(interfaces.values()), hidden=hidden)


@dataclass(frozen=True)
class _Match:
    """What an entry means in the plan.

    Attributes:
        entry: the entry.
        port: the port it is for, or None when the plan has none or the names do not say which.
        parents: the IDs of the interfaces its parent can be; more than one only when the user may view none.
        hidden: True when the entry is for a device, interface, port or clock that the user may not view.

    """

    entry: DriftEntry
    port: TimingPort | None
    parents: frozenset[int]
    hidden: bool


def _match_entries(
    plan: SourcePlan, domain: TimingDomain, entries: Collection[DriftEntry], user: User | None
) -> list[_Match]:
    """Find the port and the parent of every entry.

    A name that fits several rows and two entries that mean one port raise ``ValidationError``, but
    only when the user may view these rows. The others are marked as hidden.
    """
    pairs = {(entry.device, entry.interface) for entry in entries}
    pairs |= {
        (entry.parent_device, entry.parent_interface)
        for entry in entries
        if entry.parent_device is not None and entry.parent_interface is not None
    }
    names = _Names(plan, pairs, user)
    ports = {}
    for port in with_related(TimingPort.objects.filter(clock__in=plan.clocks).order_by("pk"), "interface__device"):
        port.clock = plan.clocks[port.clock_id]
        ports[port.interface_id] = port
    matches = []
    errors = []
    for entry in entries:
        parent = _Meaning()
        try:
            own = names.meaning(entry.device, entry.interface)
            if entry.parent_device is not None and entry.parent_interface is not None:
                parent = names.meaning(entry.parent_device, entry.parent_interface)
        except _AmbiguousName as error:
            errors.append(_("Entry %(position)d: %(problems)s.") % {"position": entry.position, "problems": str(error)})
            continue
        found = ports.get(own.interfaces[0].pk) if len(own.interfaces) == 1 else None
        matches.append(
            _Match(
                entry=entry,
                port=found,
                parents=frozenset(interface.pk for interface in parent.interfaces),
                hidden=own.hidden or (found is not None and bool(plan.hidden_of([found, found.clock]))),
            )
        )
    same = defaultdict(list)
    for match in matches:
        if match.port is not None and not match.hidden:
            same[match.port.pk].append(match.entry)
    errors += [
        _("Entries %(positions)s name the same port.") % {"positions": _positions(group)}
        for group in same.values()
        if len(group) > 1
    ]
    _refuse(errors)
    return matches


def _expected_parent(plan: SourcePlan, source: TimingSource) -> int | None:
    """Return the ID of the interface a slave port reports as its parent when it follows a source.

    Transparent clocks are never a parent; behind them stands the port of the first other clock on
    their primary chain. None means that their chain reaches no such clock.
    """
    if source.upstream.clock.role not in TRANSPARENT_ROLES:
        return source.upstream.interface_id
    for link in plan.primary_chain(source.upstream.clock_id).sources:
        if link.upstream.clock.role not in TRANSPARENT_ROLES:
            return link.upstream.interface_id
    return None


def _reason_not_judged(clock: ClockNode) -> str | None:
    """Return why the check does not judge a clock, or None when it does."""
    if clock.status != ClockStatusChoices.ACTIVE:
        return _("The clock is not active; its status is %(status)s") % {"status": clock.get_status_display()}
    if clock.role in TRANSPARENT_ROLES:
        return _("A transparent clock has no port state")
    if clock.role in FREE_RUNNING_ROLES:
        return _("A grandmaster follows no other clock")
    if clock.primary_reference:
        return _("The clock has its own primary reference")
    return None


def _followed_rank(plan: SourcePlan, clock: ClockNode, slaves: Collection[_Match]) -> int | None:
    """Return the lowest rank of the sources that the slave ports of a clock follow, or None."""
    parents: dict[int, set[int]] = defaultdict(set)
    for match in slaves:
        if match.port is not None:
            parents[match.port.pk] |= match.parents
    for source in plan.sources[clock.pk]:
        if source.port_id in parents and _expected_parent(plan, source) in parents[source.port_id]:
            return source.rank
    return None


def compare(domain: TimingDomain, data: object, user: User | None, plan: SourcePlan | None = None) -> DriftResult:
    """Compare a list as read from JSON with the plan of a domain.

    Args:
        domain: the domain to be compared.
        data: the list; ``parse_entries`` checks it first.
        user: who asks; None stands for the plan itself, without any view permission.
        plan: the source plan of the domain, read for the same user, when the caller has it already.

    Besides the errors of ``parse_entries``, a device or interface name that fits several and two
    entries that match one port raise ``ValidationError``, as far as the user may view these rows.

    """
    entries = parse_entries(data)
    own = [entry for entry in entries if entry.domain_number == domain.domain_number]
    plan = plan or SourcePlan.for_domain(domain, user)
    matches = _match_entries(plan, domain, own, user)

    by_clock: dict[int, list[_Match]] = defaultdict(list)
    unknown = []
    not_judged = []
    for match in matches:
        if match.port is None:
            if not match.hidden:
                unknown.append(match.entry)
            continue
        clock = match.port.clock
        by_clock[clock.pk].append(match)
        reason = _reason_not_judged(clock)
        if reason is not None and not match.hidden:
            not_judged.append(DriftNotJudged(entry=match.entry, clock=clock, reason=reason))

    groups: dict[str, list[DriftClock]] = defaultdict(list)
    for pk, clock in plan.clocks.items():
        if _reason_not_judged(clock) is not None or not plan.is_visible(clock):
            continue
        reported = by_clock.get(pk, [])
        slaves = [match for match in reported if match.entry.state == PortStateChoices.SLAVE]
        rank = _followed_rank(plan, clock, slaves)
        if not reported:
            group = "no_entries"
        elif not slaves:
            group = "no_slave_port"
        elif rank is None:
            group = "not_in_plan"
        else:
            group = "primary" if rank == 1 else "fallback"
        visible = tuple(match.entry for match in reported if not match.hidden)
        groups[group].append(DriftClock(clock=clock, rank=rank, entries=visible))
    return DriftResult(
        **{name: tuple(clocks) for name, clocks in groups.items()},
        unknown_entries=tuple(unknown),
        not_judged=tuple(not_judged),
        ignored=len(entries) - len(own),
        hidden_rows=plan.has_hidden_rows or any(match.hidden for match in matches),
    )
