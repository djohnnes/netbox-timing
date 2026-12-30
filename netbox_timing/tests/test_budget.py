"""The time-error budget of the clocks of a G.8275.1 domain."""

from pathlib import Path
from typing import Any

from django.test import TestCase
from django.urls import reverse
from users.models import User

import netbox_timing
from netbox_timing.analysis.budget import HIDDEN_REASON, PLANNING_NOTE, BudgetResult, domain_budgets, has_budget
from netbox_timing.analysis.tree import domain_tree
from netbox_timing.models import ClockNode, TimingDomain
from netbox_timing.tests.analysis import AnalysisMixin
from netbox_timing.tests.base import Plan

GM_BC_TSC = ("t-gm", "t-bc", "t-tsc")


class BudgetMixin(AnalysisMixin):
    """Short ways to a chain with a budget and to the results of its clocks."""

    @classmethod
    def make_budget_domain(cls, name: str = "Budget", limit: int = 1100, allowance: int = 200) -> TimingDomain:
        """Create a G.8275.1 domain with both limits."""
        return cls.make_domain(name, network_limit_ns=limit, dynamic_allowance_ns=allowance)

    @classmethod
    def make_short_chain(cls, domain: TimingDomain, prefix: str = "", **fields: Any) -> Plan:
        """Create the chain T-GM > T-BC > T-TSC."""
        return cls.make_chain(domain, names=(f"{prefix}GM", f"{prefix}BC", f"{prefix}TSC"), roles=GM_BC_TSC, **fields)

    @staticmethod
    def result(clock: ClockNode, user: User | None = None) -> BudgetResult:
        """Return the budget of one clock, computed from the database."""
        return domain_budgets(clock.domain, user)[clock.pk]


class BudgetTest(BudgetMixin, TestCase):
    """The sum, the limit and the reasons why a clock is not judged."""

    def test_scope(self) -> None:
        """Only a G.8275.1 domain with both limits has results; the others have neither result nor colour."""
        judged = self.make_budget_domain()
        without_limits = self.make_domain("Without limits")
        other_profile = self.make_domain("Other profile", "g8275-2")
        for domain, roles in (
            (judged, GM_BC_TSC),
            (without_limits, GM_BC_TSC),
            (other_profile, ("t-gm", "t-bc-p", "t-tsc-p")),
        ):
            names = tuple(f"{domain} {number}" for number in range(3))
            self.make_chain(domain, names=names, roles=roles)
        self.assertEqual(set(domain_budgets(judged, None)), set(judged.clocks.values_list("pk", flat=True)))
        self.assertEqual({result.color for result in domain_budgets(judged, None).values()}, {"green"})
        for domain in (without_limits, other_profile):
            with self.subTest(domain=domain):
                self.assertEqual(domain_budgets(domain, None), {})
                self.assertIsNone(domain_tree(domain, None).tree[0].budget)
        one_limit = {"profile": "g8275-1", "network_limit_ns": 1100}
        self.assertFalse(has_budget(TimingDomain(**one_limit)))
        self.assertFalse(has_budget(TimingDomain(profile="g8275-1", dynamic_allowance_ns=200)))
        self.assertTrue(has_budget(TimingDomain(**one_limit, dynamic_allowance_ns=200)))
        self.assertFalse(has_budget(TimingDomain(profile="g8275-2", network_limit_ns=1100, dynamic_allowance_ns=200)))

    def test_worked_chain(self) -> None:
        """Reference, class limits and link errors add up along the chain, clock by clock."""
        plan = self.make_chain(self.make_budget_domain())
        results = domain_budgets(plan.domain, None)
        self.assertEqual([results[clock.pk].sum_ns for clock in plan.clocks], [100, 130, 160, 190])
        self.assertEqual([results[clock.pk].remaining_ns for clock in plan.clocks], [800, 770, 740, 710])
        self.assertEqual({result.state for result in results.values()}, {"within"})

    def test_sum_shown_within(self) -> None:
        """A result within budget is shown with its sum and what remains."""
        plan = self.make_chain(self.make_budget_domain())
        result = self.result(plan.clocks[-1])
        self.assertEqual(result, BudgetResult(state="within", sum_ns=190, remaining_ns=710))
        self.assertEqual(result.text, "Within budget: sum 190 ns, 710 ns remaining")
        self.assertIsNone(result.over_by_ns)

    def test_decommissioning_clock_counted(self) -> None:
        """A decommissioning clock is not judged itself, but counts on the chains through it."""
        plan = self.make_chain(self.make_budget_domain())
        self.change(plan.clocks[1], status="decommissioning")
        self.assertEqual(self.result(plan.clocks[-1]), BudgetResult(state="within", sum_ns=190, remaining_ns=710))
        result = self.result(plan.clocks[1])
        self.assertEqual(result.state, "not_judged")
        self.assertEqual(result.reasons, ("BC1 (Budget) is being decommissioned",))
        self.assertIsNone(result.sum_ns)

    def test_reference_terms(self) -> None:
        """A T-GM has the accuracy of its reference; a T-BC with a reference adds the limit of its class."""
        domain = self.make_budget_domain()
        for reference, accuracy in (("prtc-a", 100), ("prtc-b", 40), ("eprtc", 30)):
            with self.subTest(reference=reference):
                gm = self.make_clock(domain, f"GM {reference}", "t-gm", primary_reference=reference)
                self.assertEqual(self.result(gm).sum_ns, accuracy)
        boundary = self.make_clock(domain, "BC", "t-bc", primary_reference="prtc-b", performance_class="B")
        self.assertEqual(self.result(boundary).sum_ns, 60)

    def test_reference_before_source(self) -> None:
        """A clock with a reference uses it although it has a rank 1 source."""
        plan = self.make_short_chain(self.make_budget_domain())
        self.change(plan.clocks[1], primary_reference="prtc-b")
        self.assertEqual(self.result(plan.clocks[1]).sum_ns, 60)
        self.assertEqual(self.result(plan.clocks[2]).sum_ns, 90)

    def test_class_limits(self) -> None:
        """Classes A, B and C add 50, 20 and 10 ns, whatever the role of the clock is."""
        domain = self.make_budget_domain()
        for role in ("t-bc", "t-tsc", "t-tc"):
            for performance_class, limit in (("A", 50), ("B", 20), ("C", 10)):
                with self.subTest(role=role, performance_class=performance_class):
                    name = f"{role} {performance_class}"
                    plan = self.make_chain(
                        domain,
                        names=(f"GM {name}", name),
                        roles=("t-gm", role),
                        reference="prtc-b",
                        performance_class=performance_class,
                        link_time_error_ns=0,
                    )
                    self.assertEqual(self.result(plan.clocks[1]).sum_ns, 40 + limit)
        plan = self.make_chain(
            domain,
            names=("GM", "TC", "TSC"),
            roles=("t-gm", "t-tc", "t-tsc"),
            reference="prtc-b",
            link_time_error_ns=0,
        )
        self.change(plan.clocks[1], performance_class="C")
        self.change(plan.clocks[2], performance_class="A")
        self.assertEqual(self.result(plan.clocks[2]).sum_ns, 100)

    def test_boundary(self) -> None:
        """The sum may reach the limit minus the allowance; one more nanosecond is over budget."""
        domain = self.make_budget_domain(limit=300, allowance=100)
        plan = self.make_short_chain(domain, performance_class="A", link_time_error_ns=0)
        result = self.result(plan.clocks[2])
        self.assertEqual(result, BudgetResult(state="within", sum_ns=200, remaining_ns=0))
        self.assertIsNone(result.over_by_ns)
        self.assertEqual(result.color, "green")
        self.change(plan.sources[2, 1], link_time_error_ns=1)
        result = self.result(plan.clocks[2])
        self.assertEqual(result, BudgetResult(state="over", sum_ns=201, remaining_ns=-1))
        self.assertEqual(result.over_by_ns, 1)
        self.assertEqual(result.color, "red")
        self.assertEqual(result.text, "Over budget: sum 201 ns, over by 1 ns")

    def test_default_limits(self) -> None:
        """The limits 1100 and 200 leave 900 ns."""
        plan = self.make_chain(self.make_budget_domain(), performance_class="A", link_time_error_ns=0)
        self.change(plan.sources[2, 1], link_time_error_ns=650)
        self.assertEqual(self.result(plan.clocks[3]), BudgetResult(state="within", sum_ns=900, remaining_ns=0))
        self.change(plan.sources[2, 1], link_time_error_ns=651)
        self.assertEqual(self.result(plan.clocks[3]), BudgetResult(state="over", sum_ns=901, remaining_ns=-1))

    def test_unknown_links(self) -> None:
        """An unknown link error counts as 0, and the result says how many links are missing."""
        plan = self.make_chain(self.make_budget_domain(), link_time_error_ns=None)
        self.change(plan.sources[3, 1], link_time_error_ns=10)
        result = self.result(plan.clocks[3])
        self.assertEqual(result, BudgetResult(state="within", sum_ns=170, remaining_ns=730, missing_links=2))
        self.assertEqual(
            result.text,
            "Within budget: sum 170 ns, 730 ns remaining; "
            "the time errors of 2 links are not known and missing from the sum",
        )
        self.assertEqual(self.result(plan.clocks[1]).missing_links, 1)
        self.assertIn("the time error of 1 link is not known", self.result(plan.clocks[1]).text)
        self.change(plan.sources[2, 1], link_time_error_ns=0)
        self.assertEqual(self.result(plan.clocks[1]).missing_links, 0)

    def test_not_judged_no_class(self) -> None:
        """A clock without a performance class is not judged, nor is any clock below it."""
        plan = self.make_short_chain(self.make_budget_domain())
        self.change(plan.clocks[1], performance_class=None)
        reasons = ("BC (Budget) has no performance class",)
        for clock in plan.clocks[1:]:
            self.assertEqual(self.result(clock), BudgetResult(state="not_judged", reasons=reasons))
        self.assertEqual(self.result(plan.gm).state, "within")
        result = self.result(plan.clocks[1])
        self.assertEqual(result.color, "gray")
        self.assertEqual(result.text, "Not judged: BC (Budget) has no performance class")

    def test_not_judged_class_d(self) -> None:
        """A clock of class D is not judged."""
        plan = self.make_short_chain(self.make_budget_domain())
        self.change(plan.clocks[2], performance_class="D")
        self.assertEqual(
            self.result(plan.clocks[2]).reasons,
            ("TSC (Budget) has performance class D, whose constant time error is not specified",),
        )
        self.assertEqual(self.result(plan.clocks[1]).state, "within")

    def test_not_judged_class_d_upstream(self) -> None:
        """A class D clock further up the chain counts too, and the reason names it."""
        plan = self.make_short_chain(self.make_budget_domain())
        self.change(plan.clocks[1], performance_class="D")
        result = self.result(plan.clocks[2])
        self.assertEqual(result.state, "not_judged")
        self.assertEqual(
            result.reasons, ("BC (Budget) has performance class D, whose constant time error is not specified",)
        )

    def test_not_judged_gnss_other(self) -> None:
        """A reference without a stated accuracy is not judged, for the T-GM and the clocks below it."""
        domain = self.make_budget_domain()
        for reference, label in (("gnss", "GNSS"), ("other", "Other")):
            with self.subTest(reference=reference):
                plan = self.make_short_chain(domain, prefix=f"{label} ", reference=reference)
                reasons = (f"The accuracy of the reference {label} of {label} GM (Budget) is not specified",)
                for clock in plan.clocks:
                    self.assertEqual(self.result(clock), BudgetResult(state="not_judged", reasons=reasons))

    def test_not_judged_no_reference(self) -> None:
        """A chain that ends without a reference is not judged; the reason names its last clock."""
        plan = self.make_short_chain(self.make_budget_domain(), reference=None)
        reasons = ("The chain ends at GM (Budget), which has no primary reference",)
        for clock in plan.clocks:
            self.assertEqual(self.result(clock), BudgetResult(state="not_judged", reasons=reasons))

    def test_all_reasons_listed(self) -> None:
        """Every reason that applies is listed, from the clock to its reference."""
        plan = self.make_short_chain(self.make_budget_domain(), reference="gnss")
        self.change(plan.clocks[1], performance_class="D")
        self.change(plan.clocks[2], performance_class=None, status="decommissioning")
        self.assertEqual(
            self.result(plan.clocks[2]).reasons,
            (
                "TSC (Budget) is being decommissioned",
                "TSC (Budget) has no performance class",
                "BC (Budget) has performance class D, whose constant time error is not specified",
                "The accuracy of the reference GNSS of GM (Budget) is not specified",
            ),
        )

    def test_planning_note(self) -> None:
        """The sentence for the pages says what the sum is and what it leaves out."""
        self.assertIn("planning figure for normal operation", str(PLANNING_NOTE))
        self.assertIn("Holdover and rearrangements are not part of it", str(PLANNING_NOTE))

    def test_planning_figure_wording(self) -> None:
        """The pages with budget results and the documentation call the budget a planning figure."""
        plan = self.make_chain(self.make_budget_domain())
        client = self.make_admin_client()
        urls = (
            reverse("plugins:netbox_timing:timingdomain_tree", args=[plan.domain.pk]),
            reverse("dcim:device_timing", args=[plan.gm.device_id]),
        )
        for url in urls:
            with self.subTest(url=url):
                self.assertContains(client.get(url), str(PLANNING_NOTE))
        # The repository lies beside the package, or is mounted next to NetBox when only the package is mounted into it.
        package = Path(netbox_timing.__file__).resolve().parent
        roots = [root for root in (package.parent, Path("/opt/netbox_timing")) if (root / "mkdocs.yml").is_file()]
        self.assertTrue(roots, "the documentation was not found")
        pages = [page for root in roots for page in (root / "docs").glob("**/*.md")]
        texts = [" ".join(page.read_text(encoding="utf-8").split()) for page in pages]
        self.assertTrue(any("planning figure for normal operation" in text for text in texts))


class BudgetHiddenRowsTest(BudgetMixin, TestCase):
    """A result never rests openly on rows the user may not view."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a chain of four clocks."""
        cls.plan = cls.make_chain(cls.make_budget_domain())

    def test_hidden_clock(self) -> None:
        """The hidden clock has no result, the clocks below it are not judged, those above it are."""
        gm, hidden, below, last = self.plan.clocks
        results = domain_budgets(self.plan.domain, self.make_viewer_without(hidden))
        self.assertEqual(set(results), {gm.pk, below.pk, last.pk})
        self.assertEqual(results[gm.pk].sum_ns, 100)
        for clock in (below, last):
            self.assertEqual(results[clock.pk], BudgetResult(state="not_judged", reasons=(str(HIDDEN_REASON),)))
        self.assertEqual(str(HIDDEN_REASON), "Part of the chain is not visible to you")

    def test_hidden_source_and_ports(self) -> None:
        """A hidden source or port hides the figures of the chain, but of no other."""
        source = self.plan.sources[4, 1]
        for row in (source, source.port, source.upstream):
            with self.subTest(row=row):
                results = domain_budgets(self.plan.domain, self.make_viewer_without(row))
                self.assertEqual(results[self.plan.clocks[3].pk].reasons, (str(HIDDEN_REASON),))
                self.assertIsNone(results[self.plan.clocks[3].pk].sum_ns)
                self.assertEqual(results[self.plan.clocks[2].pk].sum_ns, 160)

    def test_queries_do_not_grow(self) -> None:
        """The plan is read once, however many clocks there are."""
        with self.assertNumQueries(15):
            domain_budgets(self.plan.domain, None)
