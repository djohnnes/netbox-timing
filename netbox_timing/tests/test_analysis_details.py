"""Details of the analyses: the results a caller gets, their defaults, and values at the edge of a rule."""

import signal
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import FrozenInstanceError
from typing import Any
from unittest.mock import patch

from dcim.models import Cable, CablePath, Device, Interface
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase
from users.models import User

from netbox_timing.analysis.budget import BudgetResult, no_budget_reason
from netbox_timing.analysis.chain import PrimaryChain, SourcePlan, VisibleRows, walk
from netbox_timing.analysis.drift import (
    DriftClock,
    DriftEntry,
    DriftNotJudged,
    DriftResult,
    _is_text,
    _Match,
    _Meaning,
    compare,
    load_text,
)
from netbox_timing.analysis.failure import FailureEntry, FailureResult, _read_id, answer_failure
from netbox_timing.analysis.tree import DomainTree, TreeNode, domain_tree
from netbox_timing.analysis.warnings import TimingWarning, WarningReport, domain_warnings
from netbox_timing.analysis.wording import PlanText
from netbox_timing.models import ClockNode, TimingPort, TimingSource
from netbox_timing.reading import clock_links, sorted_clocks, sorted_ports, sorted_sources, with_related
from netbox_timing.tests.analysis import AnalysisMixin
from netbox_timing.tests.test_failure import FailureMixin
from netbox_timing.tests.test_growth import queries
from netbox_timing.tests.test_warnings import WarningsMixin

RESULTS: dict[type, str] = {
    BudgetResult: "state",
    PrimaryChain: "clocks",
    VisibleRows: "ports",
    DriftEntry: "position",
    DriftClock: "rank",
    DriftNotJudged: "reason",
    DriftResult: "ignored",
    _Meaning: "hidden",
    _Match: "port",
    FailureEntry: "source",
    FailureResult: "primary",
    TreeNode: "children",
    DomainTree: "tree",
    TimingWarning: "message",
    WarningReport: "hidden",
}


@contextmanager
def time_limit(seconds: int = 30) -> Iterator[None]:
    """End a block that does not come to an end by itself with an error."""

    def stop(*_args: Any) -> None:
        """Interrupt whatever runs."""
        raise TimeoutError("The answer takes too long.")

    before = signal.signal(signal.SIGALRM, stop)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, before)


class ResultTest(SimpleTestCase):
    """What the analyses return."""

    def test_results_cannot_be_changed(self) -> None:
        """No result can be changed after it was computed, because several parts of a page share it."""
        for kind, field in RESULTS.items():
            with self.subTest(kind=kind.__name__), self.assertRaises(FrozenInstanceError):
                setattr(object.__new__(kind), field, None)

    def test_empty_results(self) -> None:
        """A result without details holds nothing, hides nothing and counts nothing."""
        nothing: tuple[Any, ...] = ()
        drift = DriftResult()
        self.assertEqual((drift.primary, drift.unknown_entries, drift.not_judged), (nothing, nothing, nothing))
        self.assertEqual((drift.ignored, drift.hidden_rows), (0, False))
        budget = BudgetResult(state="within")
        self.assertEqual((budget.sum_ns, budget.remaining_ns, budget.missing_links), (None, None, 0))
        meaning = _Meaning()
        self.assertEqual((meaning.interfaces, meaning.hidden), (nothing, False))
        report = WarningReport()
        self.assertEqual((report.warnings, report.hidden), (nothing, False))
        clock: Any = object()
        entry = FailureEntry(clock=clock)
        self.assertEqual((entry.rank, entry.free_running, entry.source_hidden), (None, False, False))
        result = FailureResult(clock=clock)
        self.assertEqual((result.primary, result.holdover, result.hidden_rows), (nothing, nothing, False))

    def test_budget_words(self) -> None:
        """A sum without missing links has no text about them, and only the hidden reason alone means hidden rows."""
        self.assertEqual(BudgetResult(state="within", sum_ns=1, remaining_ns=0).missing_text, "")
        hidden = "Part of the chain is not visible to you"
        for reasons, expected in (((hidden,), True), ((), False), (("Other",), False), ((hidden, "Other"), False)):
            with self.subTest(reasons=reasons):
                self.assertIs(BudgetResult(state="not_judged", reasons=reasons).rests_on_hidden, expected)

    def test_budget_edge_and_colours(self) -> None:
        """Nothing left is still within the budget, and an unknown link takes the good colour away, not the bad one."""
        cases: tuple[tuple[str, int | None, int, int | None, str], ...] = (
            ("within", 0, 0, None, "green"),
            ("within", 1, 2, None, "yellow"),
            ("over", -1, 0, 1, "red"),
            ("over", -7, 2, 7, "red"),
            ("not_judged", None, 0, None, "gray"),
        )
        for state, remaining, missing, over, color in cases:
            with self.subTest(state=state, remaining=remaining, missing=missing):
                result = BudgetResult(state=state, sum_ns=100, remaining_ns=remaining, missing_links=missing)
                self.assertEqual((result.over_by_ns, result.color), (over, color))

    def test_id_of_a_request(self) -> None:
        """A number or up to 19 decimal digits are an ID, and nothing else is."""
        cases: tuple[tuple[Any, int | None], ...] = (
            (5, 5),
            (-3, -3),
            ("7", 7),
            ("1" * 19, 1111111111111111111),
            ("1" * 20, None),
            ("-3", None),
            ("", None),
            ("٣", None),
            (True, None),
            (2.0, None),
        )
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(_read_id(value), expected)

    def test_half_character(self) -> None:
        """Pasted text with half of a character pair is read; the entry that holds it is refused later."""
        self.assertEqual(load_text('["\ud800"]'), ["\ud800"])

    def test_text_that_can_be_looked_for(self) -> None:
        """A null character and half of a character pair are in no name; the answer is a plain yes or no."""
        for value, expected in (
            ("eth1", True),
            ("", True),
            ("a\x00", False),
            ("\ud800", False),
            (1, False),
            (None, False),
        ):
            with self.subTest(value=value):
                self.assertIs(_is_text(value), expected)

    def test_warning_about_several_rows(self) -> None:
        """A warning concerns whoever has one of its clocks or ports, and an unknown kind is named by its code."""
        rows: Any = {number: ClockNode(pk=number) for number in (1, 2)}
        ports = (TimingPort(pk=1), TimingPort(pk=8))
        warning = TimingWarning(code="something", message="Text", clocks=(rows[1], rows[2]), ports=ports)
        self.assertEqual((warning.label, warning.neutral), ("something", False))
        self.assertEqual(warning.objects, (rows[1], rows[2], *ports))
        for clocks, port_ids, expected in (
            ([1], [], True),
            ([2, 9], [], True),
            ([], [8], True),
            ([8], [2], False),
            ([], [], False),
        ):
            with self.subTest(clocks=clocks, ports=port_ids):
                self.assertIs(warning.concerns(clocks, port_ids), expected)
        self.assertIs(warning.concerns([8]), False)


class WalkTest(SimpleTestCase):
    """Following one ID after the other."""

    def test_loops_and_ends(self) -> None:
        """Every ID is met once, also when the way leads back to the start or into a loop further on."""
        for steps, expected in (
            ({}, [1]),
            ({1: 2, 2: 3}, [1, 2, 3]),
            ({1: 1}, [1]),
            ({1: 2, 2: 1}, [1, 2]),
            ({1: 2, 2: 3, 3: 2}, [1, 2, 3]),
        ):
            with self.subTest(steps=steps), time_limit(5):
                self.assertEqual(walk(1, steps.get), expected)


class PlanTest(AnalysisMixin, TestCase):
    """The plan that every analysis starts from."""

    def test_budget_reason_of_a_domain_with_budget(self) -> None:
        """A domain with both limits has no reason to be without a budget."""
        domain = self.make_domain(network_limit_ns=1100, dynamic_allowance_ns=200)
        self.assertEqual(no_budget_reason(domain), "")

    def test_plan_without_a_user_hides_nothing(self) -> None:
        """Without a user every row counts as visible, and the answer is a plain no."""
        chain = self.make_chain(self.make_domain())
        plan = SourcePlan.for_domain(chain.domain)
        self.assertIs(plan.has_hidden_rows, False)
        for clock in chain.clocks:
            self.assertIs(plan.upstream_hidden(clock.pk), False)

    def test_backup_source_is_not_the_primary_one(self) -> None:
        """A clock whose only source has rank 2 has no primary source, and its chain ends at itself."""
        plan = self.make_chain(self.make_domain())
        source = plan.sources[2, 1]
        TimingSource.objects.filter(pk=source.pk).update(rank=2)
        found = SourcePlan.for_domain(plan.domain)
        self.assertIsNone(found.primary_source(source.clock_id))
        self.assertEqual(found.primary_chain(source.clock_id).clocks, (source.clock,))
        self.assertEqual([row.pk for row in found.sources[source.clock_id]], [source.pk])

    def test_upstream_in_another_domain(self) -> None:
        """A chain ends where its next clock is not in the domain, however that came about."""
        plan = self.make_chain(self.make_domain())
        gm, one, two, _last = plan.clocks
        ClockNode.objects.filter(pk=gm.pk).update(domain=self.make_domain("Other"))
        found = SourcePlan.for_domain(plan.domain)
        self.assertEqual(found.primary_chain(two.pk).clocks, (two, one))
        self.assertEqual(found.primary_chain(two.pk).sources, (plan.sources[3, 1],))

    def test_rows_that_name_a_clock_share_it(self) -> None:
        """Every row of a plan names the one object of its clock, so that no text needs a further query."""
        plan = SourcePlan.for_domain(self.make_chain(self.make_domain()).domain)
        for sources in plan.sources.values():
            for source in sources:
                self.assertIs(source.clock, plan.clocks[source.clock_id])
                self.assertIs(source.port.clock, plan.clocks[source.port.clock_id])
                self.assertIs(source.upstream.clock, plan.clocks[source.upstream.clock_id])

    def test_part_of_a_plan(self) -> None:
        """Sources of clocks that are not given are left out, and only rows of the given clocks are asked for."""
        chain = self.make_chain(self.make_domain())
        one = chain.clocks[1]
        plan = SourcePlan([one], chain.sources.values())
        self.assertEqual(plan.sources, {one.pk: [chain.sources[2, 1]]})
        visible = VisibleRows.for_clocks([one.pk], self.make_viewer_without(chain.clocks[3]))
        self.assertEqual(visible.clocks, {one.pk})
        self.assertEqual(visible.ports, {port.pk for port in one.ports.all()})
        self.assertEqual(visible.sources, {chain.sources[2, 1].pk})

    def test_short_wording(self) -> None:
        """A text has a short wording without the domain and knows the clocks it names, also inside another text."""
        chain = self.make_chain(self.make_domain())
        gm, one, *_rest = chain.clocks
        source = chain.sources[2, 1]
        inner = PlanText.fill("%(source)s, %(number)02d %(word)s", source=source, number=7, word="ns")
        self.assertEqual((inner, inner.short), ("BC1 (Domain) rank 1, 07 ns", "BC1 rank 1, 07 ns"))
        self.assertEqual(inner.clock_ids, {one.pk})
        listed = PlanText.list_rows([gm, source.port, inner, "text"])
        self.assertEqual(listed.short, "GM, BC1 up, BC1 rank 1, 07 ns, text")
        self.assertEqual(listed.clock_ids, {gm.pk, one.pk})
        self.assertEqual(PlanText.fill("%(rows)s.", rows=listed).clock_ids, {gm.pk, one.pk})
        self.assertEqual(PlanText.fill("%(word)s", word="x").clock_ids, frozenset())


class AnswerTest(FailureMixin, TestCase):
    """Answers of the analyses in plans that seldom occur."""

    def ask(self, failed: ClockNode) -> dict[str, dict[str, int | None]]:
        """Return the groups with the rank of each clock when a clock fails."""
        with time_limit():
            return self.ranks(answer_failure(failed, None))

    def test_two_clocks_that_fall_back_on_each_other(self) -> None:
        """A clock keeps the source it was supplied by while a clock below it is supplied through it.

        When the turn of the rank 3 source of X comes, its rank 1 source leads to Y, which follows X itself.
        """
        clocks = self.make_network(
            self.make_domain("E2E", "ieee1588-e2e"),
            {"G1": "prtc-a", "G2": "prtc-a"},
            {"F": {1: "G1"}, "Y": {1: "F", 2: "X"}, "X": {1: "Y", 2: "G1", 3: "G2"}},
        )
        self.assertEqual(
            self.ask(clocks["F"]),
            {"primary": {"G1": None, "G2": None}, "fallback": {"X": 2, "Y": 2}, "holdover": {}},
        )

    def test_moves_come_to_an_end(self) -> None:
        """The answer is found when clocks move to a better source, and when they stay on a fallback."""
        clocks = self.make_network(
            self.make_domain("E2E", "ieee1588-e2e"),
            {"GM": "prtc-a"},
            {"F": {1: "GM"}, "A": {1: "F", 2: "B", 3: "GM"}, "B": {1: "F", 2: "C", 4: "A"}, "C": {1: "F", 5: "GM"}},
        )
        self.assertEqual(
            self.ask(clocks["F"]), {"primary": {"GM": None}, "fallback": {"A": 2, "B": 2, "C": 5}, "holdover": {}}
        )

    def test_clock_with_its_own_reference_and_sources(self) -> None:
        """A clock with a reference of its own follows no source, although it has some."""
        clocks = self.make_network(
            self.make_domain("E2E", "ieee1588-e2e"),
            {"GM": "prtc-a"},
            {"F": {1: "GM"}, "R": {1: "F", 2: "GM"}, "X": {1: "R"}},
        )
        self.change(clocks["R"], primary_reference="gnss")
        self.assertEqual(
            self.ask(clocks["F"]), {"primary": {"GM": None, "R": None, "X": 1}, "fallback": {}, "holdover": {}}
        )

    def test_hidden_row_without_a_warning(self) -> None:
        """The tree says that a row is hidden also when no warning is left out."""
        domain = self.make_domain("E2E", "ieee1588-e2e")
        clock = self.make_clock(domain, "GM", "grandmaster")
        tree = domain_tree(domain, self.make_viewer_without(clock))
        self.assertEqual((tree.warnings_hidden, tree.hidden_rows), (False, True))
        self.assertFalse(domain_tree(domain, None).hidden_rows)

    def test_numbers_keep_their_leading_zeros(self) -> None:
        """A warning writes the accuracy with two and the variance with four digits."""
        domain = self.make_domain("Metro")
        self.make_clock(domain, "GM", "t-gm", primary_reference="prtc-a")
        domain.clocks.update(clock_accuracy=1, offset_scaled_log_variance=16)
        self.assertEqual(
            [warning.message for warning in domain_warnings(domain, None).warnings],
            [
                "GM (Metro) does not have the values recommended for PRTC-A: clock accuracy 0x01 instead of 0x21, "
                "offset scaled log variance 0x0010 instead of 0x4E5D."
            ],
        )

    def test_device_with_an_empty_name(self) -> None:
        """An entry without a device name means no device, even when a device is stored with an empty name."""
        domain = self.make_domain()
        port = self.make_port(self.make_clock(domain, "BC", "t-bc"), "eth1")
        Device.objects.filter(pk=port.interface.device_id).update(name="")
        result = compare(domain, [{"device": "", "interface": "eth1", "domain_number": 24, "state": "master"}], None)
        self.assertEqual([entry.position for entry in result.unknown_entries], [1])

    def test_members_named_from_a_device_without_a_clock(self) -> None:
        """An interface name that several other members have is refused, also for a device that has no clock."""
        domain = self.make_domain()
        members = [self.make_device(name) for name in ("M1", "M2", "M3")]
        self.make_chassis("Stack", *members)
        for member in members[1:]:
            self.make_interface(member, "eth1")
        entry = {"device": "M1", "interface": "eth1", "domain_number": 24, "state": "master"}
        with self.assertRaises(ValidationError) as caught:
            compare(domain, [entry], None)
        self.assertEqual(
            caught.exception.messages,
            ["Entry 1: several members of the virtual chassis of M1 have an interface named eth1."],
        )

    def test_devices_that_no_entry_names(self) -> None:
        """Which devices and interfaces the user may view is read only for those the list names."""
        domain = self.make_domain()
        self.make_port(self.make_clock(domain, "BC", "t-bc"), "eth1")
        user = User.objects.create_user(username="admin", is_superuser=True)
        entry = {"device": "BC", "interface": "eth1", "domain_number": 24, "state": "master"}

        def rows_read() -> list[int]:
            """Return the number of rows each query of the comparison found."""
            return [rows for _sql, rows in queries(lambda: compare(domain, [entry], user))]

        before = rows_read()
        for number in range(3):
            self.make_interface(self.make_device(f"Other {number}"), "eth1")
        self.assertEqual(rows_read(), before)


class WarningDetailTest(WarningsMixin, TestCase):
    """Warnings in cases that seldom occur."""

    def test_missing_links_of_a_clock_over_its_budget(self) -> None:
        """The warning says how many links are missing from a sum that is too large already."""
        domain = self.make_domain("Metro", network_limit_ns=1100, dynamic_allowance_ns=200)
        plan = self.make_chain(domain, names=("GM", "BC1", "BC2"), roles=("t-gm", "t-bc", "t-bc"))
        self.change(plan.sources[2, 1], link_time_error_ns=None)
        self.change(plan.sources[3, 1], link_time_error_ns=5000)
        messages = [warning.message for warning in self.found(domain, "budget-exceeded")]
        self.assertEqual(len(messages), 1)
        self.assertTrue(messages[0].startswith("BC2 (Metro) is over its budget: the sum is "))
        self.assertTrue(
            messages[0].endswith(" ns too much; the time error of 1 link is not known and missing from the sum.")
        )

    def test_virtual_interface_without_a_circuit(self) -> None:
        """A virtual interface that ends no circuit has no connected endpoint, so the hop is not judged."""
        self.make_quiet_plan()
        Cable.objects.all().delete()
        Interface.objects.filter(pk=self.up.interface_id).update(type="virtual")
        self.assertEqual([warning.neutral for warning in self.found(self.domain, "hop-without-ptp")], [True])

    def test_endpoint_of_another_kind(self) -> None:
        """An endpoint that is no interface is not the upstream interface, even when both have the same ID."""
        self.make_quiet_plan()
        self.assertEqual(self.found(self.domain, "hop-without-ptp"), [])
        path = CablePath.objects.get(interface=self.up.interface_id)
        kind = ContentType.objects.get_for_model(Device).pk
        steps = [*path.path[:-1], [f"{kind}:{self.down.interface_id}"]]
        CablePath.objects.filter(pk=path.pk).update(path=steps)
        self.assertEqual([warning.neutral for warning in self.found(self.domain, "hop-without-ptp")], [False])


class ReadingTest(AnalysisMixin, TestCase):
    """Rows that are read table by table and put in order afterwards."""

    def test_orders(self) -> None:
        """Rows are ordered by domain, device, interface in natural order, and rank, whatever order they come in."""
        second, first = self.make_domain("Second"), self.make_domain("First")
        clocks = [self.make_clock(second, name, "t-bc") for name in ("B", "A")]
        clocks.append(self.make_clock(first, "C", "t-bc"))
        b, a, c = clocks
        self.assertEqual(sorted_clocks([b, a, c]), [c, a, b])
        ports = {(clock.pk, name): self.make_port(clock, name) for clock in clocks for name in ("eth10", "eth2")}
        expected = [ports[clock.pk, name] for clock in (c, a, b) for name in ("eth2", "eth10")]
        self.assertEqual(sorted_ports(list(ports.values())), expected)
        self.assertEqual(sorted_ports(expected[::-1]), expected)
        upstream = ports[c.pk, "eth2"]
        sources = [
            TimingSource(pk=pk, clock=clock, port=ports[clock.pk, "eth2"], upstream=upstream, rank=rank)
            for pk, clock, rank in ((1, b, 1), (2, a, 3), (3, a, 1), (4, c, 2))
        ]
        self.assertEqual([source.pk for source in sorted_sources(sources)], [4, 3, 2, 1])

    def test_members_of_a_chassis(self) -> None:
        """Ports of one clock are ordered by the device of the interface before its name."""
        members = [self.make_device(name) for name in ("M1", "M2")]
        self.make_chassis("Stack", *members)
        clock = self.make_clock(self.make_domain(), members[0], "t-bc")
        far = self.make_port(clock, self.make_interface(members[1], "eth1"))
        near = self.make_port(clock, "eth2")
        self.assertEqual(sorted_ports([far, near]), [near, far])

    def test_row_that_lost_a_related_row(self) -> None:
        """A row whose related row is gone is left out; an empty relation leaves nothing out."""
        port = self.make_port(self.make_clock(self.make_domain(), "BC", "t-bc"))
        orphan = TimingPort(pk=port.pk + 1, clock_id=0, interface=port.interface)
        self.assertEqual(with_related([port, orphan], "interface__device", "clock__domain"), [port])
        self.assertEqual(with_related([port], "ip_address__vrf", "clock"), [port])
        nowhere = TimingPort(pk=port.pk + 2, clock=ClockNode(pk=0, domain_id=0), interface=port.interface)
        self.assertEqual(with_related([port, nowhere], "clock__domain"), [port])

    def test_rows_in_the_same_place(self) -> None:
        """Rows that nothing else tells apart are ordered by their IDs."""
        clocks = [ClockNode(pk=pk, domain_id=0, device_id=0) for pk in (3, 1, 2)]
        self.assertEqual([clock.pk for clock in sorted_clocks(clocks)], [1, 2, 3])
        clock = self.make_clock(self.make_domain(), "BC", "t-bc")
        # The natural order takes both names for the same number.
        ports = [self.make_port(clock, name) for name in ("eth1", "eth01")]
        self.assertEqual(sorted_ports(ports), ports)
        self.assertEqual(sorted_ports(ports[::-1]), ports)
        sources = [TimingSource(pk=pk, clock=clock, port=ports[0], upstream=ports[1], rank=1) for pk in (3, 1, 2)]
        self.assertEqual([source.pk for source in sorted_sources(sources)], [1, 2, 3])

    def test_upstream_port_deleted_meanwhile(self) -> None:
        """A source whose upstream port is gone when the ports are read gives no link."""
        plan = self.make_chain(self.make_domain())
        gm, one, two, last = (clock.pk for clock in plan.clocks)
        self.assertCountEqual(clock_links([one, two, last]), [(one, gm), (two, one), (last, two)])
        with patch("netbox_timing.reading.clocks_of_ports", return_value={plan.sources[3, 1].upstream_id: one}):
            self.assertEqual(clock_links([one, two, last]), [(two, one)])
