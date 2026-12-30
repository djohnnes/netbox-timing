"""The order in which a selection of clocks or ports can be deleted.

Bulk deletion takes one row after the other, and the port that is the upstream of a source is
protected. So the rows downstream have to go first.
"""

from collections.abc import Iterable, Mapping

from .analysis.chain import downstream_first
from .models import ClockNode, TimingPort, TimingSource
from .reading import clock_links


def sort_clocks(clocks: Iterable[ClockNode]) -> list[ClockNode]:
    """Return the clocks with every clock before the clocks its sources, of any rank, come from.

    Clocks that are upstream of each other have no such order and stand at the end.
    """
    by_id = {clock.pk: clock for clock in clocks}
    return _sort(by_id, clock_links(by_id))


def sort_ports(ports: Iterable[TimingPort]) -> list[TimingPort]:
    """Return the ports with every receiving port before the upstream ports of its sources.

    Ports that are upstream of each other have no such order and stand at the end.
    """
    by_id = {port.pk: port for port in ports}
    links = TimingSource.objects.filter(port__in=by_id).order_by("pk")
    return _sort(by_id, links.values_list("port_id", "upstream_id"))


def _sort[RowT: (ClockNode, TimingPort)](by_id: Mapping[int, RowT], links: Iterable[tuple[int, int]]) -> list[RowT]:
    """Return the rows, given by their IDs, downstream first.

    ``links`` holds the IDs of the receiving and the upstream row of each source; an upstream row
    that is not among the rows does not matter.
    """
    upstreams: dict[int, list[int]] = {}
    for low, high in links:
        upstreams.setdefault(low, []).append(high)
    return [by_id[pk] for pk in downstream_first(by_id, upstreams)]
