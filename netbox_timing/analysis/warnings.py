"""Warnings about a plan. They are computed when they are read and never refuse anything."""

from collections import defaultdict
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass
from itertools import combinations

from circuits.choices import VirtualCircuitTerminationRoleChoices
from circuits.models import VirtualCircuitTermination
from dcim.models import Interface
from dcim.utils import decompile_path_node
from django.contrib.contenttypes.models import ContentType
from django.contrib.contenttypes.prefetch import GenericPrefetch
from django.db.models import prefetch_related_objects
from django.utils.translation import gettext as _
from users.models import User

from ..choices import BudgetStateChoices, ClockStatusChoices, ProfileChoices, RoleChoices, WarningChoices
from ..models import ClockNode, TimingDomain, TimingPort, TimingSource
from ..profiles import (
    COMPARED_FIELDS,
    GRANDMASTER_ROLES,
    HIGHEST_CLASS_OF_INTENDED_EQUALITY,
    QUALITY_LEVELS,
    T_GM_REFERENCE_VALUES,
    UNRANKED_QUALITY_LEVELS,
)
from ..reading import sorted_ports, with_related
from ..rules.port import interface_problem, ip_address_problem
from ..utils import format_hex
from .budget import BudgetResult, has_budget, judge_chain
from .chain import SourcePlan
from .wording import PlanText

JUDGED_STATUSES = frozenset({ClockStatusChoices.PLANNED, ClockStatusChoices.ACTIVE})


@dataclass(frozen=True)
class TimingWarning:
    """One warning.

    Attributes:
        code: a value of ``WarningChoices``.
        message: the condition in words; a ``PlanText`` has a short wording for the pages of one domain.
        clocks: the clocks the warning is about; for a source, the receiving clock first.
        ports: the ports the warning is about.
        source: the source the warning is about, or None.
        neutral: True for a line that says "not judged" and is no warning in itself.

    """

    code: str
    message: str
    clocks: tuple[ClockNode, ...]
    ports: tuple[TimingPort, ...] = ()
    source: TimingSource | None = None
    neutral: bool = False

    @property
    def label(self) -> str:
        """Return the name of the kind of warning."""
        return str(dict(WarningChoices).get(self.code, self.code))

    @property
    def objects(self) -> tuple[ClockNode | TimingPort | TimingSource, ...]:
        """Return every row the warning names; a user sees the warning only if they may view all of them."""
        return (*self.clocks, *self.ports, *((self.source,) if self.source is not None else ()))

    def concerns(self, clock_ids: Collection[int], port_ids: Collection[int] = ()) -> bool:
        """Return True when the warning is about one of these clocks or ports."""
        return any(clock.pk in clock_ids for clock in self.clocks) or any(port.pk in port_ids for port in self.ports)


@dataclass(frozen=True)
class WarningReport:
    """The warnings about a domain that a user may see.

    Attributes:
        warnings: the warnings whose rows the user may all view, in the order of ``WarningChoices``.
        hidden: True when at least one warning was left out because it names a row the user may not view.

    """

    warnings: tuple[TimingWarning, ...] = ()
    hidden: bool = False


# Role of a virtual circuit termination -> role of the terminations it is connected to.
_PEER_ROLES = {
    VirtualCircuitTerminationRoleChoices.ROLE_PEER: VirtualCircuitTerminationRoleChoices.ROLE_PEER,
    VirtualCircuitTerminationRoleChoices.ROLE_HUB: VirtualCircuitTerminationRoleChoices.ROLE_SPOKE,
    VirtualCircuitTerminationRoleChoices.ROLE_SPOKE: VirtualCircuitTerminationRoleChoices.ROLE_HUB,
}


def _join(texts: Collection[str]) -> str:
    """Return texts as one enumeration."""
    return ", ".join(texts)


def _source_warning(code: str, message: str, source: TimingSource, neutral: bool = False) -> TimingWarning:
    """Return a warning about a source; it names the clocks and ports at both ends."""
    return TimingWarning(
        code=code,
        message=message,
        clocks=(source.clock, source.upstream.clock),
        ports=(source.port, source.upstream),
        source=source,
        neutral=neutral,
    )


def _equal_grandmasters(domain: TimingDomain, clocks: Collection[ClockNode]) -> Iterator[TimingWarning]:
    """Yield a warning for each pair of grandmasters that the transmitted values do not tell apart."""
    fields = COMPARED_FIELDS.get(domain.profile)
    if fields is None:
        return
    groups: dict[tuple[int, ...], list[ClockNode]] = defaultdict(list)
    for clock in clocks:
        values = tuple(getattr(clock, field) for field in fields)
        if clock.role in GRANDMASTER_ROLES and None not in values:
            groups[values].append(clock)
    names = _join([str(ClockNode._meta.get_field(field).verbose_name) for field in fields])
    for group in groups.values():
        for one, other in combinations(group, 2):
            text = _(
                "%(one)s and %(other)s have the same values in the fields that clocks compare (%(fields)s), "
                "so these values prefer neither. The ranks of the plan are not part of that comparison."
            )
            if one.role == RoleChoices.T_GM and one.clock_class <= HIGHEST_CLASS_OF_INTENDED_EQUALITY:
                intended = _(
                    "This may be intended: if the local priorities are equal too, each clock follows the nearest T-GM."
                )
                text = f"{text} {intended}"
            message = PlanText.fill(text, one=one, other=other, fields=names)
            yield TimingWarning(code=WarningChoices.EQUAL_GRANDMASTERS, message=message, clocks=(one, other))


def _unusual_quality(clocks: Collection[ClockNode]) -> Iterator[TimingWarning]:
    """Yield a warning for each T-GM whose accuracy or variance is not the recommended one of its reference."""
    for clock in clocks:
        recommended = T_GM_REFERENCE_VALUES.get(clock.primary_reference)
        if clock.role != RoleChoices.T_GM or recommended is None:
            continue
        differences = []
        for field, digits in (("clock_accuracy", 2), ("offset_scaled_log_variance", 4)):
            value = getattr(clock, field)
            if value is not None and value != recommended[field]:
                differences.append(
                    _("%(field)s %(value)s instead of %(recommended)s")
                    % {
                        "field": ClockNode._meta.get_field(field).verbose_name,
                        "value": format_hex(value, digits),
                        "recommended": format_hex(recommended[field], digits),
                    }
                )
        if differences:
            message = PlanText.fill(
                _("%(clock)s does not have the values recommended for %(reference)s: %(differences)s."),
                clock=clock,
                reference=clock.get_primary_reference_display(),
                differences=_join(differences),
            )
            yield TimingWarning(code=WarningChoices.UNUSUAL_QUALITY, message=message, clocks=(clock,))


def _synce_missing(domain: TimingDomain, sources: Collection[TimingSource]) -> Iterator[TimingWarning]:
    """Yield a warning for each rank 1 source of a G.8275.1 domain that has a port without SyncE."""
    if domain.profile != ProfileChoices.G8275_1:
        return
    for source in sources:
        without = [port for port in (source.port, source.upstream) if not port.synce_enabled]
        if without:
            message = PlanText.fill(
                _("%(source)s: SyncE is not enabled on %(ports)s, but the profile relies on physical layer frequency."),
                source=source,
                ports=PlanText.list_rows(without),
            )
            yield _source_warning(WarningChoices.SYNCE_MISSING, message, source)


def _reached_interfaces(sources: Collection[TimingSource]) -> dict[int, set[int] | None]:
    """Return what ``Interface.connected_endpoints`` says about the receiving interfaces, by interface ID.

    The value holds the IDs of the interfaces among the connected endpoints, or is None when there
    is no endpoint at all. NetBox's property reads one interface at a time; this reads all at once.
    """
    interfaces = Interface.objects.filter(pk__in={source.port.interface_id for source in sources}).order_by()
    interface_type = ContentType.objects.get_for_model(Interface).pk
    reached: dict[int, set[int] | None] = {}
    circuits = []
    for interface in interfaces.prefetch_related("_path", "virtual_circuit_termination"):
        if interface.is_virtual and hasattr(interface, "virtual_circuit_termination"):
            circuits.append(interface.virtual_circuit_termination)
            continue
        path = interface._path
        ends = [decompile_path_node(node) for node in path.path[-1]] if path and path.is_complete else []
        reached[interface.pk] = {pk for type_id, pk in ends if type_id == interface_type} if ends else None
    if circuits:
        # The endpoints of a virtual circuit are its other terminations and never an interface.
        ends_of = defaultdict(list)
        for end in VirtualCircuitTermination.objects.filter(
            virtual_circuit__in={termination.virtual_circuit_id for termination in circuits}
        ):
            ends_of[end.virtual_circuit_id].append(end)
        for termination in circuits:
            peers = [
                end
                for end in ends_of[termination.virtual_circuit_id]
                if end.pk != termination.pk and end.role == _PEER_ROLES.get(termination.role)
            ]
            reached[termination.interface_id] = set() if peers else None
    return reached


def _hop_without_ptp(domain: TimingDomain, sources: Collection[TimingSource]) -> Iterator[TimingWarning]:
    """Yield a warning for each rank 1 source of a G.8275.1 domain whose cabling leads elsewhere.

    A receiving interface without a connected endpoint gives a neutral line instead.
    """
    if domain.profile != ProfileChoices.G8275_1 or not sources:
        return
    reached = _reached_interfaces(sources)
    for source in sources:
        ends = reached.get(source.port.interface_id)
        names = {"source": source, "port": source.port, "upstream": source.upstream}
        if ends is None:
            message = PlanText.fill(
                _("%(source)s: not judged, because NetBox has no complete cable path from %(port)s."), **names
            )
            yield _source_warning(WarningChoices.HOP_WITHOUT_PTP, message, source, neutral=True)
        elif source.upstream.interface_id not in ends:
            message = PlanText.fill(
                _(
                    "%(source)s: the cabling in NetBox does not connect %(port)s to %(upstream)s, "
                    "so something between them is not in the timing plan."
                ),
                **names,
            )
            yield _source_warning(WarningChoices.HOP_WITHOUT_PTP, message, source)


def _quality_too_low(domain: TimingDomain, sources: Collection[TimingSource]) -> Iterator[TimingWarning]:
    """Yield a warning for each rank 1 source that sends a worse SyncE quality level than its receiver expects."""
    levels = [level for level in QUALITY_LEVELS.get(domain.synce_option, ()) if level not in UNRANKED_QUALITY_LEVELS]
    for source in sources:
        sent, expected = source.upstream.synce_ql_out, source.port.synce_ql_in_expected
        if not (source.port.synce_enabled and source.upstream.synce_enabled):
            continue
        if sent in levels and expected in levels and levels.index(sent) > levels.index(expected):
            message = PlanText.fill(
                _(
                    "%(source)s: %(upstream)s sends the quality level %(sent)s, which is worse than %(expected)s, "
                    "the lowest that %(port)s accepts."
                ),
                source=source,
                upstream=source.upstream,
                sent=source.upstream.get_synce_ql_out_display(),
                expected=source.port.get_synce_ql_in_expected_display(),
                port=source.port,
            )
            yield _source_warning(WarningChoices.QUALITY_TOO_LOW, message, source)


def _budget_exceeded(
    domain: TimingDomain, plan: SourcePlan, clocks: Mapping[int, ClockNode], budgets: Mapping[int, BudgetResult]
) -> Iterator[tuple[TimingWarning, bool]]:
    """Yield a warning for each clock over its budget, and whether its chain holds a row the user may not view.

    ``budgets`` says "not judged" for such a chain, so these clocks are judged here over all rows.
    """
    if not has_budget(domain):
        return
    for pk, clock in clocks.items():
        result, hidden = budgets.get(pk), False
        if result is None or result.rests_on_hidden:
            chain = plan.primary_chain(pk)
            result, hidden = judge_chain(domain, chain), bool(chain.hidden)
        if result.state == BudgetStateChoices.OVER:
            message = PlanText.fill(
                _("%(clock)s is over its budget: the sum is %(sum)d ns, %(over)d ns too much%(missing)s."),
                clock=clock,
                sum=result.sum_ns,
                over=result.over_by_ns,
                missing=f"; {result.missing_text}" if result.missing_links else "",
            )
            warning = TimingWarning(code=WarningChoices.BUDGET_EXCEEDED, message=message, clocks=(clock,))
            yield warning, hidden


def _moved(clocks: Mapping[int, ClockNode]) -> Iterator[TimingWarning]:
    """Yield a warning for each port whose interface or IP address no longer satisfies rule 6 or 8."""
    ports = with_related(TimingPort.objects.filter(clock__in=clocks).order_by("pk"), "interface__device", "ip_address")
    addresses = [port.ip_address for port in ports if port.ip_address is not None]
    prefetch_related_objects(
        addresses, GenericPrefetch("assigned_object", [Interface.objects.order_by().prefetch_related("device")])
    )
    for port in ports:
        port.clock = clocks[port.clock_id]
    for port in sorted_ports(ports):
        problems = [str(problem) for problem in (interface_problem(port), ip_address_problem(port)) if problem]
        if problems:
            message = PlanText.fill(
                _("%(port)s no longer fits its clock. %(problems)s"), port=port, problems=" ".join(problems)
            )
            yield TimingWarning(code=WarningChoices.MOVED, message=message, clocks=(port.clock,), ports=(port,))


def domain_warnings(
    domain: TimingDomain,
    user: User | None,
    plan: SourcePlan | None = None,
    budgets: Mapping[int, BudgetResult] | None = None,
) -> WarningReport:
    """Compute the warnings about a domain over all rows and return those the user may see.

    Args:
        domain: the domain to be judged.
        user: who asks; None stands for the plan itself, without any view permission.
        plan: its source plan, read for the same user, when the caller has it already.
        budgets: the result of ``domain_budgets`` for the same user when the caller has it already.

    Only planned and active clocks are judged; for a source, the status of the receiving clock
    decides. The device tab picks its warnings with ``TimingWarning.concerns``.

    """
    plan = plan or SourcePlan.for_domain(domain, user)
    clocks = {pk: clock for pk, clock in plan.clocks.items() if clock.status in JUDGED_STATUSES}
    sources = [source for pk in clocks if (source := plan.primary_source(pk)) is not None]
    found = [
        *_equal_grandmasters(domain, clocks.values()),
        *_unusual_quality(clocks.values()),
        *_synce_missing(domain, sources),
        *_hop_without_ptp(domain, sources),
        *_quality_too_low(domain, sources),
    ]
    judged = [(warning, False) for warning in found]
    judged += _budget_exceeded(domain, plan, clocks, budgets or {})
    judged += [(warning, False) for warning in _moved(clocks)]
    shown = tuple(
        warning for warning, rests_on_hidden in judged if not rests_on_hidden and not plan.hidden_of(warning.objects)
    )
    return WarningReport(warnings=shown, hidden=len(shown) < len(judged))
