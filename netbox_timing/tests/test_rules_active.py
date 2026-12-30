"""Rules 12 and 13: what an active clock needs, and what active clocks keep others from changing."""

import random
from collections import Counter
from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import ProtectedError
from django.test import TestCase, TransactionTestCase
from utilities.exceptions import AbortRequest

from netbox_timing.choices import ClockStatusChoices, PrimaryReferenceChoices, ProfileChoices, RoleChoices
from netbox_timing.locking import lock_plan
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.rules.active import active_problems, rank1_source, refuse_source_deletion
from netbox_timing.tests.base import TimingObjectsMixin
from netbox_timing.tests.connections import TwoConnectionsMixin
from netbox_timing.tests.test_deletion import DeletionCase

PLANNED = ClockStatusChoices.PLANNED
ACTIVE = ClockStatusChoices.ACTIVE
DECOMMISSIONING = ClockStatusChoices.DECOMMISSIONING
PRTC_A = PrimaryReferenceChoices.PRTC_A
GNSS = PrimaryReferenceChoices.GNSS

NO_SOURCE = "An active clock needs a primary reference or a rank 1 source."
NO_ACTIVE_UPSTREAM = "The upstream clock of the rank 1 source is not active."
SOURCE_OF_ACTIVE = "The clock of this source is active and has to stay supplied."
PROTECTED_SOURCE = "The rank 1 source of an active clock without a primary reference cannot be deleted"


class ActiveCase(TimingObjectsMixin, TestCase):
    """What the tests of the two rules share."""

    # The attributes a T-GM needs; nothing is filled in for one with a GNSS reference.
    T_GM_VALUES = {"clock_class": 6, "clock_accuracy": 0x21, "offset_scaled_log_variance": 0x4E5D}

    def assert_status(self, clock: ClockNode, status: str) -> None:
        """Assert the stored status of a clock."""
        self.assertEqual(ClockNode.objects.get(pk=clock.pk).status, status)

    def assert_change_refused(self, row: Any, messages: list[str], **values: Any) -> None:
        """Assert that a change of a stored row is refused with exactly these messages."""
        row = type(row).objects.get(pk=row.pk)
        for name, value in values.items():
            setattr(row, name, value)
        with self.assertRaises(ValidationError) as caught:
            row.full_clean()
        self.assertEqual(caught.exception.message_dict, {"__all__": messages})

    def change(self, row: Any, **values: Any) -> None:
        """Change a stored row, which has to be accepted."""
        row = type(row).objects.get(pk=row.pk)
        for name, value in values.items():
            setattr(row, name, value)
        self.store(row)
        stored = type(row).objects.get(pk=row.pk)
        self.assertEqual({name: getattr(stored, name) for name in values}, values)

    def two_clocks(self, upstream_status: str = PLANNED) -> tuple[ClockNode, ClockNode, TimingSource]:
        """Create a T-GM with this status, a planned T-BC that follows it, and return them with the source."""
        plan = self.make_chain(self.make_domain(), names=("GM", "BC"), roles=("t-gm", "t-bc"))
        if upstream_status != PLANNED:
            self.change(plan.gm, status=upstream_status)
        return plan.gm, plan.clocks[1], plan.sources[2, 1]


class ActiveTest(ActiveCase):
    """What a clock needs to become active (rule 12)."""

    def test_reference(self) -> None:
        """A clock with its own reference can be active without a source, also as a new row."""
        clock = self.make_clock(self.make_domain(), "One", RoleChoices.T_BC, primary_reference=GNSS)
        self.change(clock, status=ACTIVE)
        new = self.make_clock(clock.domain, "Two", RoleChoices.T_BC, primary_reference=GNSS, status=ACTIVE)
        self.assert_status(new, ACTIVE)

    def test_active_upstream(self) -> None:
        """A clock whose rank 1 upstream is active can be active, a transparent clock in between as well."""
        roles = (RoleChoices.T_GM, RoleChoices.T_TC, RoleChoices.T_BC)
        plan = self.make_chain(self.make_domain(), names=("GM", "TC", "BC"), roles=roles)
        for clock in plan.clocks:
            self.change(clock, status=ACTIVE)

    def test_inactive_upstream_refused(self) -> None:
        """A planned or decommissioning rank 1 upstream does not do, whatever the fallback is."""
        gm, clock, source = self.two_clocks()
        other = self.make_clock(gm.domain, "Other", RoleChoices.T_GM, primary_reference=PRTC_A, **self.T_GM_VALUES)
        self.change(other, status=ACTIVE)
        self.make_source(source.port, self.make_port(other), rank=2)
        for status in (PLANNED, DECOMMISSIONING):
            with self.subTest(status=status):
                self.change(gm, status=status)
                self.assert_change_refused(clock, [NO_ACTIVE_UPSTREAM], status=ACTIVE)
        transparent = self.make_clock(gm.domain, "TC", RoleChoices.T_TC)
        self.make_source(self.make_port(transparent), source.upstream)
        self.assert_change_refused(transparent, [NO_ACTIVE_UPSTREAM], status=ACTIVE)
        self.change(gm, status=ACTIVE)
        self.change(clock, status=ACTIVE)
        self.change(transparent, status=ACTIVE)

    def test_no_source_refused(self) -> None:
        """A clock without a reference and without a rank 1 source is refused; a fallback alone does not do."""
        gm, clock, source = self.two_clocks(ACTIVE)
        self.change(source, rank=2)
        self.assert_change_refused(clock, [NO_SOURCE], status=ACTIVE)
        new = ClockNode(domain=gm.domain, device=self.make_device("New"), role=RoleChoices.T_BC, status=ACTIVE)
        self.assert_refused(new, NO_SOURCE)
        self.change(clock, status=DECOMMISSIONING)

    def test_masters_need_reference(self) -> None:
        """An active T-GM and an active packet master need a primary reference."""
        cases = (
            (ProfileChoices.G8275_1, RoleChoices.T_GM, "T-GM", self.T_GM_VALUES),
            (ProfileChoices.G8275_2, RoleChoices.T_GM, "T-GM", self.T_GM_VALUES),
            (ProfileChoices.G8265_1, RoleChoices.PACKET_MASTER, "Packet master", {"clock_class": 80}),
        )
        for profile, role, label, values in cases:
            with self.subTest(profile=profile):
                clock = self.make_clock(self.make_domain(profile, profile), f"GM {profile}", role, **values)
                self.assert_change_refused(clock, [f"An active {label} needs a primary reference."], status=ACTIVE)
                self.change(clock, status=ACTIVE, primary_reference=GNSS)

    def test_grandmaster_free_run(self) -> None:
        """A grandmaster can be active without a reference and supplies others; a boundary clock cannot."""
        domain = self.make_domain(profile=ProfileChoices.IEEE1588_E2E)
        roles = (RoleChoices.GRANDMASTER, RoleChoices.BOUNDARY)
        plan = self.make_chain(domain, names=("GM", "BC"), roles=roles, reference=None, performance_class=None)
        alone = self.make_clock(domain, "Alone", RoleChoices.BOUNDARY)
        self.change(plan.gm, status=ACTIVE)
        self.change(plan.clocks[1], status=ACTIVE)
        self.assert_change_refused(alone, [NO_SOURCE], status=ACTIVE)

    def test_tgm_quality(self) -> None:
        """An active T-GM needs its class, accuracy and variance; each missing one is named."""
        labels = {
            "clock_class": "clock class",
            "clock_accuracy": "clock accuracy",
            "offset_scaled_log_variance": "offset scaled log variance",
        }
        clock = self.make_clock(self.make_domain(), "GM", RoleChoices.T_GM, primary_reference=GNSS)
        reasons = [f"An active T-GM needs a value for {label}." for label in labels.values()]
        self.assert_change_refused(clock, reasons, status=ACTIVE)
        for name, label in labels.items():
            with self.subTest(missing=name):
                values = {**self.T_GM_VALUES, name: None}
                reason = f"An active T-GM needs a value for {label}."
                self.assert_change_refused(clock, [reason], status=ACTIVE, **values)
        self.change(clock, status=ACTIVE, **self.T_GM_VALUES)

    def test_packet_master_class(self) -> None:
        """An active packet master needs its clock class and nothing more."""
        domain = self.make_domain(profile=ProfileChoices.G8265_1)
        clock = self.make_clock(domain, "Master", RoleChoices.PACKET_MASTER, primary_reference=PRTC_A)
        reason = "An active Packet master needs a value for clock class."
        self.assert_change_refused(clock, [reason], status=ACTIVE)
        self.change(clock, status=ACTIVE, clock_class=80)

    def test_every_reason_is_given(self) -> None:
        """All reasons are listed together, the missing reference first."""
        clock = ClockNode(role=RoleChoices.T_GM)
        self.assertEqual(
            active_problems(clock, None),
            [
                "An active T-GM needs a primary reference.",
                "An active T-GM needs a value for clock class.",
                "An active T-GM needs a value for clock accuracy.",
                "An active T-GM needs a value for offset scaled log variance.",
            ],
        )

    def test_a_state_that_is_not_stored_yet(self) -> None:
        """The source that is to be primary and the clocks that are to be active are judged as if they were."""
        gm, clock, source = self.two_clocks()
        primary = rank1_source(clock)
        self.assertEqual(primary, source)
        self.assertEqual(active_problems(clock, primary), [NO_ACTIVE_UPSTREAM])
        self.assertEqual(active_problems(clock, primary, also_active=[clock.pk]), [NO_ACTIVE_UPSTREAM])
        self.assertEqual(active_problems(clock, primary, also_active=[gm.pk]), [])
        other = self.make_clock(gm.domain, "Other", RoleChoices.T_GM, primary_reference=PRTC_A, **self.T_GM_VALUES)
        self.change(other, status=ACTIVE)
        fallback = self.make_source(source.port, self.make_port(other), rank=2)
        fallback = TimingSource.objects.get(pk=fallback.pk)
        self.assertEqual(active_problems(clock, fallback), [])
        self.assertEqual(active_problems(clock, None), [NO_SOURCE])

    def test_reasons_name_no_other_row(self) -> None:
        """A user who may not view the upstream clock does not learn its name from a reason."""
        gm, clock, source = self.two_clocks()
        user = self.make_user("reader")
        self.grant(user, "netbox_timing.view_clocknode", {"pk": clock.pk})
        self.assertEqual(active_problems(clock, source, user=user), [NO_ACTIVE_UPSTREAM])
        self.assertNotIn(str(gm), NO_ACTIVE_UPSTREAM)


class RecheckTest(ActiveCase):
    """Rule 12 is judged again when an active clock or its rank 1 source is saved."""

    def test_resave_active_clock(self) -> None:
        """An active clock cannot lose what it needs, and can change everything else."""
        domain = self.make_domain()
        gm = self.make_clock(domain, "GM", RoleChoices.T_GM, primary_reference=GNSS, **self.T_GM_VALUES)
        clock = self.make_clock(domain, "BC", RoleChoices.T_BC, primary_reference=GNSS)
        self.activate(gm, clock)
        self.assert_change_refused(gm, ["An active T-GM needs a primary reference."], primary_reference=None)
        self.assert_change_refused(gm, ["An active T-GM needs a value for clock class."], clock_class=None)
        self.assert_change_refused(clock, [NO_SOURCE], primary_reference=None)
        self.change(gm, clock_class=7, holdover_spec="1.5 µs for 4 h")
        self.make_source(self.make_port(clock), self.make_port(gm))
        self.change(clock, primary_reference=None)
        ClockNode.objects.filter(pk=gm.pk).update(status=PLANNED)
        self.assert_change_refused(clock, [NO_ACTIVE_UPSTREAM], description="Unrelated")

    def test_source_leaves_rank_1(self) -> None:
        """The rank 1 source of an active clock keeps its rank, unless the clock has a reference or is not active."""
        gm, clock, source = self.two_clocks(ACTIVE)
        self.change(source, rank=2)
        self.change(source, rank=1)
        self.change(clock, status=ACTIVE)
        self.assert_change_refused(source, [SOURCE_OF_ACTIVE, NO_SOURCE], rank=2)
        self.change(source, link_time_error_ns=5)
        self.change(clock, primary_reference=GNSS)
        self.change(source, rank=2)

    def test_source_new_inactive_upstream(self) -> None:
        """The rank 1 source of an active clock can move to another active upstream only; a fallback is free."""
        gm, clock, source = self.two_clocks(ACTIVE)
        self.change(clock, status=ACTIVE)
        other = self.make_clock(gm.domain, "Other", RoleChoices.T_GM, primary_reference=PRTC_A, **self.T_GM_VALUES)
        port = self.make_port(other)
        for status in (PLANNED, DECOMMISSIONING):
            with self.subTest(status=status):
                self.change(other, status=status)
                self.assert_change_refused(source, [SOURCE_OF_ACTIVE, NO_ACTIVE_UPSTREAM], upstream=port)
        fallback = self.make_source(source.port, port, rank=2)
        self.change(fallback, link_time_error_ns=5)
        self.change(other, status=ACTIVE)
        self.change(source, upstream=TimingPort.objects.get(pk=port.pk))

    def test_new_rank1_source(self) -> None:
        """A new rank 1 source of an active clock is judged; a reference makes any upstream acceptable."""
        gm, clock, source = self.two_clocks()
        port = source.port
        source.delete()
        ClockNode.objects.filter(pk=clock.pk).update(status=ACTIVE)

        def new_source() -> TimingSource:
            """Return a rank 1 source that is not stored, with its rows read anew."""
            receiving, sending = (TimingPort.objects.get(pk=pk) for pk in (port.pk, source.upstream_id))
            return TimingSource(clock=receiving.clock, port=receiving, upstream=sending, rank=1)

        self.assert_refused(new_source(), NO_ACTIVE_UPSTREAM)
        self.assertFalse(TimingSource.objects.exists())
        self.change(gm, status=ACTIVE)
        self.store(new_source())
        self.change(gm, description="Still active")
        self.change(clock, primary_reference=GNSS)
        TimingSource.objects.get().delete()
        self.change(gm, status=PLANNED)
        self.store(new_source())
        self.assertEqual(TimingSource.objects.count(), 1)


class LeaveActiveTest(ActiveCase):
    """A clock on which active clocks depend stays active (rule 13)."""

    def refusal(self, count: str) -> str:
        """Return the message for this number of dependent clocks."""
        return (
            "The clock cannot leave the active status, because it is the rank 1 upstream of "
            f"{count} without a primary reference."
        )

    def test_refused(self) -> None:
        """A clock that supplies one or several active clocks can be neither planned nor decommissioning."""
        gm, clock, source = self.two_clocks(ACTIVE)
        self.change(clock, status=ACTIVE)
        for status in (PLANNED, DECOMMISSIONING):
            with self.subTest(status=status):
                self.assert_change_refused(gm, [self.refusal("1 active clock")], status=status)
        second = self.make_clock(gm.domain, "BC2", RoleChoices.T_BC)
        self.make_source(self.make_port(second), source.upstream)
        self.change(second, status=ACTIVE)
        self.assert_change_refused(gm, [self.refusal("2 active clocks")], status=PLANNED)
        self.assert_status(gm, ACTIVE)
        self.change(gm, description="Still active")

    def test_allowed_cases(self) -> None:
        """A dependent clock that has a reference, is not active or uses the clock as fallback does not matter."""
        gm, clock, source = self.two_clocks(ACTIVE)
        for status in (PLANNED, DECOMMISSIONING):
            with self.subTest(dependent=status):
                self.change(clock, status=status)
                self.change(gm, status=DECOMMISSIONING)
                self.change(gm, status=ACTIVE)
        self.change(clock, status=ACTIVE, primary_reference=GNSS)
        self.change(gm, status=PLANNED)
        self.change(gm, status=ACTIVE)

        other = self.make_clock(gm.domain, "Other", RoleChoices.T_GM, primary_reference=PRTC_A, **self.T_GM_VALUES)
        self.change(other, status=ACTIVE)
        self.change(source, rank=2)
        self.make_source(source.port, self.make_port(other), rank=1)
        self.change(clock, primary_reference=None)
        self.change(gm, status=PLANNED)
        self.assert_change_refused(other, [self.refusal("1 active clock")], status=PLANNED)

    def test_a_clock_that_is_not_active_can_be_edited(self) -> None:
        """Only leaving the active status is refused, not another change of a clock that has left it."""
        gm, clock, source = self.two_clocks(ACTIVE)
        self.change(clock, status=ACTIVE)
        ClockNode.objects.filter(pk=gm.pk).update(status=PLANNED)
        self.change(gm, description="Changed")
        self.change(gm, status=ACTIVE)


class DeleteTest(DeletionCase):
    """The rank 1 source of an active clock without a reference and its receiving port stay (rule 13)."""

    def setUp(self) -> None:
        """Create an active grandmaster, boundary clock and slave clock, the boundary clock with a fallback."""
        super().setUp()
        roles = (RoleChoices.T_GM, RoleChoices.T_BC, RoleChoices.T_TSC)
        self.plan = self.make_chain(self.make_domain(), names=("GM", "BC", "TSC"), roles=roles, active=True)
        self.source = self.plan.sources[2, 1]
        self.fallback = self.make_source(self.source.port, self.make_port(self.plan.gm, "spare"), rank=2)

    def test_source_delete_refused(self) -> None:
        """The source is kept on its page and by the model; a fallback can be deleted."""
        before = self.rows()
        self.assert_page_refused(self.page_delete(self.source), PROTECTED_SOURCE, before)
        with self.assertRaises(AbortRequest) as caught, transaction.atomic():
            self.source.delete()
        self.assertIn(PROTECTED_SOURCE, caught.exception.message)
        with self.assertRaises(AbortRequest), transaction.atomic():
            TimingSource.objects.filter(clock=self.source.clock).delete()
        self.assertEqual(self.rows(), before)
        self.page_delete(self.fallback)
        self.assertFalse(TimingSource.objects.filter(pk=self.fallback.pk).exists())

    def test_empty_text_is_no_reference(self) -> None:
        """A reference stored as an empty text counts as none."""
        ClockNode.objects.filter(pk=self.source.clock_id).update(primary_reference="")
        with self.assertRaises(AbortRequest), transaction.atomic():
            self.source.delete()

    def test_source_can_be_deleted_when_not_needed(self) -> None:
        """The source goes when its clock has a reference or is not active."""
        source = self.plan.sources[3, 1]
        ClockNode.objects.filter(pk=source.clock_id).update(status=PLANNED)
        source.delete()
        ClockNode.objects.filter(pk=self.source.clock_id).update(primary_reference=GNSS)
        self.source.delete()
        self.assertEqual(list(TimingSource.objects.all()), [self.fallback])

    def test_port_delete_refused(self) -> None:
        """The receiving port is kept on its page and by the model; another port can be deleted."""
        before = self.rows()
        self.assert_page_refused(self.page_delete(self.source.port), PROTECTED_SOURCE, before)
        with self.assertRaises(AbortRequest), transaction.atomic():
            self.source.port.delete()
        self.assertEqual(self.rows(), before)
        free = self.make_port(self.source.clock, "free")
        self.page_delete(free)
        self.assertFalse(TimingPort.objects.filter(pk=free.pk).exists())

    def test_bulk_delete_refused(self) -> None:
        """A selection that holds the source or its receiving port is refused, and the other rows stay."""
        free = self.make_port(self.source.clock, "free")
        before = self.rows()
        self.assert_page_refused(self.page_bulk_delete(self.fallback, self.source), PROTECTED_SOURCE, before)
        self.assert_page_refused(self.page_bulk_delete(free, self.source.port), PROTECTED_SOURCE, before)

    def test_rest_delete_refused(self) -> None:
        """The REST API refuses the source and its receiving port, single and in bulk."""
        free = self.make_port(self.source.clock, "free")
        before = self.rows()
        for row, other in ((self.source, self.fallback), (self.source.port, free)):
            with self.subTest(row=str(row)):
                self.assert_rest_refused(self.rest_delete(row), 400, PROTECTED_SOURCE, before)
                response: Any = self.rest_bulk_delete(other, row)
                self.assert_rest_refused(response, 400, "1 of 2 objects could not be deleted.", before)
                (error,) = response.json()["errors"]
                self.assertEqual(error["id"], row.pk)
                self.assertIn(PROTECTED_SOURCE, error["errors"]["__all__"][0])

    def test_upstream_clock_refused(self) -> None:
        """A clock whose port is an upstream is protected, on its page, through REST and by the model."""
        before = self.rows()
        clock = self.plan.clocks[1]
        self.assert_page_refused(self.page_delete(clock), "1 dependent objects were found", before)
        self.assert_rest_refused(self.rest_delete(clock), 409, "1 dependent objects were found", before)
        with self.assertRaises(ProtectedError):
            clock.delete()
        self.assertEqual(self.rows(), before)

    def test_own_sources_pass(self) -> None:
        """A clock that only receives can be deleted, active or not, and takes its ports and sources with it."""
        gm, clock, last = self.plan.clocks
        self.page_delete(last)
        self.assertFalse(ClockNode.objects.filter(pk=last.pk).exists())
        self.assertCountEqual(TimingSource.objects.all(), [self.source, self.fallback])
        self.assertEqual(self.rest_delete(clock).status_code, 204)
        self.assertEqual([model.objects.count() for model in (ClockNode, TimingPort, TimingSource)], [1, 2, 0])

    def test_only_the_own_clock_lets_a_source_pass(self) -> None:
        """The source passes for its own clock, alone or among others, and for nothing else."""
        gm, clock, last = self.plan.clocks
        everything = ClockNode.objects.all()
        for origin in (clock, everything, everything.filter(pk=clock.pk)):
            refuse_source_deletion(self.source, origin)
        for origin in (None, last, everything.exclude(pk=clock.pk), self.source.port, TimingPort.objects.all()):
            with self.subTest(origin=type(origin).__name__), self.assertRaises(AbortRequest):
                refuse_source_deletion(self.source, origin)


class CreationOrderTest(ActiveCase):
    """A plan can be entered from the domain down."""

    def test_order_domain_clock_port_source(self) -> None:
        """Every step from the domain to the sources is accepted, and the clocks become active at the end."""
        domain = self.make_domain()
        self.assertEqual(domain.clocks.count(), 0)
        gm = self.make_clock(domain, "GM", RoleChoices.T_GM, primary_reference=PRTC_A, **self.T_GM_VALUES)
        clock = self.make_clock(domain, "BC", RoleChoices.T_BC)
        self.assertEqual([gm.status, clock.status], [PLANNED, PLANNED])
        sending, receiving = self.make_port(gm), self.make_port(clock)
        self.make_source(receiving, sending)
        self.assert_change_refused(clock, [NO_ACTIVE_UPSTREAM], status=ACTIVE)
        self.change(gm, status=ACTIVE)
        self.change(clock, status=ACTIVE)


class InvariantTest(ActiveCase):
    """The chain of every active clock leads to a source of time."""

    STEPS = 500

    def assert_chains(self, domain: TimingDomain) -> int:
        """Follow the rank 1 sources of every active clock through the stored rows; return the longest chain."""
        clocks = {clock.pk: clock for clock in domain.clocks.all()}
        upstream = dict(TimingSource.objects.filter(rank=1).values_list("clock_id", "upstream__clock_id"))
        longest = 0
        for start in clocks.values():
            if start.status != ACTIVE:
                continue
            path = [start]
            while not path[-1].primary_reference and path[-1].role != RoleChoices.GRANDMASTER:
                self.assertIn(path[-1].pk, upstream, "the chain ends at a clock without a source of time")
                path.append(clocks[upstream[path[-1].pk]])
                self.assertEqual(path[-1].status, ACTIVE)
                self.assertLessEqual(len(path), len(clocks), "the chain is a loop")
            longest = max(longest, len(path))
        return longest

    def test_chain_of_every_active_clock(self) -> None:
        """After each of many writes, accepted or refused, every chain ends at a reference or a grandmaster."""
        domain = self.make_domain(profile=ProfileChoices.IEEE1588_E2E)
        gm = self.make_clock(domain, "GM", RoleChoices.GRANDMASTER)
        others = [self.make_clock(domain, f"BC{number}", RoleChoices.BOUNDARY) for number in range(5)]
        ports = {clock.pk: self.make_port(clock).pk for clock in (gm, *others)}
        choose = random.Random(1588)

        def write(kind: str) -> None:
            """Make one write of a kind with values chosen at random; a refusal raises an exception."""
            if kind == "status":
                clock = ClockNode.objects.get(pk=choose.choice([*ports]))
                clock.status = choose.choice([*[ACTIVE] * 6, PLANNED, DECOMMISSIONING])
                self.store(clock)
            elif kind == "reference":
                clock = ClockNode.objects.get(pk=choose.choice([*ports]))
                clock.primary_reference = choose.choice([None, None, GNSS])
                self.store(clock)
            elif kind == "new source":
                receiver, sender = choose.sample([*ports], 2)
                port = TimingPort.objects.get(pk=ports[receiver if receiver != gm.pk else sender])
                other = TimingPort.objects.get(pk=ports[sender if receiver != gm.pk else receiver])
                rank = choose.choice([rank for rank in (1, 2, 3) if not port.clock.sources.filter(rank=rank).exists()])
                self.store(TimingSource(clock=port.clock, port=port, upstream=other, rank=rank))
            else:
                source = TimingSource.objects.order_by("pk")[choose.randrange(TimingSource.objects.count())]
                if kind == "delete source":
                    source.delete()
                elif kind == "rank":
                    used = source.clock.sources.values_list("rank", flat=True)
                    source.rank = choose.choice([rank for rank in (1, 2, 3, 4) if rank not in used])
                    self.store(source)
                else:
                    pk = choose.choice([pk for pk in ports if pk != source.clock_id])
                    source.upstream = TimingPort.objects.get(pk=ports[pk])
                    self.store(source)

        accepted: Counter[str] = Counter()
        refused: Counter[str] = Counter()
        longest = 0
        for _step in range(self.STEPS):
            kinds = ["status", "status", "reference"]
            if TimingSource.objects.count() < 12:
                kinds += ["new source", "new source"]
            if TimingSource.objects.exists():
                kinds += ["delete source", "rank", "upstream"]
            kind = choose.choice(kinds)
            try:
                with transaction.atomic():
                    write(kind)
            except IndexError:
                continue
            except (ValidationError, AbortRequest):
                refused[kind] += 1
            else:
                accepted[kind] += 1
            longest = max(longest, self.assert_chains(domain))
        # The sequence is worth something only when every kind of write was both accepted and refused.
        kinds = ["status", "reference", "new source", "delete source", "rank", "upstream"]
        self.assertEqual([kind for kind in kinds if not accepted[kind]], [])
        self.assertEqual([kind for kind in kinds if kind != "new source" and not refused[kind]], [])
        self.assertGreaterEqual(longest, 3)


class ActiveConcurrencyTest(TwoConnectionsMixin, TimingObjectsMixin, TransactionTestCase):
    """Changes on two database connections cannot leave an active clock without its source of time."""

    LEAVE = (
        "The clock cannot leave the active status, because it is the rank 1 upstream of 1 active clock "
        "without a primary reference."
    )

    def setUp(self) -> None:
        """Create an active T-GM, a planned T-BC that follows it, and a second active T-GM."""
        domain = self.make_domain()
        plan = self.make_chain(domain, ("GM", "BC"), ("t-gm", "t-bc"))
        self.gm, self.clock = plan.clocks
        self.source = plan.sources[2, 1]
        values = self.master_values("t-gm", PRTC_A)
        self.other = self.make_clock(domain, "Other", "t-gm", primary_reference=PRTC_A, **values)
        self.activate(self.gm, self.other)

    def changed(self, row: Any, **values: Any) -> Any:
        """Return a copy of a stored row with new values, found valid but not saved."""
        row = type(row).objects.get(pk=row.pk)
        for name, value in values.items():
            setattr(row, name, value)
        row.full_clean()
        return row

    def statuses(self) -> tuple[str, str]:
        """Return the stored statuses of the upstream clock and of the clock that follows it."""
        rows = ClockNode.objects.in_bulk([self.gm.pk, self.clock.pk])
        return rows[self.gm.pk].status, rows[self.clock.pk].status

    def test_activated_while_the_upstream_leaves(self) -> None:
        """Whichever change is first, the other one is refused."""
        leave, activate = self.changed(self.gm, status=PLANNED), self.changed(self.clock, status=ACTIVE)
        self.assert_aborted(self.run_behind(leave.save, activate.save), NO_ACTIVE_UPSTREAM)
        self.assertEqual(self.statuses(), (PLANNED, PLANNED))
        self.changed(self.gm, status=ACTIVE).save()
        self.assert_aborted(self.run_behind(activate.save, leave.save), self.LEAVE)
        self.assertEqual(self.statuses(), (ACTIVE, ACTIVE))

    def test_both_changes_started_together(self) -> None:
        """Without any order between them, exactly one of the two changes is stored."""
        leave, activate = self.changed(self.gm, status=PLANNED), self.changed(self.clock, status=ACTIVE)
        outcomes = self.run_together(leave.save, activate.save)
        self.assert_one_aborted(outcomes, NO_ACTIVE_UPSTREAM if outcomes[0] is None else self.LEAVE)
        self.assertIn(self.statuses(), ((PLANNED, PLANNED), (ACTIVE, ACTIVE)))

    def test_activated_while_its_source_is_deleted(self) -> None:
        """The source or its receiving port goes first and the clock stays planned, or the other way round."""
        for model, pk in ((TimingSource, self.source.pk), (TimingPort, self.source.port_id)):
            row = model.objects.get(pk=pk)
            activate = self.changed(self.clock, status=ACTIVE)
            with self.subTest(row=str(row)):
                outcome = self.run_behind(activate.save, row.delete)
                self.assertIsInstance(outcome, AbortRequest)
                self.assertIn(PROTECTED_SOURCE, str(getattr(outcome, "message", "")))
                self.assertTrue(TimingSource.objects.filter(pk=self.source.pk).exists())
                self.changed(self.clock, status=PLANNED).save()
        port = TimingPort.objects.get(pk=self.source.port_id)
        self.assert_aborted(self.run_behind(port.delete, self.changed(self.clock, status=ACTIVE).save), NO_SOURCE)
        self.assertEqual(self.statuses(), (ACTIVE, PLANNED))

    def test_source_deleted_by_a_queryset(self) -> None:
        """A deletion that does not go through the row waits for the lock too."""
        activate = self.changed(self.clock, status=ACTIVE)
        outcome = self.run_behind(activate.save, TimingSource.objects.filter(pk=self.source.pk).delete)
        self.assertIsInstance(outcome, AbortRequest)
        self.assertTrue(TimingSource.objects.filter(pk=self.source.pk).exists())

    def test_source_turned_to_a_clock_that_leaves(self) -> None:
        """The source of an active clock cannot go to a clock that leaves the active status at the same time."""
        self.changed(self.clock, status=ACTIVE).save()
        turned = self.changed(self.source, upstream=self.make_port(self.other, "down"))
        leave = self.changed(self.other, status=PLANNED)
        message = f"{SOURCE_OF_ACTIVE} {NO_ACTIVE_UPSTREAM}"
        self.assert_aborted(self.run_behind(leave.save, turned.save), message)
        self.assertEqual(TimingSource.objects.get().upstream.clock, self.gm)
        self.changed(self.other, status=ACTIVE).save()
        self.assert_aborted(self.run_behind(turned.save, leave.save), self.LEAVE)
        self.assertEqual(TimingSource.objects.get().upstream.clock, self.other)

    def test_reference_removed_while_the_upstream_leaves(self) -> None:
        """An active clock cannot give up its reference while its upstream leaves the active status."""
        self.changed(self.clock, status=ACTIVE, primary_reference=PRTC_A).save()
        remove = self.changed(self.clock, primary_reference=None)
        leave = self.changed(self.gm, status=PLANNED)
        self.assert_aborted(self.run_behind(leave.save, remove.save), NO_ACTIVE_UPSTREAM)
        self.changed(self.gm, status=ACTIVE).save()
        self.assert_aborted(self.run_behind(remove.save, leave.save), self.LEAVE)

    def test_ranks_exchanged_behind_one_lock(self) -> None:
        """An action that locks the plan first can exchange ranks when it stores the new rank 1 source first."""
        self.changed(self.clock, status=ACTIVE).save()
        backup = self.make_source(self.source.port, self.make_port(self.other, "down"), rank=2)
        leave = self.changed(self.other, status=PLANNED)

        def exchange() -> None:
            """Exchange the ranks of the two sources."""
            lock_plan(self.source)
            backup.rank, self.source.rank = 1, 2
            backup.save()
            self.source.save()

        self.assert_aborted(self.run_behind(exchange, leave.save), self.LEAVE)
        self.assertEqual(list(self.clock.sources.values_list("pk", "rank")), [(backup.pk, 1), (self.source.pk, 2)])
        backup.rank = 2
        with self.assertRaises(AbortRequest) as caught:
            backup.save()
        self.assertEqual(caught.exception.message, f"{SOURCE_OF_ACTIVE} {NO_SOURCE}")
        self.assertEqual(TimingSource.objects.get(pk=backup.pk).rank, 1)

    def test_profile_changed(self) -> None:
        """A clock is refused when its domain gets another profile after the clock was validated."""
        domain = self.make_domain("Empty")
        clock = ClockNode(domain=domain, device=self.make_device("New"), role="t-bc")
        clock.full_clean()
        outcome = self.run_behind(self.changed(domain, **self.domain_fields(ProfileChoices.G8275_2)).save, clock.save)
        self.assert_aborted(outcome, "The profile of the timing domain was changed at the same time. Please try again.")
        self.assertFalse(ClockNode.objects.filter(domain=domain).exists())

    def test_domain_deleted(self) -> None:
        """A clock whose domain is being deleted is refused with a message."""
        domain = self.make_domain("Empty")
        clock = ClockNode(domain=domain, device=self.make_device("New"), role="t-bc")
        clock.full_clean()
        outcome = self.run_behind(TimingDomain.objects.get(pk=domain.pk).delete, clock.save)
        self.assert_aborted(outcome, "The timing domain of the clock no longer exists.")
