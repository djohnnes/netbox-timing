"""The failure question: which clock follows what when one clock fails."""

from collections.abc import Mapping
from typing import Any

from dcim.models import Site
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from netbox_timing.analysis.failure import FailureResult, answer_failure, find_failed_clock
from netbox_timing.models import ClockNode, TimingDomain, TimingSource
from netbox_timing.tests.analysis import VIEW_ALL, AnalysisMixin


class FailureMixin(AnalysisMixin):
    """A short notation for plans and answers."""

    @classmethod
    def make_network(
        cls, domain: TimingDomain, tops: Mapping[str, str | None], sources: Mapping[str, Mapping[int, str]]
    ) -> dict[str, ClockNode]:
        """Create active clocks of an IEEE 1588 domain, each with one port that sends and receives.

        Args:
            domain: the domain.
            tops: the grandmasters by name, with their references.
            sources: the boundary clocks by name; each has its upstream clocks by rank. A rank 1
                upstream stands before the clocks that use it.

        """
        clocks = {
            name: cls.make_clock(domain, name, "grandmaster", primary_reference=ref) for name, ref in tops.items()
        }
        clocks |= {name: cls.make_clock(domain, name, "boundary") for name in sources}
        ports = {name: cls.make_port(clock, "eth1") for name, clock in clocks.items()}
        for name, upstreams in sources.items():
            for rank, upstream in upstreams.items():
                cls.make_source(ports[name], ports[upstream], rank=rank)
        cls.activate(*clocks.values())
        return clocks

    @staticmethod
    def ranks(result: FailureResult) -> dict[str, dict[str, int | None]]:
        """Return the three groups with the rank of each clock by device name."""
        return {
            group: {entry.clock.device.name: entry.rank for entry in getattr(result, group)}
            for group in ("primary", "fallback", "holdover")
        }


class FailureTest(FailureMixin, TestCase):
    """The three steps of the answer and its input."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create an IEEE 1588 domain."""
        cls.domain = cls.make_domain("Lab", "ieee1588-e2e")

    def ask(self, failed: ClockNode) -> dict[str, dict[str, int | None]]:
        """Return the answer for a clock as groups of ranks."""
        return self.ranks(answer_failure(failed, None))

    def test_page_and_rest(self) -> None:
        """The page and the REST action give the three groups and refuse a wrong clock."""
        clocks = self.make_network(
            self.domain, {"GM1": "prtc-a", "GM2": None}, {"B1": {1: "GM1", 2: "GM2"}, "B2": {1: "GM1"}}
        )
        client = self.make_admin_client()
        page = reverse("plugins:netbox_timing:timingdomain_failure", args=[self.domain.pk])
        self.assertContains(client.get(page), f'<option value="{clocks["GM1"].pk}">GM1</option>', html=True)
        response = client.post(page, {"clock": clocks["GM1"].pk})
        for name in ("GM2", "B1", "B2"):
            self.assertContains(response, f'<a href="{clocks[name].get_absolute_url()}">{name}</a>')
        self.assertContains(client.post(page, {"clock": 0}), "This domain has no clock with the ID 0.")

        def row(name: str, **values: Any) -> dict[str, Any]:
            """Return how the REST action names a clock."""
            return {"id": clocks[name].pk, "display": str(clocks[name]), **values}

        action = f"/api/plugins/timing/domains/{self.domain.pk}/failure/"
        response = client.post(action, {"clock": clocks["GM1"].pk}, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "clock": row("GM1"),
                "primary": [row("GM2", free_running=True)],
                "fallback": [row("B1", free_running=True, rank=2)],
                "holdover": [row("B2", free_running=False)],
                "hidden_rows": False,
            },
        )
        for body in ({}, {"clock": 0}, {"clock": "x"}):
            with self.subTest(body=body):
                response = client.post(action, body, content_type="application/json")
                self.assertEqual(response.status_code, 400)
                self.assertEqual(set(response.json()), {"detail", "failures"})

    def test_bad_input(self) -> None:
        """Only the ID of an active clock of the domain is accepted, as a number or as text."""
        user = self.make_user("viewer", *VIEW_ALL)
        clocks = self.make_network(self.domain, {"GM": "prtc-a"}, {"B": {1: "GM"}})
        planned = self.make_clock(self.domain, "Planned", "boundary")
        leaving = self.make_clock(self.domain, "Leaving", "boundary", status="decommissioning")
        elsewhere = self.make_network(self.make_domain("Other", "ieee1588-e2e"), {"X": "prtc-a"}, {})["X"]
        self.assertEqual(find_failed_clock(self.domain, user, clocks["B"].pk), clocks["B"])
        self.assertEqual(find_failed_clock(self.domain, user, str(clocks["B"].pk)), clocks["B"])
        no_id = "The clock has to be named by its ID, a whole number."
        no_ids: tuple[Any, ...] = ("abc", "1.0", "-1", "²", 1.0, True, [clocks["B"].pk], {}, "9" * 5000)
        cases: list[tuple[Any, str]] = [
            (None, "Name the clock that fails."),
            ("", "Name the clock that fails."),
            *[(value, no_id) for value in no_ids],
            (0, "This domain has no clock with the ID 0."),
            (10**30, f"This domain has no clock with the ID {10**30}."),
            (elsewhere.pk, f"This domain has no clock with the ID {elsewhere.pk}."),
            (planned.pk, "Planned (Lab) is not active."),
            (leaving.pk, "Leaving (Lab) is not active."),
        ]
        for value, message in cases:
            with self.subTest(value=str(value)[:40]), self.assertRaises(ValidationError) as caught:
                find_failed_clock(self.domain, user, value)
            self.assertEqual(caught.exception.messages, [message])

    def test_failed_clock_excluded(self) -> None:
        """The failed clock is in no group and supplies no clock, although it has a reference and sources."""
        clocks = self.make_network(
            self.domain,
            {"GM": "prtc-a"},
            {"F": {1: "GM"}, "B": {1: "F"}, "C": {1: "GM", 2: "F"}, "D": {1: "B", 2: "F"}},
        )
        clocks["F"].primary_reference = "prtc-b"
        self.store(clocks["F"])
        self.assertEqual(
            self.ask(clocks["F"]),
            {"primary": {"GM": None, "C": 1}, "fallback": {}, "holdover": {"B": None, "D": None}},
        )

    def test_step1(self) -> None:
        """Clocks with a reference and grandmasters are supplied without a source."""
        clocks = self.make_network(
            self.domain, {"GM1": "prtc-a", "GM2": None, "GM3": "gnss"}, {"R": {1: "GM1"}, "B": {1: "R"}}
        )
        clocks["R"].primary_reference = "prtc-b"
        self.store(clocks["R"])
        result = answer_failure(clocks["GM1"], None)
        self.assertEqual(
            self.ranks(result),
            {"primary": {"GM2": None, "GM3": None, "R": None, "B": 1}, "fallback": {}, "holdover": {}},
        )
        self.assertIsNone(next(entry for entry in result.primary if entry.clock == clocks["R"]).source)

    def test_only_active_clocks_take_part(self) -> None:
        """A planned clock supplies nothing and is not listed."""
        clocks = self.make_network(self.domain, {"GM": "prtc-a"}, {"B": {1: "GM"}})
        planned = self.make_clock(self.domain, "Planned", "grandmaster", primary_reference="prtc-a")
        self.make_source(clocks["B"].ports.get(), self.make_port(planned, "eth1"), rank=2)
        self.assertEqual(self.ask(clocks["GM"]), {"primary": {}, "fallback": {}, "holdover": {"B": None}})

    def test_step2_rank1_first(self) -> None:
        """Rank 1 spreads through two clocks before any fallback is used.

        X could take its rank 3 at once, but W is supplied first, at rank 2 from V, and X follows W.
        """
        clocks = self.make_network(
            self.domain,
            {"GM": "prtc-a"},
            {
                "F": {1: "GM"},
                "U": {1: "GM"},
                "V": {1: "U"},
                "X": {1: "F", 2: "W", 3: "GM"},
                "W": {1: "X", 2: "V"},
            },
        )
        self.assertEqual(
            self.ask(clocks["F"]),
            {"primary": {"GM": None, "U": 1, "V": 1}, "fallback": {"X": 2, "W": 2}, "holdover": {}},
        )

    def test_step2_lowest_rank_wave(self) -> None:
        """Only the clocks with the lowest usable rank are supplied before rank 1 is tried again."""
        clocks = self.make_network(
            self.domain,
            {"GM": "prtc-a"},
            {"F": {1: "GM"}, "X": {1: "F", 2: "W", 3: "GM"}, "W": {1: "X", 2: "GM"}, "Z": {1: "W", 4: "GM"}},
        )
        self.assertEqual(
            self.ask(clocks["F"]),
            {"primary": {"GM": None, "Z": 1}, "fallback": {"X": 2, "W": 2}, "holdover": {}},
        )

    def test_step3_order_and_moves(self) -> None:
        """The clocks move one at a time, by device text and then by clock ID, and each move counts at once."""
        for number, (first, second) in enumerate((("X", "Y"), ("Y", "X"), ("X10", "X2"), ("X2", "X10"))):
            with self.subTest(created_first=first, created_second=second):
                domain = self.make_domain(f"Pair {number}", "ieee1588-e2e")
                site = Site.objects.create(name=f"Site P{number}", slug=f"site-p{number}")
                clocks = {
                    "GM": self.make_clock(domain, f"GM {number}", "grandmaster", primary_reference="prtc-a"),
                    "F": self.make_clock(domain, f"F {number}", "boundary"),
                }
                for name in (first, second):
                    clocks[name] = self.make_clock(domain, self.make_device(name, site=site), "boundary")
                self.join_pair(clocks, first, second)
                ranks = self.ask(clocks["F"])
                winner, loser = sorted((first, second))
                self.assertEqual(ranks["fallback"], {winner: 2, loser: 3})

    def join_pair(self, clocks: dict[str, ClockNode], one: str, other: str) -> None:
        """Give two clocks the sources F, each other and GM, and make all four clocks active."""
        ports = {name: self.make_port(clock, "eth1") for name, clock in clocks.items()}
        self.make_source(ports["F"], ports["GM"])
        for name, partner in ((one, other), (other, one)):
            for rank, upstream in enumerate(("F", partner, "GM"), start=1):
                self.make_source(ports[name], ports[upstream], rank=rank)
        self.activate(*clocks.values())

    def test_step3_same_device_text(self) -> None:
        """Of two devices with the same name, the clock with the lower ID moves first."""
        sites = [Site.objects.create(name=f"Site {letter}", slug=f"site-{letter}") for letter in "zy"]
        clocks = {
            "GM": self.make_clock(self.domain, "GM", "grandmaster", primary_reference="prtc-a"),
            "F": self.make_clock(self.domain, "F", "boundary"),
        }
        devices = [self.make_device("Twin", site=site) for site in sites]
        # The device with the higher ID gets the clock with the lower ID.
        clocks["one"] = self.make_clock(self.domain, devices[1], "boundary")
        clocks["other"] = self.make_clock(self.domain, devices[0], "boundary")
        self.join_pair(clocks, "one", "other")
        result = answer_failure(clocks["F"], None)
        self.assertEqual(
            {entry.clock.pk: entry.rank for entry in result.fallback}, {clocks["one"].pk: 2, clocks["other"].pk: 3}
        )

    def test_step3_passes_repeat(self) -> None:
        """A can follow B only after B, which comes later, has left A; that takes a second pass."""
        clocks = self.make_network(
            self.domain,
            {"GM": "prtc-a"},
            {"F": {1: "GM"}, "A": {1: "F", 2: "B", 3: "GM"}, "B": {1: "F", 2: "C", 4: "A"}, "C": {1: "F", 5: "GM"}},
        )
        self.assertEqual(self.ask(clocks["F"])["fallback"], {"A": 2, "B": 2, "C": 5})

    def test_ring(self) -> None:
        """In a ring the clocks behind the failed one turn round, and no loop appears."""
        ring = self.make_ring(self.make_domain("Ring"), active=True)
        _gm, a, b, c = ring.clocks
        result = answer_failure(a, None)
        self.assertEqual(self.ranks(result), {"primary": {"GM": None}, "fallback": {"B": 2, "C": 2}, "holdover": {}})
        followed = {entry.clock: entry.source.upstream.clock for entry in result.fallback if entry.source}
        self.assertEqual(followed, {b: c, c: ring.gm})

    def test_three_groups(self) -> None:
        """Each clock is in one group: on rank 1, on a fallback with its rank, or in holdover."""
        clocks = self.make_network(
            self.domain,
            {"GM1": "prtc-a", "GM2": "prtc-b"},
            {"K": {1: "GM2"}, "L": {1: "GM1", 3: "K"}, "M": {1: "L"}, "N": {1: "GM1"}, "O": {1: "N"}},
        )
        result = answer_failure(clocks["GM1"], None)
        self.assertEqual(result.clock, clocks["GM1"])
        self.assertFalse(result.hidden_rows)
        self.assertEqual(
            self.ranks(result),
            {"primary": {"GM2": None, "K": 1, "M": 1}, "fallback": {"L": 3}, "holdover": {"N": None, "O": None}},
        )

    def test_free_running(self) -> None:
        """A grandmaster without a reference and all clocks it supplies are marked, no others."""
        clocks = self.make_network(
            self.domain,
            {"GM1": "prtc-a", "GM2": None, "GM3": "gnss"},
            {"B": {1: "GM1", 2: "GM2"}, "C": {1: "B"}, "D": {1: "GM3"}, "E": {1: "GM1"}},
        )
        result = answer_failure(clocks["GM1"], None)
        entries = (*result.primary, *result.fallback, *result.holdover)
        self.assertEqual(
            {entry.clock.device.name: entry.free_running for entry in entries},
            {"GM2": True, "GM3": False, "B": True, "C": True, "D": False, "E": False},
        )

    def test_no_bmca_no_write(self) -> None:
        """Priorities and quality values do not change the answer, and the question only reads."""
        clocks = self.make_network(
            self.domain, {"GM1": "prtc-a", "GM2": "prtc-a", "GM3": "prtc-a"}, {"B": {1: "GM1", 2: "GM2", 3: "GM3"}}
        )
        before = self.ask(clocks["GM1"])
        self.assertEqual(before["fallback"], {"B": 2})
        for name, priority in (("GM2", 255), ("GM3", 1)):
            for field in ("priority1", "priority2", "clock_class", "clock_accuracy", "offset_scaled_log_variance"):
                setattr(clocks[name], field, priority)
            self.store(clocks[name])
        with CaptureQueriesContext(
            connection,
        ) as queries:
            self.assertEqual(self.ask(clocks["GM1"]), before)
        self.assertEqual(len(queries), 15)
        self.assertTrue(all(query["sql"].startswith("SELECT") for query in queries))


class FailureHiddenRowsTest(FailureMixin, TestCase):
    """The answer rests on all rows and names only those the user may view."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a plan in which D follows the clock H, which will be hidden."""
        cls.domain = cls.make_domain("Lab", "ieee1588-e2e")
        cls.clocks = cls.make_network(
            cls.domain, {"GM1": "prtc-a", "GM2": "prtc-a"}, {"H": {1: "GM2"}, "D": {1: "GM1", 2: "H"}}
        )
        cls.user = cls.make_viewer_without(cls.clocks["H"])

    def test_hidden_clock_supplies_but_is_not_listed(self) -> None:
        """D moves to rank 2 through the hidden clock; the entry says that only the rank may be shown."""
        result = answer_failure(self.clocks["GM1"], self.user)
        self.assertEqual(self.ranks(result), {"primary": {"GM2": None}, "fallback": {"D": 2}, "holdover": {}})
        self.assertTrue(result.hidden_rows)
        self.assertTrue(result.fallback[0].source_hidden)
        self.assertFalse(result.primary[0].source_hidden)

    def test_all_visible(self) -> None:
        """A user who may view everything gets no mark."""
        result = answer_failure(self.clocks["GM1"], self.make_user("all", *VIEW_ALL))
        self.assertFalse(result.hidden_rows)
        self.assertFalse(result.fallback[0].source_hidden)
        self.assertEqual([entry.clock for entry in result.primary], [self.clocks["GM2"], self.clocks["H"]])

    def test_hidden_input_is_refused_like_an_unknown_one(self) -> None:
        """The message for a hidden clock is the one for an ID that does not exist."""
        for pk in (self.clocks["H"].pk, 0):
            with self.assertRaises(ValidationError) as caught:
                find_failed_clock(self.domain, self.user, pk)
            self.assertEqual(caught.exception.messages, [f"This domain has no clock with the ID {pk}."])

    def test_hidden_source_and_port(self) -> None:
        """A hidden source or port is marked as well."""
        source = TimingSource.objects.get(clock=self.clocks["D"], rank=2)
        for row in (source, source.port, source.upstream):
            with self.subTest(row=row):
                result = answer_failure(self.clocks["GM1"], self.make_viewer_without(row))
                self.assertTrue(result.hidden_rows)
                self.assertTrue(result.fallback[0].source_hidden)
