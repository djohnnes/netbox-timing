"""Reading the rows of a whole plan in a time that does not depend on the statistics of the database.

PostgreSQL chooses the order of a join by its estimate of how many rows each table has. Right after a
large import the estimate can be "none", and then a join of the tables of a plan can compare every row
with every other one, table after table: a query that takes milliseconds takes minutes. So whatever
reads a whole plan reads each table with a query of its own, which finds its rows by their IDs, and the
rows are put together here. That includes the order: clocks, ports, sources and interfaces are usually
ordered by their devices, for which the database joins the tables again, even to find one row by its ID.
"""

from collections.abc import Collection, Iterable, Mapping
from typing import Any

from dcim.models import Device
from django.db.models import Model, QuerySet, prefetch_related_objects

from .models import ClockNode, TimingDomain, TimingPort, TimingSource


def with_related[RowT: Model](rows: Iterable[RowT], *paths: str) -> list[RowT]:
    """Return the rows with the related rows under these paths, each table read by one query.

    A row that has lost a related row it needs, because that was deleted between two of the queries,
    is left out: it has been deleted as well.
    """
    found = list(rows)
    prefetch_related_objects(found, *paths)
    return [row for row in found if all(_is_complete(row, path) for path in paths)]


def _is_complete(row: Model, path: str) -> bool:
    """Return True when every relation on a path leads to a row or is empty by its nature."""
    value: Model | None = row
    for name in path.split("__"):
        if not hasattr(value, name):
            return False
        value = getattr(value, name)
        if value is None:
            break
    return True


def _places(model: type[Model], ids: Collection[int]) -> dict[int, int]:
    """Return the place of each of these rows in the usual order of its model, by ID; a deleted row has none."""
    return {
        pk: place for place, pk in enumerate(model._default_manager.filter(pk__in=ids).values_list("pk", flat=True))
    }


def _clock_places(clocks: Iterable[ClockNode]) -> dict[int, tuple[int, int, int]]:
    """Return by ID what orders clocks as the clock list does: by domain, by device and then by ID."""
    rows = {clock.pk: clock for clock in clocks}
    domains = _places(TimingDomain, {clock.domain_id for clock in rows.values()})
    devices = _places(Device, {clock.device_id for clock in rows.values()})
    return {
        pk: (domains.get(clock.domain_id, len(domains)), devices.get(clock.device_id, len(devices)), pk)
        for pk, clock in rows.items()
    }


def sorted_clocks(clocks: Collection[ClockNode]) -> list[ClockNode]:
    """Return the clocks in the order of the clock list."""
    places = _clock_places(clocks)
    return sorted(clocks, key=lambda clock: places[clock.pk])


def sorted_ports(ports: Collection[TimingPort]) -> list[TimingPort]:
    """Return the ports in the order of the port list: by clock, then by the interface's device and name.

    Their clocks and interfaces have to be read already.
    """
    clocks = _clock_places(port.clock for port in ports)
    devices = _places(Device, {port.interface.device_id for port in ports})
    last = len(devices)

    def key(port: TimingPort) -> tuple[Any, ...]:
        """Return what orders a port."""
        interface = port.interface
        return clocks[port.clock_id], devices.get(interface.device_id, last), interface._name, port.pk

    return sorted(ports, key=key)


def sorted_sources(sources: Collection[TimingSource]) -> list[TimingSource]:
    """Return the sources in the order of the source list: by clock and rank. Their clocks have to be read already."""
    clocks = _clock_places(source.clock for source in sources)
    return sorted(sources, key=lambda source: (clocks[source.clock_id], source.rank, source.pk))


def named_clocks(clocks: QuerySet[ClockNode]) -> list[ClockNode]:
    """Return the clocks of a queryset with all that their texts need, in the order of the clock list."""
    return sorted_clocks(
        with_related(clocks.order_by("pk"), "domain", "device__device_type__manufacturer", "device__virtual_chassis")
    )


def clocks_of_ports(port_ids: Collection[int | None]) -> dict[int, int]:
    """Return the ID of the clock of each of these ports."""
    known = [pk for pk in port_ids if pk is not None]
    return dict(TimingPort.objects.filter(pk__in=known).order_by().values_list("pk", "clock_id"))


def clock_links(clocks: Collection[int] | Mapping[int, object], **conditions: object) -> list[tuple[int, int]]:
    """Return the receiving and the upstream clock of the sources of these clocks, by their IDs.

    Args:
        clocks: IDs of the receiving clocks.
        conditions: further conditions on the fields of the source itself, such as ``rank=1``.

    """
    sources = TimingSource.objects.filter(clock__in=clocks, **conditions).order_by("pk")
    links = list(sources.values_list("clock_id", "upstream_id"))
    upstream = clocks_of_ports({port for _clock, port in links})
    return [(clock, upstream[port]) for clock, port in links if port in upstream]
