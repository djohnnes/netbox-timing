"""The "Timing" tab of a device."""

from typing import Any
from unittest import mock

from dcim.models import Device
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from netbox_timing.analysis.budget import PLANNING_NOTE, BudgetResult
from netbox_timing.analysis.warnings import TimingWarning, WarningReport
from netbox_timing.choices import ProfileChoices, QualityLevelChoices, RoleChoices, SynceOptionChoices
from netbox_timing.tests.pages import PageTestCase, cards, table_rows, without_token


class DeviceTabTest(PageTestCase):
    """The tab shows what the plan holds about a device."""

    user_permissions = ("dcim.view_device", "netbox_timing.view_clocknode")

    def setUp(self) -> None:
        """Let the user view the whole plan."""
        super().setUp()
        self.allow("view_timingdomain", "view_timingport", "view_timingsource")

    def tab(self, device: Device, status: int = 200) -> Any:
        """Return the tab of a device."""
        return self.page(reverse("dcim:device_timing", args=[device.pk]), status)

    def rows(self, response: Any, heading: str) -> list[list[str]]:
        """Return the rows of the table under a heading."""
        return table_rows(cards(response)[heading])

    def test_content(self) -> None:
        """The tab lists the clocks of the device in all domains, their ports and their sources, and no others."""
        domain = self.make_domain("Metro", synce_option=SynceOptionChoices.OPTION_1)
        plan = self.make_chain(domain)
        device = plan.clocks[1].device
        port = plan.sources[2, 1].port
        port.synce_enabled = True
        port.synce_ql_in_expected = QualityLevelChoices.PRC
        self.store(port)
        second = self.make_clock(self.make_domain("Access"), device, RoleChoices.T_BC)
        response = self.tab(device)
        clocks = self.rows(response, "Clocks")
        self.assertEqual(
            clocks,
            [["BC1 (Access)", "Planned", "T-BC", "—"], ["BC1 (Metro)", "Planned", "T-BC", "—"]],
        )
        self.assertContains(response, f'<a href="{second.get_absolute_url()}">BC1 (Access)</a>')
        self.assertCountEqual(
            self.rows(response, "Ports"),
            [
                ["up", "BC1 (Metro)", "No", "Yes", "—", "PRC"],
                ["down", "BC1 (Metro)", "No", "No", "—", "—"],
            ],
        )
        self.assertContains(response, f'<a href="{port.get_absolute_url()}">up</a>')
        self.assertEqual(self.rows(response, "Sources"), [["BC1 (Metro)", "1", "up", "GM (Metro) down", "10 ns"]])
        self.assertNotContains(response, "BC2 (Metro)</a></td>")
        self.assertNotContains(response, "may not view.")

    def test_shown_among_the_tabs(self) -> None:
        """Every device page leads to the tab, but only for a user who may view clocks."""
        device = self.make_device("Router")
        link = reverse("dcim:device_timing", args=[device.pk])
        self.assertContains(self.page(device.get_absolute_url()), link)
        self.assertRegex(self.tab(device).content.decode(), rf'href="{link}" class="nav-link active"[^>]*>\s*Timing')
        self.remove_permissions("netbox_timing.view_clocknode")
        self.assertNotContains(self.page(device.get_absolute_url()), link)
        self.tab(device, 403)

    def test_device_without_clocks(self) -> None:
        """A device without clocks shows sentences in place of empty tables."""
        response = self.tab(self.make_device("Router"))
        for text in (
            "This device has no clocks.",
            "This device has no timing ports.",
            "This device has no timing sources.",
            "There are no warnings.",
        ):
            self.assertContains(response, text)
        self.assertNotContains(response, "<tbody>")

    def test_warnings_and_budget(self) -> None:
        """The tab shows the budget results and the warnings of the device's own clocks only."""
        domain = self.make_domain("Metro", network_limit_ns=1100, dynamic_allowance_ns=200)
        plan = self.make_chain(domain)
        response = self.tab(plan.clocks[3].device)
        self.assertEqual(
            [row[2] for row in self.rows(response, "Clocks")], ["Within budget sum 190 ns, 710 ns remaining"]
        )
        warnings = [row for row in self.rows(response, "Warnings") if row[0] == "SyncE missing"]
        self.assertEqual(len(warnings), 1)
        self.assertEqual(
            warnings[0][1:],
            [
                "TSC (Metro) rank 1: SyncE is not enabled on TSC (Metro) up, BC2 (Metro) down, "
                "but the profile relies on physical layer frequency.",
                "Source: rank 1 Receiving port: up Upstream port: down",
            ],
        )
        self.assertNotIn("BC1 (Metro)", " ".join(row[1] for row in self.rows(response, "Warnings")))

    def test_picks_results_of_the_device(self) -> None:
        """Of all results of a domain, the tab takes those of the clocks and ports on the device."""
        domain = self.make_domain("Metro", network_limit_ns=1100, dynamic_allowance_ns=200)
        plan = self.make_chain(domain)
        budgets = {clock.pk: BudgetResult("within", sum_ns=clock.pk, remaining_ns=0) for clock in plan.clocks}
        report = WarningReport(
            tuple(TimingWarning("moved", f"About {clock.device}", (clock,)) for clock in plan.clocks), hidden=True
        )
        with (
            mock.patch("netbox_timing.views.device.domain_budgets", return_value=budgets),
            mock.patch("netbox_timing.views.device.domain_warnings", return_value=report),
        ):
            response = self.tab(plan.gm.device)
        self.assertEqual(
            [row[2] for row in self.rows(response, "Clocks")], [f"Within budget sum {plan.gm.pk} ns, 0 ns remaining"]
        )
        self.assertEqual(self.rows(response, "Warnings"), [["Moved in NetBox", "About GM", "Clock: GM"]])
        self.assertContains(response, "Warnings that name rows you may not view are left out.")

    def test_budget_with_unknown_link(self) -> None:
        """A clock within its budget is not shown in green when a link of its chain has no known error."""
        domain = self.make_domain("Metro", network_limit_ns=1100, dynamic_allowance_ns=200)
        plan = self.make_chain(domain, link_time_error_ns=0)
        response = self.tab(plan.clocks[1].device)
        self.assertContains(response, '<span class="badge text-bg-green">Within budget</span>')
        plan.sources[2, 1].link_time_error_ns = None
        self.store(plan.sources[2, 1])
        response = self.tab(plan.clocks[1].device)
        self.assertRegex(
            response.content.decode(),
            r'<span class="badge text-bg-yellow[^"]*">\s*Within budget, 1 link unknown\s*</span>',
        )
        self.assertNotContains(response, 'text-bg-green">Within')

    def test_no_budget(self) -> None:
        """The budget column is there when one domain has a budget, and then says why another one has none."""
        device = self.make_device("Router")
        no_limits = self.make_domain("Rural", network_limit_ns=None, dynamic_allowance_ns=None)
        other_profile = self.make_domain("Partial", ProfileChoices.G8275_2, domain_number=44)
        for domain, role in ((no_limits, RoleChoices.T_BC), (other_profile, RoleChoices.T_BC_P)):
            self.make_clock(domain, device, role)
        response = self.tab(device)
        self.assertEqual([len(row) for row in self.rows(response, "Clocks")], [4, 4])
        self.assertNotContains(response, "Time-error budget")
        self.assertNotContains(response, str(PLANNING_NOTE))
        with_budget = self.make_domain("Metro", network_limit_ns=1100, dynamic_allowance_ns=200, domain_number=25)
        self.make_clock(with_budget, device, RoleChoices.T_BC, performance_class="B")
        response = self.tab(device)
        self.assertEqual(
            {row[0]: row[2] for row in self.rows(response, "Clocks")},
            {
                "Router (Metro)": "Not judged The chain ends at Router (Metro), which has no primary reference",
                "Router (Partial)": f"No budget under the profile {other_profile.get_profile_display()}",
                "Router (Rural)": "No budget, because the domain does not have both limits",
            },
        )
        self.assertContains(response, str(PLANNING_NOTE))

    def make_member_plan(self) -> Any:
        """Create a chain whose second clock, on Member 1, receives on an interface of Member 2."""
        domain = self.make_domain("Metro", network_limit_ns=1100, dynamic_allowance_ns=200)
        one, two = self.make_device("Member 1"), self.make_device("Member 2")
        self.make_chassis("Chassis", one, two)
        plan = self.make_chain(domain, names=("GM",), roles=("t-gm",))
        clock = self.make_clock(domain, one, RoleChoices.T_BC, performance_class="B")
        port = self.make_port(clock, self.make_interface(two, "far"))
        own = self.make_port(clock, "near")
        plan.clocks.append(clock)
        plan.sources[2, 1] = self.make_source(port, self.make_port(plan.gm, "down"), link_time_error_ns=0)
        return one, two, own, plan

    def test_vc_member(self) -> None:
        """A member shows its own clocks and the ports on its own interfaces, also those of another member's clock."""
        one, two, own, plan = self.make_member_plan()
        second = self.make_clock(self.make_domain("Access"), two, RoleChoices.T_BC)
        response = self.tab(two)
        self.assertEqual([row[0] for row in self.rows(response, "Clocks")], [str(second)])
        self.assertEqual([row[:2] for row in self.rows(response, "Ports")], [["far", "Member 1 (Metro)"]])
        self.assertNotContains(response, own.get_absolute_url())
        response = self.tab(one)
        self.assertEqual([row[0] for row in self.rows(response, "Clocks")], ["Member 1 (Metro)"])
        elsewhere = "On another member of the virtual chassis"
        self.assertCountEqual([row[0] for row in self.rows(response, "Ports")], [f"far {elsewhere}", "near"])
        self.assertEqual(len(self.rows(response, "Sources")), 1)

    def test_foreign_member_port_sources_and_warnings(self) -> None:
        """A port of another member's clock comes with its sources, their warnings and a link, but no budget."""
        _one, two, _own, plan = self.make_member_plan()
        response = self.tab(two)
        self.assertContains(response, f'<a href="{plan.clocks[1].get_absolute_url()}">Member 1 (Metro)</a>')
        self.assertEqual(self.rows(response, "Sources"), [["Member 1 (Metro)", "1", "far", "GM (Metro) down", "0 ns"]])
        self.assertContains(response, "This device has no clocks.")
        self.assertNotContains(response, "Within budget")
        warnings = [row for row in self.rows(response, "Warnings") if row[0] == "SyncE missing"]
        self.assertEqual(len(warnings), 1)
        self.assertTrue(warnings[0][1].startswith("Member 1 (Metro) rank 1: "), warnings)
        self.assertEqual(warnings[0][2], "Source: rank 1 Receiving port: far Upstream port: down")

    def test_hidden_rows(self) -> None:
        """A hidden clock, port or upstream is not named, and the tab says that something is hidden."""
        _one, two, _own, _plan = self.make_member_plan()
        self.remove_permissions("netbox_timing.view_clocknode")
        self.grant(self.user, "netbox_timing.view_clocknode", {"device__name": "Nobody"})
        response = self.tab(two)
        hidden = "Not visible to you"
        self.assertEqual([row[:2] for row in self.rows(response, "Ports")], [["far", hidden]])
        self.assertEqual(self.rows(response, "Sources"), [[hidden, "1", hidden, hidden, "0 ns"]])
        for name in ("Member 1", "GM"):
            self.assertNotIn(name, without_token(response))

    def test_hidden_rows_of_the_device(self) -> None:
        """A device whose rows are all hidden does not claim to have none."""
        plan = self.make_chain(self.make_domain("Metro"))
        self.remove_permissions("netbox_timing.view_timingport", "netbox_timing.view_timingsource")
        response = self.tab(plan.clocks[1].device)
        self.assertContains(response, "This device has clocks, ports or sources that you may not view.")
        self.assertContains(response, "This device has no timing ports that you may view.")
        self.assertNotContains(response, "This device has no timing ports.")
        self.assertNotContains(response, "GM (Metro)")

    def test_queries_do_not_grow(self) -> None:
        """More ports and sources on a device need no more queries."""
        domain = self.make_domain("Metro")
        plan = self.make_ring(domain)
        device = plan.clocks[1].device
        self.tab(device)
        with CaptureQueriesContext(connection) as few:
            self.tab(device)
        for number in range(3, 9):
            self.make_source(
                self.make_port(plan.clocks[1], f"in{number}"), self.make_port(plan.gm, f"out{number}"), rank=number
            )
        with CaptureQueriesContext(connection) as many:
            self.tab(device)
        self.assertEqual(len(few), len(many))
