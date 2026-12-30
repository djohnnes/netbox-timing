"""The order in which the changes of a bulk write are stored.

NetBox stores the rows of a bulk write one after the other and judges each of them against what is
stored at that moment. In the order of the names a change could be refused that is valid as a whole.
Three things ask for an order:

- a clock leaves the active status after the clocks that depend on it, and becomes active after the
  clock it depends on (rules 12 and 13);
- a rank 1 source is stored after the changes further up on its new chain, so that no loop closes on
  the way (rule 10);
- a name, a device, an interface or a rank is given up before another row takes it.

Two rows that exchange such a value have no order; one of them is refused, whichever comes first.
"""

from collections.abc import Hashable, Iterable, Mapping, Sequence
from copy import copy
from typing import Any, NamedTuple

from django.contrib.postgres.fields import ArrayField
from django.db.models import BigIntegerField, F, Func, Model, QuerySet, Value

from .analysis.chain import downstream_first, walk
from .choices import ClockStatusChoices
from .models import ClockNode, TimingDomain, TimingPort, TimingSource
from .profiles import SINGLE_PORT_ROLES
from .reading import clock_links, clocks_of_ports
from .rules import is_complete

# The fields whose new values decide the order.
ORDER_FIELDS: dict[type[Model], tuple[str, ...]] = {
    TimingDomain: ("name",),
    ClockNode: ("domain", "device", "status"),
    TimingPort: ("clock", "interface"),
    TimingSource: ("rank", "upstream"),
}


class Change(NamedTuple):
    """One row of a bulk write.

    Attributes:
        before: the row as it is stored, or None for a new one.
        after: the row with its new values; it is only read.

    """

    before: Any
    after: Any


def changed(row: Model, values: Mapping[str, Any]) -> Change:
    """Return the change that gives a stored row these values; the row itself stays as it is."""
    after = copy(row)
    for name, value in values.items():
        setattr(after, name, value)
    return Change(row, after)


def save_order(changes: Sequence[Change]) -> list[int]:
    """Return the positions of the changes, which belong to one model, in the order in which to store them.

    Changes that do not depend on each other keep their order as far as possible.
    """
    if len(changes) < 2:
        return list(range(len(changes)))
    earlier = _wait_for_values(changes)
    if isinstance(changes[0].after, ClockNode):
        links: Iterable[tuple[int, int]] = _status_links(changes)
    elif isinstance(changes[0].after, TimingSource):
        links = _chain_links(changes)
    else:
        links = ()
    for position, other in links:
        earlier[position].add(other)
    return downstream_first(reversed(range(len(changes))), earlier)[::-1]


def in_order(queryset: QuerySet, ids: list[int]) -> QuerySet:
    """Return the queryset with its rows in the order of these IDs."""
    position = Func(
        Value(ids, output_field=ArrayField(BigIntegerField())),
        F("pk"),
        function="array_position",
        output_field=BigIntegerField(),
    )
    return queryset.order_by(position)


def _wait_for_values(changes: Sequence[Change]) -> dict[int, set[int]]:
    """Return for each change those that give up a value it takes."""
    claims = [_claims(change.after) for change in changes]
    given_up: dict[Hashable, set[int]] = {}
    for position, change in enumerate(changes):
        if change.before is not None:
            for claim in _claims(change.before) - claims[position]:
                given_up.setdefault(claim, set()).add(position)
    return {
        position: {other for claim in claims[position] for other in given_up.get(claim, ())}
        for position in range(len(changes))
    }


def _claims(row: Any) -> set[Hashable]:
    """Return what no other row of the model can have as long as this one has it."""
    if isinstance(row, TimingDomain):
        return {row.name}
    if isinstance(row, ClockNode):
        return {(row.domain_id, row.device_id)}
    if isinstance(row, TimingSource):
        return {(row.clock_id, row.rank)}
    if not is_complete(row, "clock"):
        return set()
    interface = (row.clock.domain_id, row.interface_id)
    return {interface, row.clock_id} if row.clock.role in SINGLE_PORT_ROLES else {interface}


def _status_links(changes: Sequence[Change]) -> Iterable[tuple[int, int]]:
    """Yield pairs of clocks of which the first is stored after the second."""
    positions = {change.after.pk: position for position, change in enumerate(changes) if change.before is not None}
    for clock_id, upstream_id in clock_links(positions, rank=1):
        if upstream_id not in positions:
            continue
        user, upstream = positions[clock_id], positions[upstream_id]
        yield (user, upstream) if changes[upstream].after.status == ClockStatusChoices.ACTIVE else (upstream, user)


def _chain_links(changes: Sequence[Change]) -> Iterable[tuple[int, int]]:
    """Yield pairs of sources of which the first, which gets or keeps rank 1, is stored after the second.

    The second changes the rank 1 source of the next clock up the new chain that gets another one or
    is left without one. So when a row is stored, every clock above it has its final rank 1 source or
    none, and the way up can close no loop that is not in the end result.
    """
    clocks = clocks_of_ports({change.after.upstream_id for change in changes})
    # The rank 1 sources as they will be: the upstream clock of a clock, and the position of the change.
    above: dict[int, tuple[int | None, int | None]] = {
        change.before.clock_id: (None, position)
        for position, change in enumerate(changes)
        if change.before is not None and change.before.rank == 1
    }
    primary = {
        change.after.clock_id: (clocks[change.after.upstream_id], position)
        for position, change in enumerate(changes)
        if change.after.rank == 1 and change.after.upstream_id in clocks
    }
    if not primary:
        return
    above.update(primary)
    domains = set(ClockNode.objects.filter(pk__in=primary).order_by().values_list("domain_id", flat=True))
    clocks_of_domains = ClockNode.objects.filter(domain__in=domains).order_by().values_list("pk", flat=True)
    unchanged = clock_links(set(clocks_of_domains) - above.keys(), rank=1)
    above.update((clock, (upstream, None)) for clock, upstream in unchanged)
    nothing = (None, None)
    for upstream, position in primary.values():
        for clock in walk(upstream, lambda clock: above.get(clock, nothing)[0]):
            other = above.get(clock, nothing)[1]
            if other is not None:
                yield position, other
                break
