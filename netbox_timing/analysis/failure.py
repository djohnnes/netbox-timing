"""The failure question: what happens to the active clocks of a domain when one of them fails.

The answer comes from the source plan alone; the best-master algorithm is not simulated.
"""

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from heapq import heappop, heappush

from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _
from users.models import User

from ..choices import ClockStatusChoices
from ..models import ClockNode, TimingDomain, TimingSource
from ..profiles import FREE_RUNNING_ROLES
from .chain import SourcePlan, link_rows, walk


@dataclass(frozen=True)
class FailureEntry:
    """What one active clock does after the failure.

    Attributes:
        clock: the clock.
        source: the source it follows, in ``primary`` and ``fallback``; None for a
            clock with its own reference, a grandmaster or a clock in holdover.
        free_running: True when the clock is, or is supplied by, a grandmaster without a reference.
        source_hidden: True when the user may not view the source, one of its ports or the upstream
            clock; then only the rank may be shown.

    """

    clock: ClockNode
    source: TimingSource | None = None
    free_running: bool = False
    source_hidden: bool = False

    @property
    def rank(self) -> int | None:
        """Return the rank of the source the clock follows, or None without a source."""
        return self.source.rank if self.source is not None else None


@dataclass(frozen=True)
class FailureResult:
    """The answer to the failure question; the failed clock is in none of the lists.

    The lists hold only clocks the user may view.

    Attributes:
        clock: the clock that fails.
        primary: clocks that keep their rank 1 source, their reference or their role as grandmaster.
        fallback: clocks that move to a fallback.
        holdover: clocks that have no supplied source left.
        hidden_rows: True when rows the user may not view took part in the computation.

    """

    clock: ClockNode
    primary: tuple[FailureEntry, ...] = ()
    fallback: tuple[FailureEntry, ...] = ()
    holdover: tuple[FailureEntry, ...] = ()
    hidden_rows: bool = False


def _read_id(value: object) -> int | None:
    """Return the ID a request holds as a number or as decimal digits, or None for anything else."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    # No ID has more than 19 digits, the length of the largest 64-bit number.
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 19:
        return int(value)
    return None


def find_failed_clock(domain: TimingDomain, user: User, value: object) -> ClockNode:
    """Return the active clock of the domain that a request names by its ID.

    Args:
        domain: the domain the question is asked on.
        user: who asks.
        value: the ID as the page or the REST action received it, a number or text.

    A missing, unknown or non-numeric value, a clock the user may not view, and a clock that is not
    active or belongs to another domain raise ``ValidationError``.

    """
    if value is None or value == "":
        raise ValidationError(_("Name the clock that fails."))
    pk = _read_id(value)
    if pk is None:
        raise ValidationError(_("The clock has to be named by its ID, a whole number."))
    clock = ClockNode.objects.restrict(user, "view").filter(domain=domain, pk=pk).order_by("pk").first()
    if clock is None:
        raise ValidationError(_("This domain has no clock with the ID %(id)s."), params={"id": pk})
    if clock.status != ClockStatusChoices.ACTIVE:
        raise ValidationError(_("%(clock)s is not active."), params={"clock": clock})
    return clock


class _Supply:
    """Which source each active clock follows once the failed clock is gone.

    Attributes:
        chosen: the source each supplied clock follows, by clock ID; None for a clock that needs none.

    """

    def __init__(self, plan: SourcePlan, failed_id: int) -> None:
        """Take the active clocks of the plan and supply them step by step."""
        self.plan = plan
        self.clocks = {
            pk: clock
            for pk, clock in plan.clocks.items()
            if clock.status == ClockStatusChoices.ACTIVE and pk != failed_id
        }
        self.chosen: dict[int, TimingSource | None] = {
            pk: None for pk, clock in self.clocks.items() if clock.primary_reference or clock.role in FREE_RUNNING_ROLES
        }
        self._spread()
        self._improve()

    def _supplied_sources(self, clock_id: int) -> Iterator[TimingSource]:
        """Yield the sources of a clock whose upstream clock is supplied, the lowest rank first."""
        return (source for source in self.plan.sources[clock_id] if source.upstream.clock_id in self.chosen)

    def _best_source(self, clock_id: int) -> TimingSource | None:
        """Return the lowest-ranked source with a supplied upstream clock that does not itself follow this clock."""
        for source in self._supplied_sources(clock_id):
            if clock_id not in walk(source.upstream.clock_id, self._followed):
                return source
        return None

    def _followed(self, clock_id: int) -> int | None:
        """Return the ID of the clock that a supplied clock follows, or None when it needs no source."""
        source = self.chosen[clock_id]
        return source.upstream.clock_id if source is not None else None

    def _spread(self) -> None:
        """Supply clocks through rank 1 as long as possible, else through the lowest usable rank.

        Of all sources that lead from a clock not yet supplied to a supplied one, those of the lowest rank
        are taken next, all at once. Each source is looked at only when its upstream clock gets supplied.
        """
        users: dict[int, list[TimingSource]] = defaultdict(list)
        for pk in self.clocks:
            for source in self.plan.sources[pk]:
                users[source.upstream.clock_id].append(source)
        # Rank and clock of every usable source; the lowest rank comes out first.
        usable: list[tuple[int, int]] = []
        newly = list(self.chosen)
        while newly or usable:
            for upstream in newly:
                for source in users[upstream]:
                    if source.clock_id not in self.chosen:
                        heappush(usable, (source.rank, source.clock_id))
            taken: dict[int, TimingSource | None] = {}
            lowest = usable[0][0] if usable else None
            while usable and usable[0][0] == lowest:
                _rank, pk = heappop(usable)
                if pk not in self.chosen:
                    taken[pk] = next(self._supplied_sources(pk))
            # No supplied clock follows a clock that is not supplied itself, so no loop can arise here.
            self.chosen.update(taken)
            newly = list(taken)

    def _improve(self) -> None:
        """Move clocks on a fallback to better sources, one at a time, until a pass moves none."""
        order = sorted(self.clocks, key=lambda pk: (str(self.clocks[pk].device), pk))
        moved = True
        while moved:
            moved = False
            for pk in order:
                present = self.chosen.get(pk)
                if present is None or present.rank == 1:
                    continue
                best = self._best_source(pk)
                if best is not None and best.rank < present.rank:
                    self.chosen[pk] = best
                    moved = True

    def free_running(self) -> set[int]:
        """Return the IDs of the supplied clocks whose chosen sources lead to a clock without a reference."""
        known: dict[int, bool] = {}
        for pk in self.chosen:
            path = walk(pk, lambda met: None if met in known else self._followed(met))
            end = path[-1]
            runs_free = known[end] if end in known else not self.clocks[end].primary_reference
            known.update(dict.fromkeys(path, runs_free))
        return {pk for pk, runs_free in known.items() if runs_free}


def answer_failure(failed: ClockNode, user: User | None, plan: SourcePlan | None = None) -> FailureResult:
    """Return what happens to the other active clocks of the domain when this active clock fails.

    Args:
        failed: an active clock.
        user: who asks; None stands for the plan itself, without any view permission.
        plan: the source plan of its domain, read for the same user, when the caller has it already.

    """
    plan = plan or SourcePlan.for_domain(failed.domain_id, user)
    supply = _Supply(plan, failed.pk)
    free_running = supply.free_running()
    primary: list[FailureEntry] = []
    fallback: list[FailureEntry] = []
    holdover: list[FailureEntry] = []
    for pk, clock in supply.clocks.items():
        if not plan.is_visible(clock):
            continue
        if pk not in supply.chosen:
            holdover.append(FailureEntry(clock=clock))
            continue
        source = supply.chosen[pk]
        entry = FailureEntry(
            clock=clock,
            source=source,
            free_running=pk in free_running,
            source_hidden=source is not None
            and bool(plan.hidden_of([plan.clocks[source.upstream.clock_id], *link_rows(source)])),
        )
        (primary if source is None or source.rank == 1 else fallback).append(entry)
    return FailureResult(
        clock=failed,
        primary=tuple(primary),
        fallback=tuple(fallback),
        holdover=tuple(holdover),
        hidden_rows=plan.has_hidden_rows,
    )
