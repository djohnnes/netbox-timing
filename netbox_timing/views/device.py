"""The "Timing" tab of a device."""

from dataclasses import dataclass
from typing import Any

from dcim.models import Device, Interface
from django.db.models import Q
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _
from netbox.views import generic
from users.models import User
from utilities.views import ViewTab, register_model_view

from ..analysis.budget import PLANNING_NOTE, BudgetResult, domain_budgets, has_budget, no_budget_reason
from ..analysis.chain import SourcePlan
from ..analysis.warnings import TimingWarning, domain_warnings
from ..models import ClockNode, TimingPort, TimingSource
from ..reading import sorted_clocks, sorted_ports, sorted_sources
from ..tables.columns import CLOCK_TEXT, PORT_TEXT, SOURCE_TEXT
from .base import visible_ids


@dataclass(frozen=True)
class ClockRow:
    """One clock on the tab.

    Attributes:
        clock: the clock.
        budget: its budget result, or None when its domain has no budget.
        no_budget: why its domain has no budget, or an empty text.

    """

    clock: ClockNode
    budget: BudgetResult | None
    no_budget: str


@dataclass(frozen=True)
class PortRow:
    """One port on the tab.

    Attributes:
        port: the port.
        clock: its clock, or None when the user may not view it.
        elsewhere: True when the interface is on another member of the virtual chassis.

    """

    port: TimingPort
    clock: ClockNode | None
    elsewhere: bool


@dataclass(frozen=True)
class SourceRow:
    """One source on the tab; a row the user may not view is None."""

    source: TimingSource
    clock: ClockNode | None
    port: TimingPort | None
    upstream: TimingPort | None


@register_model_view(Device, "timing", path="timing")
class DeviceTimingView(generic.ObjectView):
    """Show the clocks, ports and sources of a device with their budget results and warnings.

    On a member of a virtual chassis these are its own clocks, and the ports on its own interfaces
    even if they belong to the clock of another member. Such a clock is not judged here.
    """

    queryset = Device.objects.all()
    additional_permissions = ("netbox_timing.view_clocknode",)
    template_name = "netbox_timing/device_timing.html"
    tab = ViewTab(label=_("Timing"), permission="netbox_timing.view_clocknode", weight=2200)

    def get_extra_context(self, request: HttpRequest, instance: Device) -> dict[str, Any]:
        """Return the rows of the device that the user may view, and whether some are left out."""
        user = request.user
        # The related rows are read model by model. One join over all of them has about twenty tables, and
        # while the database does not know the sizes of the tables, it can take minutes for a few rows.
        # For the same reason they are put in the order of the lists here and not by the database.
        own_clocks = ClockNode.objects.filter(device=instance).order_by()
        own_interfaces = Interface.objects.filter(device=instance).order_by().values("pk")
        on_device = TimingPort.objects.filter(interface__in=own_interfaces).order_by().values("pk")
        with_own_clock = Q(clock__in=own_clocks.values("pk"))
        source_text = (*SOURCE_TEXT, *(f"{port}__{path}" for port in ("port", "upstream") for path in PORT_TEXT))
        all_clocks = own_clocks.prefetch_related(*CLOCK_TEXT)
        all_ports = TimingPort.objects.filter(with_own_clock | Q(interface__in=own_interfaces)).order_by()
        all_sources = TimingSource.objects.filter(with_own_clock | Q(port__in=on_device)).order_by()
        clocks = sorted_clocks(all_clocks.restrict(user, "view"))
        ports = sorted_ports(all_ports.restrict(user, "view").prefetch_related(*PORT_TEXT))
        sources = sorted_sources(all_sources.restrict(user, "view").prefetch_related(*source_text))
        shown = len(clocks) + len(ports) + len(sources)
        port_rows, source_rows = self.name_visible_rows(user, instance, ports, sources)
        budgets, warnings, warnings_hidden = self.judge(user, clocks, ports)
        return {
            "clocks": [
                ClockRow(clock=clock, budget=budgets.get(clock.pk), no_budget=no_budget_reason(clock.domain))
                for clock in clocks
            ],
            "has_budget": any(has_budget(clock.domain) for clock in clocks),
            "full_names": True,
            "ports": port_rows,
            "sources": source_rows,
            "warnings": warnings,
            "warnings_hidden": warnings_hidden,
            "planning_note": PLANNING_NOTE,
            "hidden_rows": shown < sum(rows.count() for rows in (all_clocks, all_ports, all_sources)),
        }

    @staticmethod
    def name_visible_rows(
        user: User, device: Device, ports: list[TimingPort], sources: list[TimingSource]
    ) -> tuple[list[PortRow], list[SourceRow]]:
        """Return the ports and sources with those related rows that the user may view.

        The text of a port names its clock, so a port of a hidden clock is hidden as well.
        """
        ends = [port for source in sources for port in (source.port, source.upstream)]
        shown_ports = visible_ids(user, TimingPort, (port.pk for port in ends))
        shown_clocks = visible_ids(user, ClockNode, (row.clock_id for rows in (ports, sources, ends) for row in rows))

        def end(port: TimingPort) -> TimingPort | None:
            """Return a port at the end of a source if it can be named."""
            return port if port.pk in shown_ports and port.clock_id in shown_clocks else None

        port_rows = [
            PortRow(
                port=port,
                clock=port.clock if port.clock_id in shown_clocks else None,
                elsewhere=port.interface.device_id != device.pk,
            )
            for port in ports
        ]
        source_rows = [
            SourceRow(
                source=source,
                clock=source.clock if source.clock_id in shown_clocks else None,
                port=end(source.port),
                upstream=end(source.upstream),
            )
            for source in sources
        ]
        return port_rows, source_rows

    @staticmethod
    def judge(
        user: User, clocks: list[ClockNode], ports: list[TimingPort]
    ) -> tuple[dict[int, BudgetResult], list[TimingWarning], bool]:
        """Return the budgets of the clocks, the warnings about the clocks and ports, and if some are left out."""
        clock_ids = {clock.pk for clock in clocks}
        port_ids = {port.pk for port in ports}
        domains = {row.domain_id: row.domain for row in (*clocks, *(port.clock for port in ports))}
        budgets: dict[int, BudgetResult] = {}
        warnings: list[TimingWarning] = []
        hidden = False
        for domain in sorted(domains.values(), key=lambda domain: domain.name):
            plan = SourcePlan.for_domain(domain, user)
            of_domain = domain_budgets(domain, user, plan)
            report = domain_warnings(domain, user, plan, of_domain)
            budgets.update({pk: budget for pk, budget in of_domain.items() if pk in clock_ids})
            warnings.extend(warning for warning in report.warnings if warning.concerns(clock_ids, port_ids))
            hidden = hidden or report.hidden
        return budgets, warnings, hidden
