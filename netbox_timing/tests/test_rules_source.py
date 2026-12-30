"""Rules 9 to 11: the ports of a source, no loop at rank 1, and what cannot change while a source exists."""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import QuerySet
from django.test import TestCase, TransactionTestCase
from utilities.exceptions import AbortRequest

from netbox_timing.locking import lock_plans_of
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.rules.source import check_loop
from netbox_timing.tests.base import TimingObjectsMixin
from netbox_timing.tests.connections import OtherConnection, TwoConnectionsMixin

LOOP = "This source would close a loop: the rank 1 sources of the upstream clock lead back to the clock itself."


class SourceObjectsMixin(TimingObjectsMixin):
    """Class methods for clocks whose ports are named after the clock at the other end."""

    @classmethod
    def port_to(cls, clock: ClockNode, other: ClockNode, **fields: object) -> TimingPort:
        """Return the port of a clock that leads to another clock, creating it when it is missing."""
        name = f"to {other.device.name}"
        port = TimingPort.objects.filter(clock=clock, interface__name=name).first()
        return port or cls.make_port(clock, name, **fields)

    @classmethod
    def new_source(cls, clock: ClockNode, upstream: ClockNode, rank: int = 1) -> TimingSource:
        """Return a source of a clock from an upstream clock that is not stored yet."""
        return TimingSource(
            clock=clock, port=cls.port_to(clock, upstream), upstream=cls.port_to(upstream, clock), rank=rank
        )


class PortTest(SourceObjectsMixin, TestCase):
    """The receiving port belongs to the clock and can receive."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a grandmaster and two boundary clocks."""
        cls.domain = cls.make_domain()
        cls.gm = cls.make_clock(cls.domain, "GM", "t-gm")
        cls.one, cls.two = (cls.make_clock(cls.domain, name, "t-bc") for name in ("One", "Two"))

    def test_port_of_clock(self) -> None:
        """A port of another clock is refused, the clock's own port accepted."""
        source = self.new_source(self.one, self.gm)
        own, source.port = source.port, self.port_to(self.two, self.gm)
        self.assert_refused(source, "The receiving port has to belong to the clock of the source.", "port")
        source.port = own
        self.store(source)
        self.assertEqual(TimingSource.objects.get().port, own)

    def test_not_master_only(self) -> None:
        """A port that is master only is refused, and accepted once it is not."""
        port = self.port_to(self.one, self.gm, master_only=True)
        source = self.new_source(self.one, self.gm)
        self.assert_refused(source, "A port that is master only cannot receive time.", "port")
        port.master_only = False
        self.store(port)
        source.port = port
        self.store(source)
        self.assertEqual(TimingSource.objects.get().port, port)


class UpstreamTest(SourceObjectsMixin, TestCase):
    """The upstream port belongs to another clock of the same domain."""

    def test_other_clock_same_domain(self) -> None:
        """Another clock of the domain is accepted; the clock itself and a clock of another domain are refused."""
        domain = self.make_domain()
        clock = self.make_clock(domain, "Clock", "t-bc")
        source = self.new_source(clock, self.make_clock(domain, "GM", "t-gm"))
        right = source.upstream
        source.upstream = self.make_port(clock, "eth9")
        self.assert_refused(source, "The upstream port has to belong to another clock.", "upstream")
        outside = self.make_clock(self.make_domain("Elsewhere"), "Outside", "t-gm")
        source.upstream = self.make_port(outside, "eth1")
        self.assert_refused(source, "The upstream port has to belong to a clock of the same domain.", "upstream")
        source.upstream = right
        self.store(source)
        self.assertEqual(TimingSource.objects.get().upstream, right)


class RoleTest(SourceObjectsMixin, TestCase):
    """Some roles have no sources, and some are never an upstream."""

    def test_no_sources_for_masters(self) -> None:
        """A T-GM, a packet master and a grandmaster have no source; the other roles can have one."""
        cases = {
            "g8275-1": ("t-bc", {"t-gm": "T-GM"}, ("t-bc", "t-tsc", "t-tc")),
            "g8275-2": ("t-bc-p", {"t-gm": "T-GM"}, ("t-bc-p", "t-bc-a", "t-tsc-p", "t-tsc-a")),
            "g8265-1": ("packet-master", {"packet-master": "Packet master"}, ("packet-slave",)),
            "ieee1588-e2e": (
                "boundary",
                {"grandmaster": "Grandmaster"},
                ("ordinary", "boundary", "transparent"),
            ),
        }
        for profile, (upstream_role, refused, accepted) in cases.items():
            domain = self.make_domain(profile, profile)
            upstream = self.make_clock(domain, f"{profile} upstream", upstream_role)
            for role, shown in refused.items():
                with self.subTest(profile=profile, role=role):
                    clock = self.make_clock(domain, f"{profile} {role}", role)
                    message = f"A clock with the role {shown} has no sources."
                    self.assert_refused(self.new_source(clock, upstream), message, "clock")
            for role in accepted:
                with self.subTest(profile=profile, role=role):
                    clock = self.make_clock(domain, f"{profile} {role}", role)
                    self.store(self.new_source(clock, upstream))
                    self.assertEqual(clock.sources.count(), 1)

    def test_never_upstream(self) -> None:
        """The telecom slave roles and a slave-only clock are no upstream; an ordinary clock can be one."""
        role_text = "A clock with the role {} cannot be an upstream."
        cases = (
            ("g8275-1", "t-bc", "t-tsc", False, role_text.format("T-TSC")),
            ("g8275-2", "t-bc-p", "t-tsc-p", False, role_text.format("T-TSC-P")),
            ("g8275-2", "t-bc-p", "t-tsc-a", False, role_text.format("T-TSC-A")),
            ("g8265-1", "packet-slave", "packet-slave", False, role_text.format("Packet slave")),
            ("ieee1588-e2e", "boundary", "ordinary", True, "A slave-only clock cannot be an upstream."),
            ("ieee1588-e2e", "boundary", "ordinary", False, None),
        )
        for number, (profile, role, upstream_role, slave_only, message) in enumerate(cases):
            with self.subTest(profile=profile, upstream=upstream_role, slave_only=slave_only):
                domain = self.make_domain(f"Domain {number}", profile)
                clock = self.make_clock(domain, f"Clock {number}", role)
                upstream = self.make_clock(domain, f"Upstream {number}", upstream_role, slave_only=slave_only)
                source = self.new_source(clock, upstream)
                if message:
                    self.assert_refused(source, message, "upstream")
                else:
                    self.store(source)
                    self.assertEqual(clock.sources.get().upstream.clock, upstream)


class LoopTest(SourceObjectsMixin, TestCase):
    """Rank 1 sources never lead back to the start."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a grandmaster and four boundary clocks, of which each of the first three follows the next."""
        cls.domain = cls.make_domain()
        cls.gm = cls.make_clock(cls.domain, "GM", "t-gm")
        cls.a, cls.b, cls.c, cls.d = (cls.make_clock(cls.domain, name, "t-bc") for name in "ABCD")
        for clock, upstream in ((cls.a, cls.b), (cls.b, cls.c), (cls.c, cls.d)):
            cls.store(cls.new_source(clock, upstream))

    def assert_loop(self, source: TimingSource) -> None:
        """Assert that validation and save both refuse the source and leave the stored sources alone."""
        before = list(TimingSource.objects.values())
        self.assert_refused(source, LOOP, "upstream")
        with self.assertRaises(AbortRequest) as caught:
            source.save()
        self.assertEqual(caught.exception.message, LOOP)
        self.assertEqual(list(TimingSource.objects.values()), before)

    def test_two_clock_loop(self) -> None:
        """Two clocks cannot follow each other at rank 1."""
        self.assert_loop(self.new_source(self.d, self.c))

    def test_four_clock_loop(self) -> None:
        """The last of four clocks cannot follow the first, but it can follow the grandmaster."""
        self.assert_loop(self.new_source(self.d, self.a))
        self.store(self.new_source(self.d, self.gm))
        self.assertEqual(self.d.sources.get().upstream.clock, self.gm)

    def test_changed_upstream_refused(self) -> None:
        """A stored rank 1 source cannot be turned to an upstream that closes a loop."""
        source = self.store(self.new_source(self.d, self.gm))
        source.port, source.upstream = self.port_to(self.d, self.a), self.port_to(self.a, self.d)
        self.assert_loop(source)

    def test_referenced_clock_counts(self) -> None:
        """A clock with a reference of its own does not interrupt a loop."""
        self.b.primary_reference = "prtc-a"
        self.store(self.b)
        self.assert_loop(self.new_source(self.d, self.a))
        self.d.primary_reference = "prtc-a"
        self.store(self.d)
        self.assert_loop(self.new_source(self.d, self.a))

    def test_backup_rank_accepted(self) -> None:
        """A fallback can lead back to its clock."""
        self.store(self.new_source(self.d, self.gm))
        self.store(self.new_source(self.d, self.a, rank=2))
        self.assertEqual(self.d.sources.get(rank=2).upstream.clock, self.a)

    def test_promote_refused(self) -> None:
        """A fallback that leads back to its clock cannot get rank 1."""
        source = self.store(self.new_source(self.d, self.a, rank=2))
        source.rank = 1
        self.assert_loop(source)

    def test_reference_with_backup_only(self) -> None:
        """A clock with a reference can have a source at rank 2 and none at rank 1."""
        self.d.primary_reference = "prtc-a"
        self.store(self.d)
        self.store(self.new_source(self.d, self.a, rank=2))
        self.assertEqual(list(self.d.sources.values_list("rank", flat=True)), [2])

    def test_queries_do_not_grow_with_the_chain(self) -> None:
        """The chain is followed in one query, however many clocks it has."""
        short, closing = self.new_source(self.d, self.gm), self.new_source(self.d, self.a)
        with self.assertNumQueries(1):
            check_loop(short)
        with self.assertNumQueries(1), self.assertRaises(ValidationError):
            check_loop(closing)


class RankTest(SourceObjectsMixin, TestCase):
    """A rank is used once per clock."""

    def test_used_rank(self) -> None:
        """A rank of the same clock is refused with its number, one of another clock is free."""
        chain = self.make_chain(self.make_domain())
        first = chain.sources[2, 1]
        source = TimingSource(clock=first.clock, port=first.port, upstream=first.upstream, rank=1)
        self.assert_refused(source, "Another source of the clock already has rank 1.", "rank")
        first.full_clean()
        source.rank = 2
        self.store(source)
        self.assertEqual(list(first.clock.sources.values_list("rank", flat=True)), [1, 2])


class FrozenTest(SourceObjectsMixin, TestCase):
    """The clock of a source, and the clock and interface of a used port, cannot change."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a chain, and a second clock on the devices of its first two clocks."""
        cls.chain = cls.make_chain(cls.make_domain())
        cls.source = cls.chain.sources[2, 1]
        elsewhere = cls.make_domain("Elsewhere")
        cls.other_clocks = {
            clock.pk: cls.make_clock(elsewhere, clock.device, clock.role) for clock in cls.chain.clocks[:2]
        }

    def test_source_clock(self) -> None:
        """A source cannot move to another clock, not even together with its port; other fields can change."""
        other = self.chain.clocks[2]
        source = TimingSource.objects.get(pk=self.source.pk)
        source.clock, source.rank, source.port = other, 2, self.make_port(other, "eth9")
        self.assert_refused(source, "The clock of a source cannot change.", "clock")
        source.refresh_from_db()
        self.assertEqual(source.clock, self.chain.clocks[1])
        source.port, source.link_time_error_ns = self.make_port(source.clock, "eth9"), 77
        self.store(source)
        self.assertEqual(TimingSource.objects.get(pk=source.pk).link_time_error_ns, 77)

    def assert_frozen(self, port: TimingPort) -> None:
        """Assert that the clock and the interface of a port are refused to change, and other fields are not."""
        clock, interface = port.clock, port.interface
        port.clock = self.other_clocks[clock.pk]
        self.assert_refused(port, "The clock cannot change while a source uses the port.", "clock")
        port.clock, port.interface = clock, self.make_interface(clock.device, "eth9")
        self.assert_refused(port, "The interface cannot change while a source uses the port.", "interface")
        port.interface, port.delay_asymmetry_ns = interface, 5
        self.store(port)
        port.refresh_from_db()
        self.assertEqual((port.clock, port.interface, port.delay_asymmetry_ns), (clock, interface, 5))

    def test_port_used_as_receiving(self) -> None:
        """The receiving port of a source keeps its clock and interface."""
        self.assert_frozen(TimingPort.objects.get(pk=self.source.port_id))

    def test_port_used_as_upstream(self) -> None:
        """The upstream port of a source keeps its clock and interface."""
        self.assert_frozen(TimingPort.objects.get(pk=self.source.upstream_id))

    def test_unused_port(self) -> None:
        """A port that no source uses can change both."""
        clock = self.chain.clocks[1]
        port = self.make_port(clock, "eth5")
        port.interface = self.make_interface(clock.device, "eth9")
        self.store(port)
        port.clock = self.other_clocks[clock.pk]
        self.store(port)
        port.refresh_from_db()
        self.assertEqual((port.clock, port.interface.name), (self.other_clocks[clock.pk], "eth9"))


class LoopConcurrencyTest(TwoConnectionsMixin, SourceObjectsMixin, TransactionTestCase):
    """Saves on two database connections cannot store a loop, or a source between unfit ports, together."""

    def setUp(self) -> None:
        """Create two clocks, and the two sources that would form a loop, both valid while neither is stored."""
        domain = self.make_domain()
        one, two = (self.make_clock(domain, name, "t-bc") for name in ("One", "Two"))
        self.halves = [self.new_source(one, two), self.new_source(two, one)]
        for source in self.halves:
            source.full_clean()

    def test_two_connections_cannot_store_a_loop(self) -> None:
        """The second save waits for the first, sees its source and is refused, whichever half is first."""
        for first, second in (self.halves, self.halves[::-1]):
            with self.subTest(first=str(first)):
                self.assert_aborted(self.run_behind(first.save, second.save), LOOP)
                self.assertEqual(list(TimingSource.objects.all()), [first])
                first.delete()

    def test_two_saves_started_together(self) -> None:
        """Without any order between them, exactly one of the two saves succeeds."""
        self.assert_one_aborted(self.run_together(*(source.save for source in self.halves)), LOOP)
        self.assertEqual(TimingSource.objects.count(), 1)

    def test_rows_that_refer_to_the_domain_are_not_held_up(self) -> None:
        """The lock of a save leaves alone who only inserts a row that names the domain."""
        domain = TimingDomain.objects.get()
        clock = ClockNode(domain=domain, device=self.make_device("Three"), role="t-bc")
        with transaction.atomic():
            self.halves[0].save()
            other = OtherConnection(lambda: ClockNode.objects.bulk_create([clock]))
            self.assertFalse(other.is_held_up())
        self.assertIsNone(other.outcome())
        self.assertEqual(domain.clocks.count(), 3)

    def test_receiving_port_becomes_master_only(self) -> None:
        """A port that becomes master only and a source that receives on it cannot both be stored."""
        source = self.halves[0]
        port = TimingPort.objects.get(pk=source.port_id)
        port.master_only = True
        port.full_clean()
        self.assert_aborted(self.run_behind(port.save, source.save), "A port that is master only cannot receive time.")
        self.assertFalse(TimingSource.objects.exists())
        port.master_only = False
        self.store(port)
        port.master_only = True
        port.full_clean()
        message = "The port cannot be master only while it is the receiving port of a source."
        self.assert_aborted(self.run_behind(source.save, port.save), message)
        self.assertIs(TimingPort.objects.get(pk=port.pk).master_only, False)

    def test_port_moves_to_another_clock(self) -> None:
        """A port that leaves its clock, even for another domain, and a source that uses it cannot both be stored."""
        source = self.halves[0]
        elsewhere = self.make_clock(self.make_domain("Elsewhere"), source.clock.device, "t-bc")
        port = TimingPort.objects.get(pk=source.port_id)
        home, port.clock = port.clock, elsewhere
        port.full_clean()
        message = "The receiving port has to belong to the clock of the source."
        self.assert_aborted(self.run_behind(port.save, source.save), message)
        port.clock = home
        self.store(port)
        port.clock = elsewhere
        port.full_clean()
        message = "The clock cannot change while a source uses the port."
        self.assert_aborted(self.run_behind(source.save, port.save), message)
        self.assertEqual(TimingPort.objects.get(pk=port.pk).clock, home)

    def test_changed_role_of_a_clock(self) -> None:
        """A source is judged by the roles its clocks have behind the lock."""
        source = self.halves[0]
        cases = (
            (source.upstream.clock_id, "t-tsc", "A clock with the role T-TSC cannot be an upstream."),
            (source.clock_id, "t-gm", "A clock with the role T-GM has no sources."),
        )
        for pk, role, message in cases:
            with self.subTest(role=role):
                rows = ClockNode.objects.filter(pk=pk)

                def change(rows: QuerySet = rows, role: str = role) -> None:
                    """Change the role as a writer that locks the domain first."""
                    lock_plans_of(rows)
                    rows.update(role=role)

                self.assert_aborted(self.run_behind(change, source.save), message)
                rows.update(role="t-bc")

    def test_deleted_port(self) -> None:
        """A source whose port is being deleted is refused with a message."""
        source = self.halves[0]
        port = TimingPort.objects.get(pk=source.port_id)
        message = "The clock or a port of the source no longer exists."
        self.assert_aborted(self.run_behind(port.delete, source.save), message)
        self.assertFalse(TimingSource.objects.exists())
