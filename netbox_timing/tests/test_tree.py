"""The timing tree page of a domain."""

import re
from typing import Any
from unittest import mock

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from netbox_timing.analysis.budget import PLANNING_NOTE, BudgetResult
from netbox_timing.analysis.warnings import TimingWarning, WarningReport
from netbox_timing.choices import ClockStatusChoices, PrimaryReferenceChoices, ProfileChoices, RoleChoices
from netbox_timing.models import ClockNode, TimingDomain
from netbox_timing.tests.pages import PageTestCase, cards, table_rows, without_token


def tree_url(domain: TimingDomain) -> str:
    """Return the address of the tree of a domain."""
    return reverse("plugins:netbox_timing:timingdomain_tree", args=[domain.pk])


class TreeTest(PageTestCase):
    """The tree shows every clock where the plan puts it."""

    user_permissions = ("netbox_timing.view_timingdomain", "netbox_timing.view_clocknode")

    def setUp(self) -> None:
        """Let the user view the whole plan."""
        super().setUp()
        self.allow("view_timingport", "view_timingsource")

    def tree(self, domain: TimingDomain) -> Any:
        """Return the page with the tree of a domain."""
        return self.page(tree_url(domain))

    @staticmethod
    def levels(response: Any) -> list[tuple[str, int]]:
        """Return the device name and the level of each clock from top to bottom."""
        return [(row["clock"].device.name, row["level"]) for row in response.context["rows"]]

    @staticmethod
    def cells(response: Any) -> dict[str, list[str]]:
        """Return the cells of each clock in the tree by the name of its device."""
        return {row[0]: row[1:] for row in table_rows(cards(response)["Timing tree"])}

    def test_nesting(self) -> None:
        """Every clock stands directly below its rank 1 upstream, one level deeper."""
        domain = self.make_domain("Metro")
        plan = self.make_chain(domain)
        leaf = self.make_clock(domain, "Leaf", RoleChoices.T_TSC)
        self.make_source(self.make_port(leaf), self.make_port(plan.clocks[1], "leaf"))
        response = self.tree(domain)
        self.assertEqual(self.levels(response), [("GM", 0), ("BC1", 1), ("BC2", 2), ("TSC", 3), ("Leaf", 2)])
        cells = self.cells(response)
        self.assertEqual(list(cells), ["GM", "BC1", "BC2", "TSC", "Leaf"])
        self.assertEqual(cells["GM"][:4], ["Planned", "—", "T-GM", "PRTC-A"])
        self.assertEqual(cells["Leaf"][:4], ["Planned", "BC1", "T-TSC", "—"])
        for clock in ClockNode.objects.all():
            self.assertContains(response, f'<a href="{clock.get_absolute_url()}">{clock.device}</a>')
        self.assertContains(response, 'class="mdi mdi-circle-small"', count=1 + 2 + 3 + 2)

    def test_names_do_not_break(self) -> None:
        """A name with hyphens stays on one line, with the dots before it and in the column of the upstream clock."""
        domain = self.make_domain("Metro")
        plan = self.make_chain(domain, names=("gm-1", "ru-103"), roles=("t-gm", "t-bc"))
        html = self.tree(domain).content.decode()
        gm, unit = (f'<a href="{clock.get_absolute_url()}">{clock.device}</a>' for clock in plan.clocks)
        dot = '<i class="mdi mdi-circle-small" aria-hidden="true"></i>'
        self.assertIn(f'<span class="text-nowrap">{gm}</span>', html)
        self.assertIn(f'<span class="text-nowrap">{dot}{unit}</span>', html)
        self.assertRegex(html, rf'<td class="text-nowrap">\s*{re.escape(gm)}\s*</td>')

    def test_deep_level_in_text(self) -> None:
        """Beyond twelve levels the indentation stays as it is, and the level is written behind the clock."""
        domain = self.make_domain("Metro")
        names = tuple(f"C{number}" for number in range(15))
        self.make_chain(domain, names=names, roles=("t-gm", *["t-bc"] * 14))
        response = self.tree(domain)
        self.assertEqual(self.levels(response), [(name, level) for level, name in enumerate(names)])
        rows = re.findall(r'<tr data-level="(\d+)">(.*?)</tr>', response.content.decode(), re.DOTALL)
        self.assertEqual([int(level) for level, _row in rows], list(range(15)))
        self.assertEqual([row.count("mdi-circle-small") for _level, row in rows], [*range(13), 12, 12])
        self.assertEqual(
            [re.findall(r">(level \d+)<", row) for _level, row in rows], [[]] * 13 + [["level 13"], ["level 14"]]
        )

    def test_roots(self) -> None:
        """Clocks with a reference and clocks without a rank 1 source stand at the top."""
        domain = self.make_domain("Metro")
        plan = self.make_chain(domain, names=("GM", "Own", "Below"), roles=("t-gm", "t-bc", "t-bc"))
        own = plan.clocks[1]
        own.primary_reference = PrimaryReferenceChoices.GNSS
        self.store(own)
        self.make_clock(domain, "Alone", RoleChoices.T_BC)
        backup = self.make_clock(domain, "Backup", RoleChoices.T_BC)
        self.make_source(self.make_port(backup), self.make_port(plan.gm, "backup"), rank=2)
        self.assertEqual(
            self.levels(self.tree(domain)), [("Alone", 0), ("Backup", 0), ("GM", 0), ("Own", 0), ("Below", 1)]
        )

    def test_every_clock_shown(self) -> None:
        """All clocks of the domain are shown once, whatever their status, and none of another domain."""
        domain = self.make_domain("Metro")
        plan = self.make_ring(domain, active=True)
        self.make_clock(domain, "Planned", RoleChoices.T_BC)
        self.make_clock(domain, "Leaving", RoleChoices.T_BC, status=ClockStatusChoices.DECOMMISSIONING)
        self.make_clock(self.make_domain("Other"), plan.gm.device, RoleChoices.T_BC)
        response = self.tree(domain)
        shown = [row["clock"].pk for row in response.context["rows"]]
        self.assertCountEqual(shown, domain.clocks.values_list("pk", flat=True))
        self.assertNotContains(response, "(Other)")
        self.assertNotContains(response, "may not view")

    def test_empty_domain(self) -> None:
        """A domain without clocks shows sentences in place of empty tables."""
        response = self.tree(self.make_domain("Metro"))
        self.assertContains(response, "This domain has no clocks.")
        self.assertContains(response, "There are no warnings.")
        self.assertNotContains(response, "<tbody>")

    def test_budget_colours(self) -> None:
        """Within budget, over budget and not judged differ in colour and text, and show their figures with a unit."""
        domain = self.make_domain("Metro", network_limit_ns=400, dynamic_allowance_ns=200)
        plan = self.make_chain(domain)
        plan.sources[2, 1].link_time_error_ns = None
        self.store(plan.sources[2, 1])
        plan.sources[4, 1].link_time_error_ns = 60
        self.store(plan.sources[4, 1])
        unknown = self.make_clock(domain, "Alone", RoleChoices.T_BC, performance_class="A")
        response = self.tree(domain)
        cells = self.cells(response)
        self.assertEqual(cells["GM"][1], "Within budget sum 100 ns, 100 ns remaining")
        missing = "1 link without a known time error is missing from the sum"
        self.assertEqual(cells["BC1"][1], "Within budget, 1 link unknown sum 120 ns, 80 ns remaining")
        self.assertEqual(cells["TSC"][1], f"Over budget sum 230 ns, over by 30 ns {missing}")
        (over,) = [row for row in table_rows(cards(response)["Warnings"]) if row[0] == "Budget exceeded"]
        self.assertEqual(
            over[1:],
            [
                "TSC is over its budget: the sum is 230 ns, 30 ns too much; "
                "the time error of 1 link is not known and missing from the sum.",
                "Clock: TSC",
            ],
        )
        self.assertRegex(cells[str(unknown.device)][1], r"^Not judged \S+")
        for color, text in (("green", "Within budget"), ("red", "Over budget"), ("gray", "Not judged")):
            self.assertContains(response, f'<span class="badge text-bg-{color}">{text}</span>')

    def test_budget_with_unknown_links(self) -> None:
        """Within budget with unknown links has neither the good nor the bad colour and says how many there are."""
        domain = self.make_domain("Metro", network_limit_ns=1100, dynamic_allowance_ns=200)
        plan = self.make_chain(domain)
        results = {
            plan.clocks[0].pk: BudgetResult("within", sum_ns=100, remaining_ns=800),
            plan.clocks[1].pk: BudgetResult("within", sum_ns=120, remaining_ns=780, missing_links=1),
            plan.clocks[2].pk: BudgetResult("within", sum_ns=140, remaining_ns=760, missing_links=2),
            plan.clocks[3].pk: BudgetResult("over", sum_ns=901, remaining_ns=-1, missing_links=2),
        }
        with mock.patch("netbox_timing.analysis.tree.domain_budgets", return_value=results):
            html = self.tree(domain).content.decode()
        badges = re.findall(r'<span class="badge text-bg-(\w+)[^"]*">\s*([^<]*budget[^<]*?)\s*</span>', html)
        self.assertEqual(
            badges,
            [
                ("green", "Within budget"),
                ("yellow", "Within budget, 1 link unknown"),
                ("yellow", "Within budget, 2 links unknown"),
                ("red", "Over budget"),
            ],
        )

    def test_budget_markup(self) -> None:
        """Each state has its own colour, text and figures; a clock without a result shows a dash."""
        domain = self.make_domain("Metro", network_limit_ns=1100, dynamic_allowance_ns=200)
        plan = self.make_chain(domain)
        results = {
            plan.clocks[0].pk: BudgetResult("within", sum_ns=900, remaining_ns=0),
            plan.clocks[1].pk: BudgetResult("over", sum_ns=901, remaining_ns=-1, missing_links=2),
            plan.clocks[2].pk: BudgetResult("not_judged", reasons=("one <b>reason</b>", "and another")),
        }
        with mock.patch("netbox_timing.analysis.tree.domain_budgets", return_value=results):
            response = self.tree(domain)
        self.assertEqual(
            [cells[1] for cells in self.cells(response).values()],
            [
                "Within budget sum 900 ns, 0 ns remaining",
                "Over budget sum 901 ns, over by 1 ns 2 links without a known time error are missing from the sum",
                "Not judged one <b>reason</b> and another",
                "—",
            ],
        )
        for color, text in (("green", "Within budget"), ("red", "Over budget"), ("gray", "Not judged")):
            self.assertContains(response, f'<span class="badge text-bg-{color}">{text}</span>', count=1)
        self.assertNotContains(response, "<b>reason</b>")
        self.assertInHTML("<li>one &lt;b&gt;reason&lt;/b&gt;</li>", response.content.decode())
        self.assertInHTML("<li>and another</li>", response.content.decode())

    def test_warnings_listed(self) -> None:
        """The warnings of the domain stand below the tree."""
        domain = self.make_domain("Metro")
        self.make_chain(domain)
        response = self.tree(domain)
        headings = list(cards(response))
        self.assertLess(headings.index("Timing tree"), headings.index("Warnings"))
        rows = table_rows(cards(response)["Warnings"])
        self.assertEqual([row[0] for row in rows].count("SyncE missing"), 3)
        self.assertEqual(
            [row[1:] for row in rows if row[0] == "SyncE missing"],
            [
                [
                    f"{clock} rank 1: SyncE is not enabled on {clock} up, {upstream} down, "
                    "but the profile relies on physical layer frequency.",
                    "Source: rank 1 Receiving port: up Upstream port: down",
                ]
                for clock, upstream in (("BC1", "GM"), ("BC2", "BC1"), ("TSC", "BC2"))
            ],
        )

    def test_no_budget(self) -> None:
        """A domain with another profile or without both limits has no budget column and no note about it."""
        with_budget = self.make_domain("Metro", network_limit_ns=1100, dynamic_allowance_ns=200)
        no_limits = self.make_domain("Rural", network_limit_ns=None, dynamic_allowance_ns=None)
        other_profile = self.make_domain("Partial", ProfileChoices.G8275_2)
        for domain, shown in ((with_budget, True), (no_limits, False), (other_profile, False)):
            with self.subTest(domain=domain.name):
                self.make_clock(domain, f"GM {domain}", RoleChoices.T_GM, primary_reference="prtc-a")
                response = self.tree(domain)
                columns = re.findall(r"<th[^>]*>([^<]*)</th>", cards(response)["Timing tree"])
                self.assertEqual(columns[:2] == ["Clock", "Status"], True)
                self.assertEqual("Time-error budget" in columns, shown)
                self.assertEqual(len(self.cells(response)[f"GM {domain}"]), len(columns) - 1)
                (self.assertContains if shown else self.assertNotContains)(response, str(PLANNING_NOTE))

    def test_names_without_the_domain(self) -> None:
        """The page of one domain does not repeat it at a clock, not even in a budget reason or a warning."""
        domain = self.make_domain("Metro", network_limit_ns=1100, dynamic_allowance_ns=200)
        self.make_chain(domain)
        self.make_clock(domain, "Alone", RoleChoices.T_BC)
        response = self.tree(domain)
        self.assertEqual(
            self.cells(response)["Alone"][1],
            "Not judged Alone has no performance class The chain ends at Alone, which has no primary reference",
        )
        self.assertNotContains(response, "(Metro)")

    def test_warning_markup(self) -> None:
        """A warning names its rows with links; a neutral line has another colour; left out ones are mentioned."""
        domain = self.make_domain("Metro")
        plan = self.make_chain(domain)
        source = plan.sources[2, 1]
        report = WarningReport(
            warnings=(
                TimingWarning("synce-missing", "No <i>SyncE</i>", (plan.clocks[1],), (source.port,), source),
                TimingWarning("hop-without-ptp", "No cable path", (plan.clocks[2],), neutral=True),
            ),
            hidden=True,
        )
        with mock.patch("netbox_timing.analysis.tree.domain_warnings", return_value=report):
            response = self.tree(domain)
        self.assertEqual(
            table_rows(cards(response)["Warnings"]),
            [
                ["SyncE missing", "No <i>SyncE</i>", "Source: rank 1 Receiving port: BC1 up Upstream port: GM down"],
                ["Hop not judged", "No cable path", "Clock: BC2"],
            ],
        )
        self.assertNotContains(response, "<i>SyncE</i>")
        self.assertContains(response, '<span class="badge text-bg-yellow">SyncE missing</span>')
        self.assertContains(response, '<span class="badge text-bg-gray">Hop not judged</span>')
        self.assertContains(
            response, f'<li>Source: <a href="{source.get_absolute_url()}" class="d-inline-block">rank 1</a></li>'
        )
        self.assertContains(response, "Warnings that name rows you may not view are left out.")

    def test_names_of_concerned_rows_break(self) -> None:
        """The name of an interface breaks after an underscore or a slash, and is escaped."""
        domain = self.make_domain("Metro")
        clock = self.make_clock(domain, "BC", RoleChoices.T_BC)
        port = self.make_port(clock, "<b>_a/1/0")
        report = WarningReport(warnings=(TimingWarning("moved", "Moved", (clock,), (port,)),), hidden=False)
        with mock.patch("netbox_timing.analysis.tree.domain_warnings", return_value=report):
            response = self.tree(domain)
        self.assertContains(response, ' class="d-inline-block">BC &lt;b&gt;_<wbr>a/<wbr>1/<wbr>0</a></li>')

    def test_decommissioning(self) -> None:
        """A decommissioning clock is shown and not judged, raises no warning and counts on the chain of others."""
        domain = self.make_domain("Metro", network_limit_ns=1100, dynamic_allowance_ns=200)
        plan = self.make_chain(domain)
        leaving = plan.clocks[1]
        leaving.status = ClockStatusChoices.DECOMMISSIONING
        self.store(leaving)
        response = self.tree(domain)
        self.assertEqual(self.levels(response), [("GM", 0), ("BC1", 1), ("BC2", 2), ("TSC", 3)])
        cells = self.cells(response)
        self.assertEqual(cells["BC1"][0], "Decommissioning")
        self.assertEqual(cells["BC1"][1], "Not judged BC1 is being decommissioned")
        self.assertEqual(cells["BC2"][1], "Within budget sum 160 ns, 740 ns remaining")
        receivers = [warning.clocks[0] for warning in response.context["warnings"]]
        self.assertNotIn(leaving, receivers)
        self.assertIn(plan.clocks[2], receivers)

    def test_hidden_upstream(self) -> None:
        """A clock below a hidden one stands at the top and is marked, and the hidden one is not named."""
        domain = self.make_domain("Metro")
        plan = self.make_chain(domain)
        self.remove_permissions("netbox_timing.view_clocknode")
        self.grant(self.user, "netbox_timing.view_clocknode", {"device__name__in": ["GM", "BC2", "TSC"]})
        response = self.tree(domain)
        self.assertEqual(self.levels(response), [("BC2", 0), ("TSC", 1), ("GM", 0)])
        self.assertEqual(self.cells(response)["BC2"][1], "Not visible to you")
        self.assertEqual(self.cells(response)["GM"][1], "—")
        self.assertContains(response, "This domain holds rows that you may not view.")
        self.assertNotIn(plan.clocks[1].device.name, without_token(response))

    def test_all_clocks_hidden(self) -> None:
        """A domain whose clocks are all hidden does not claim to be empty."""
        domain = self.make_domain("Metro")
        self.make_chain(domain)
        self.remove_permissions("netbox_timing.view_clocknode")
        response = self.tree(domain)
        self.assertContains(response, "This domain has no clocks that you may view.")
        self.assertNotContains(response, "This domain has no clocks.")

    def test_permission(self) -> None:
        """The page needs the view permission for the domain."""
        shown, hidden = self.make_domain("Shown"), self.make_domain("Hidden")
        self.remove_permissions("netbox_timing.view_timingdomain")
        self.page(tree_url(shown), 403)
        self.grant(self.user, "netbox_timing.view_timingdomain", {"name": "Shown"})
        self.page(tree_url(shown))
        self.page(tree_url(hidden), 404)

    def test_queries_do_not_grow(self) -> None:
        """A larger plan needs no more queries."""
        profile = ProfileChoices.IEEE1588_HA
        roles = ("grandmaster", *["boundary"] * 9)
        counts = []
        for size in (2, 10):
            domain = self.make_domain(f"Plan {size}", profile)
            names = tuple(f"Clock {size}-{number}" for number in range(size))
            self.make_chain(domain, names, roles[:size], reference=None, performance_class=None)
            self.tree(domain)
            with CaptureQueriesContext(
                connection,
            ) as queries:
                self.tree(domain)
            counts.append(len(queries))
        self.assertEqual(counts[0], counts[1])
