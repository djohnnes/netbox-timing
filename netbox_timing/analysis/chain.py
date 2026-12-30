"""Following the sources of a plan from clock to clock.

This is the only module that walks a chain. The loop rule, Activate, the deletion order and all
analyses use it.
"""

from collections import defaultdict, deque
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from functools import cached_property

from django.db import connections
from users.models import User

from ..models import ClockNode, TimingDomain, TimingPort, TimingSource
from ..reading import named_clocks, with_related

PlanRow = ClockNode | TimingPort | TimingSource


@dataclass(frozen=True)
class PrimaryChain:
    """The primary chain of a clock.

    Attributes:
        clocks: the clock itself first, then each next clock towards the grandmaster.
        sources: the rank 1 sources between them; ``sources[i]`` leads from ``clocks[i]`` to
            ``clocks[i + 1]``.
        hidden: the clocks, sources and ports of the chain that the user of the plan may not view.

    """

    clocks: tuple[ClockNode, ...]
    sources: tuple[TimingSource, ...]
    hidden: tuple[PlanRow, ...] = ()

    @property
    def end(self) -> ClockNode:
        """Return the clock at which the chain ends."""
        return self.clocks[-1]

    @property
    def reference(self) -> str | None:
        """Return the primary reference at the end of the chain, or None when the chain does not reach one."""
        return self.end.primary_reference or None


def walk(start: int, step: Callable[[int], int | None]) -> list[int]:
    """Return the IDs met when ``step`` is applied again and again, the start included.

    The walk ends when ``step`` returns None or an ID that was met before, so it ends on a loop too.
    """
    path = [start]
    seen = {start}
    following = step(start)
    while following is not None and following not in seen:
        path.append(following)
        seen.add(following)
        following = step(following)
    return path


# Follows the rank 1 sources from the upstream clock, one row per clock, until it meets the clock or the
# chain ends; ``UNION`` drops a clock that was met before. While nothing follows the clock itself, no chain
# can lead to it and the walk does not start. With two sources of one rank it takes the older one.
#
# Every step has to find its rows by an index, also while the database has not counted the rows of a large
# import: a subquery that returns one value is not turned into a join, and an order by ``id + 0`` cannot be
# read from the index of the IDs, which would mean reading that index from its start at every step.
_LEADS_TO = """
WITH RECURSIVE chain (clock_id) AS (
    SELECT %(upstream)s::bigint
    WHERE %(upstream)s = %(clock)s OR EXISTS (
        SELECT 1 FROM netbox_timing_timingport AS port
        WHERE port.clock_id = %(clock)s AND (
            SELECT source.id FROM netbox_timing_timingsource AS source
            WHERE source.upstream_id = port.id AND source.rank = 1
            LIMIT 1
        ) IS NOT NULL
    )
    UNION
    SELECT (
        SELECT port.clock_id FROM netbox_timing_timingport AS port WHERE port.id = (
            SELECT source.upstream_id FROM netbox_timing_timingsource AS source
            WHERE source.clock_id = chain.clock_id AND source.rank = 1
            ORDER BY source.id + 0 LIMIT 1
        )
    )
    FROM chain
    WHERE chain.clock_id <> %(clock)s
)
SELECT EXISTS (SELECT 1 FROM chain WHERE clock_id = %(clock)s)
"""


def closes_loop(clock_id: int, upstream_clock_id: int) -> bool:
    """Return True when a rank 1 source of the clock from this upstream clock leads back to the clock.

    All stored rank 1 sources count, also those of clocks that have a primary reference. The present
    rank 1 source of the clock itself does not matter, because the new one takes its place. The
    database follows the chain in one query, because this is asked whenever a source is saved: reading
    the plan each time would make an import of many sources slower with every row.
    """
    with connections[TimingSource.objects.db].cursor() as cursor:
        cursor.execute(_LEADS_TO, {"clock": clock_id, "upstream": upstream_clock_id})
        return bool(cursor.fetchone()[0])


def downstream_first(ids: Iterable[int], upstreams: Mapping[int, Collection[int]]) -> list[int]:
    """Return the IDs in an order in which every row stands before its upstream rows.

    Args:
        ids: the rows to be ordered. Rows that do not depend on each other keep this order as far
            as possible.
        upstreams: the direct upstream rows of a row; IDs outside ``ids`` are ignored.

    Rows on a loop, and the rows upstream of them, have no such order; they follow at the end.

    """
    rows = list(dict.fromkeys(ids))
    users: dict[int, set[int]] = {row: set() for row in rows}
    for row in rows:
        for upstream in upstreams.get(row, ()):
            if upstream in users and upstream != row:
                users[upstream].add(row)
    ready = deque(row for row in rows if not users[row])
    ordered: list[int] = []
    while ready:
        row = ready.popleft()
        ordered.append(row)
        for upstream in upstreams.get(row, ()):
            if row in users.get(upstream, ()):
                users[upstream].discard(row)
                if not users[upstream]:
                    ready.append(upstream)
    placed = set(ordered)
    return ordered + [row for row in rows if row not in placed]


def link_rows(source: TimingSource) -> tuple[PlanRow, ...]:
    """Return the source and the ports at both its ends."""
    return (source, source.port, source.upstream)


@dataclass(frozen=True)
class VisibleRows:
    """The IDs of the clocks, ports and sources of a domain that a user may view."""

    clocks: frozenset[int]
    ports: frozenset[int]
    sources: frozenset[int]

    @classmethod
    def for_clocks(cls, clocks: Collection[int], user: User) -> "VisibleRows":
        """Read what the view permissions of a user allow among these clocks, their ports and their sources."""

        def ids(model: type[ClockNode] | type[TimingPort] | type[TimingSource], field: str) -> frozenset[int]:
            """Return the IDs of the visible rows of a model that have one of the clocks in this field."""
            rows = model.objects.restrict(user, "view").filter(**{f"{field}__in": clocks})
            return frozenset(rows.order_by().values_list("pk", flat=True))

        return cls(clocks=ids(ClockNode, "pk"), ports=ids(TimingPort, "clock"), sources=ids(TimingSource, "clock"))


class SourcePlan:
    """The clocks and sources of one domain, read once and followed in memory.

    Attributes:
        clocks: every clock of the domain by ID, in the order of the clock list.
        sources: the sources of each clock by clock ID, ordered by rank; a clock without sources has
            an empty list.
        visible: what the user of the plan may view, or None when the plan was read without a user;
            then every row counts as visible.

    The rows are not changed after the plan was read. The plan always holds all rows, because a result
    computed from a part of them would be wrong. What is shown to a user has to be checked with
    ``is_visible``.

    """

    def __init__(
        self,
        clocks: Iterable[ClockNode],
        sources: Iterable[TimingSource],
        visible: VisibleRows | None = None,
    ) -> None:
        """Arrange rows that have been read; sources of clocks that are not given are left out."""
        self.visible = visible
        self.clocks: dict[int, ClockNode] = {clock.pk: clock for clock in clocks}
        self.sources: dict[int, list[TimingSource]] = {pk: [] for pk in self.clocks}
        for source in sorted(sources, key=lambda source: source.rank):
            if source.clock_id in self.sources:
                self.sources[source.clock_id].append(source)

    @classmethod
    def for_domain(cls, domain: TimingDomain | int, user: User | None = None) -> "SourcePlan":
        """Read the plan of a domain, given as a row or by its ID.

        The devices, ports and interfaces of the clocks and sources are read along. All rows that
        name the same clock share one object. With a user, the plan also knows which rows that user
        may view; the rules, which judge the plan itself, pass none.
        """
        domain_id = domain if isinstance(domain, int) else domain.pk
        clocks = {clock.pk: clock for clock in named_clocks(ClockNode.objects.filter(domain_id=domain_id))}
        # The plan sorts the sources of a clock itself.
        sources = with_related(
            TimingSource.objects.filter(clock__in=clocks).order_by("pk"),
            "port__interface__device",
            "upstream__interface__device",
            "upstream__clock",
        )
        for source in sources:
            if source.clock_id in clocks:
                source.clock = clocks[source.clock_id]
            for port in (source.port, source.upstream):
                if port.clock_id in clocks:
                    port.clock = clocks[port.clock_id]
        visible = VisibleRows.for_clocks(clocks.keys(), user) if user is not None else None
        return cls(clocks.values(), sources, visible)

    def is_visible(self, row: PlanRow) -> bool:
        """Return True when the user of the plan may view this clock, port or source."""
        if self.visible is None:
            return True
        if isinstance(row, ClockNode):
            return row.pk in self.visible.clocks
        if isinstance(row, TimingPort):
            return row.pk in self.visible.ports
        return row.pk in self.visible.sources

    def hidden_of(self, rows: Iterable[PlanRow]) -> tuple[PlanRow, ...]:
        """Return those of the given rows that the user of the plan may not view."""
        return tuple(row for row in rows if not self.is_visible(row))

    @property
    def has_hidden_rows(self) -> bool:
        """Return True when a clock, a source or a port at either end of a source may not be viewed."""
        if self.visible is None:
            return False
        return bool(self.hidden_of(self.clocks.values())) or any(
            self.hidden_of(link_rows(source)) for sources in self.sources.values() for source in sources
        )

    def primary_source(self, clock_id: int) -> TimingSource | None:
        """Return the rank 1 source of a clock, or None."""
        return next((source for source in self.sources.get(clock_id, ()) if source.rank == 1), None)

    def _rank1_upstream(self, clock_id: int) -> int | None:
        """Return the ID of the rank 1 upstream clock, whether or not the clock has a reference."""
        source = self.primary_source(clock_id)
        return source.upstream.clock_id if source is not None else None

    def _followed_upstream(self, clock_id: int) -> int | None:
        """Return the ID of the next clock on the primary chain, or None at its end."""
        if self.clocks[clock_id].primary_reference:
            return None
        upstream = self._rank1_upstream(clock_id)
        return upstream if upstream in self.clocks else None

    def primary_chain(self, clock_id: int) -> PrimaryChain:
        """Return the primary chain of a clock of this plan.

        It ends at the first clock that has a primary reference or no rank 1 source.
        """
        path = walk(clock_id, self._followed_upstream)
        links = [self.primary_source(pk) for pk in path[:-1]]
        clocks = tuple(self.clocks[pk] for pk in path)
        sources = tuple(source for source in links if source is not None)
        rows: list[PlanRow] = [*clocks]
        for source in sources:
            rows.extend(link_rows(source))
        return PrimaryChain(clocks=clocks, sources=sources, hidden=self.hidden_of(rows))

    def upstream_hidden(self, clock_id: int) -> bool:
        """Return True when the next clock on the primary chain, or the source or a port that leads to it, is hidden."""
        upstream = self._followed_upstream(clock_id)
        source = self.primary_source(clock_id)
        if upstream is None or source is None:
            return False
        return bool(self.hidden_of([self.clocks[upstream], *link_rows(source)]))

    def _shown_upstream(self, clock_id: int) -> int | None:
        """Return the ID of the clock under which a clock stands in the timing tree, or None at the top."""
        return None if self.upstream_hidden(clock_id) else self._followed_upstream(clock_id)

    @cached_property
    def _standing_under(self) -> dict[int | None, list[ClockNode]]:
        """The visible clocks by the ID of the clock they stand under in the timing tree; None holds the top."""
        found: dict[int | None, list[ClockNode]] = defaultdict(list)
        for pk, clock in self.clocks.items():
            if self.is_visible(clock):
                found[self._shown_upstream(pk)].append(clock)
        return found

    def top_clocks(self) -> list[ClockNode]:
        """Return the visible clocks at the top of the timing tree.

        These are the clocks with a reference, those without a rank 1 source, and those for which
        ``upstream_hidden`` is true.
        """
        return list(self._standing_under.get(None, ()))

    def clocks_below(self, clock_id: int) -> list[ClockNode]:
        """Return the visible clocks that stand directly under a clock in the timing tree."""
        return list(self._standing_under.get(clock_id, ()))

    def upstream_first(self, clock_ids: Iterable[int]) -> list[int]:
        """Return the given clock IDs in an order in which a rank 1 upstream clock stands before its users."""
        chosen = list(dict.fromkeys(clock_ids))
        upstreams = {pk: [up] for pk in chosen if (up := self._rank1_upstream(pk)) is not None}
        return downstream_first(reversed(chosen), upstreams)[::-1]
