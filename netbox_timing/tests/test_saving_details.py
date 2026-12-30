"""Details of the two actions and of the order in which a bulk write is stored."""

import re
from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from core.signals import clear_events
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, OperationalError, connection
from django.db.models import Model
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from psycopg.errors import ForeignKeyViolation, UniqueViolation
from users.models import User
from utilities.exceptions import AbortRequest

from netbox_timing.actions import ActionFailure, ActionRefused, _all_or_nothing, activate, activation_failures, viewable
from netbox_timing.actions import make_primary as make_source_primary
from netbox_timing.collisions import RefuseCollisionViewSetMixin, _duplicate, refusal
from netbox_timing.locking import _domains_of, lock_plans_of, refuse_deadlock
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.rules import is_complete
from netbox_timing.rules.base import stored
from netbox_timing.save_order import Change, _chain_links, changed, in_order, save_order
from netbox_timing.tests.base import TimingObjectsMixin
from netbox_timing.tests.test_growth import queries
from netbox_timing.tests.test_save_order import BulkCase


class RefusalTest(SimpleTestCase):
    """The refusal of an action as an exception."""

    def test_text(self) -> None:
        """The refusal reads as its sentence, for a log or a script, and its rows cannot be changed."""
        failure = ActionFailure(3, "GM (Domain)", "Not planned.")
        self.assertEqual(str(ActionRefused("Nothing was done.", [failure])), "Nothing was done.")
        with self.assertRaises(FrozenInstanceError):
            failure.reason = ""  # type: ignore[misc]


class CollisionSentenceTest(SimpleTestCase):
    """The sentence for a constraint that the database names."""

    def test_sentences(self) -> None:
        """Each unique constraint of the plugin has the sentence of its rule, and any other name has none."""
        rank = "Key (clock_id, rank)=(17, 2) already exists."
        for constraint, detail, sentence in (
            ("netbox_timing_timingdomain_name_key", "", "Timing domain with this Name already exists."),
            ("netbox_timing_clocknode_unique_device_domain", "", "The device already has a clock in this domain."),
            ("netbox_timing_timingport_unique_clock_interface", "", "The clock already has a port on this interface."),
            ("netbox_timing_timingsource_unique_clock_rank", rank, "Another source of the clock already has rank 2."),
            ("netbox_timing_timingsource_unique_clock_rank", "", None),
            ("netbox_timing_timingsource_pkey", rank, None),
        ):
            with self.subTest(constraint=constraint, detail=detail):
                self.assertEqual(_duplicate(constraint, detail), sentence)
        self.assertIsNone(refusal(IntegrityError("Something else")))

    @staticmethod
    def make_error(kind: type[Exception], **diag: Any) -> IntegrityError:
        """Return the error Django raises for an error of the database that names a table and a constraint."""
        named = type(kind.__name__, (kind,), {"diag": SimpleNamespace(**diag)})
        error = IntegrityError()
        error.__cause__ = named()
        return error

    def test_unknown_or_unnamed_table(self) -> None:
        """An error about another table, or about none, is not one of the plugin."""
        for kind in (ForeignKeyViolation, UniqueViolation):
            for table in ("dcim_device", None):
                with self.subTest(kind=kind.__name__, table=table):
                    error = self.make_error(kind, table_name=table, constraint_name=None, message_detail=None)
                    self.assertIsNone(refusal(error))

    def test_deletion_is_left_to_netbox(self) -> None:
        """A collision of a request that stores rows is refused; the error of a deletion goes to NetBox as it is."""

        class Base:
            """What stands behind the mixin."""

            def handle_exception(self, exc: Exception) -> Exception:
                """Return what arrives."""
                return exc

        class View(RefuseCollisionViewSetMixin, Base):
            """A view with the mixin."""

        error = self.make_error(
            UniqueViolation,
            table_name="netbox_timing_timingdomain",
            constraint_name="netbox_timing_timingdomain_name_key",
            message_detail=None,
        )
        view: Any = View()
        view.request = SimpleNamespace(method="DELETE")
        self.assertIs(view.handle_exception(error), error)
        view.request = SimpleNamespace(method="POST")
        with self.assertRaisesMessage(AbortRequest, "Timing domain with this Name already exists."):
            view.handle_exception(error)


class ActionDetailTest(TimingObjectsMixin, TestCase):
    """Who is refused by which answer, and what a refusal leaves behind."""

    def setUp(self) -> None:
        """Create a chain of planned clocks."""
        self.plan = self.make_chain(self.make_domain())
        self.events: list[object] = []
        clear_events.connect(self.note)
        self.addCleanup(clear_events.disconnect, self.note)

    def note(self, **kwargs: Any) -> None:
        """Note that the queued events are dropped."""
        self.events.append(kwargs)

    def assert_all_planned(self) -> None:
        """Assert that no clock became active."""
        self.assertEqual(set(ClockNode.objects.values_list("status", flat=True)), {"planned"})

    def test_one_hidden_clock_among_all(self) -> None:
        """All planned clocks cannot be activated by a user who may not view one of them, whatever they may change."""
        user = self.make_user("limited", "netbox_timing.change_clocknode")
        self.grant(user, "netbox_timing.view_clocknode", {"device__name__in": ["GM", "BC1", "BC2"]})
        with self.assertRaisesMessage(
            PermissionDenied, "You do not have the permission to view and change every chosen clock."
        ):
            activate(self.plan.domain, user)
        self.assert_all_planned()

    def test_failure_names_a_clock_the_user_may_view(self) -> None:
        """A clock that is not planned is named to a user who may view it, and not to one who may not."""
        gm, one = self.plan.clocks[:2]
        self.activate(gm)
        ClockNode.objects.filter(pk=one.pk).update(status="active")
        user = self.make_user("limited", "netbox_timing.change_clocknode")
        self.grant(user, "netbox_timing.view_clocknode", {"device__name": "GM"})
        failures = activation_failures(self.plan.domain, user, [one.pk, gm.pk])
        reason = "This is not a planned clock of the domain."
        self.assertEqual(failures, [ActionFailure(one.pk, "", reason), ActionFailure(gm.pk, "GM (Domain)", reason)])

    def test_change_permission_judged_before_the_change(self) -> None:
        """A permission that covers only the new ranks does not allow to give them."""
        first = self.plan.sources[3, 1]
        second = self.make_source(
            self.make_port(self.plan.clocks[2], "spare"), self.make_port(self.plan.gm, "spare"), rank=2
        )
        user = self.make_user("limited", "netbox_timing.view_timingsource")
        self.grant(user, "netbox_timing.change_timingsource", [{"pk": first.pk, "rank": 2}, {"pk": second.pk}])
        with self.assertRaisesMessage(
            PermissionDenied, "You do not have the permission to change every source whose rank would change."
        ):
            make_source_primary(second, user)
        ranks = dict(TimingSource.objects.values_list("pk", "rank"))
        self.assertEqual((ranks[first.pk], ranks[second.pk]), (1, 2))

    def test_refusal_while_storing(self) -> None:
        """A clock whose saving is refused is a failure of the action, and nothing else is stored."""
        user = User.objects.create_superuser(username="planner")
        gm = self.plan.gm
        with (
            patch.object(ClockNode, "save", side_effect=AbortRequest("Please try again.")),
            self.assertRaises(ActionRefused) as caught,
        ):
            activate(self.plan.domain, user, [gm.pk])
        self.assertEqual(caught.exception.failures, (ActionFailure(gm.pk, "GM (Domain)", "Please try again."),))
        self.assert_all_planned()

    def test_events_dropped_when_the_transaction_is_refused(self) -> None:
        """A refusal at the end of the transaction drops the events of what is not stored."""
        with self.assertRaisesMessage(ActionRefused, "Please try again."), _all_or_nothing(self.plan.domain):
            raise AbortRequest("Please try again.")
        self.assertEqual(len(self.events), 1)

    def test_incomplete_row(self) -> None:
        """A row counts as complete only with a value in every field and an existing related row."""
        port = self.plan.sources[2, 1].port
        self.assertIs(is_complete(port, "clock", "interface"), True)
        self.assertIs(is_complete(TimingPort(clock_id=port.clock_id), "clock", "interface"), False)
        self.assertIs(is_complete(TimingPort(clock_id=0), "clock"), False)
        self.assertIs(is_complete(port, "clock", "ip_address"), False)

    def test_state_before_is_taken_by_the_action(self) -> None:
        """Both actions note the state before the change, so NetBox does not have to warn that it is missing."""
        self.client.force_login(User.objects.create_superuser(username="planner"))
        bc = self.plan.clocks[2]
        source = self.make_source(self.make_port(bc, "spare"), self.make_port(self.plan.gm, "spare"), rank=2)
        for name, row in (("timingsource-make-primary", source), ("timingdomain-activate", self.plan.domain)):
            with self.subTest(action=name), self.assertNoLogs("netbox.models.features", "WARNING"):
                response = self.client.post(reverse(f"plugins-api:netbox_timing-api:{name}", args=[row.pk]))
                self.assertEqual(response.status_code, 200, response.content)


class LockTest(TimingObjectsMixin, TestCase):
    """The lock of a domain that every change of its plan takes first."""

    LOCK = re.compile(
        r'FROM "netbox_timing_timingdomain" .* ORDER BY (1|"netbox_timing_timingdomain"."id") ASC FOR NO KEY UPDATE$'
    )

    def locks(self, call: Any) -> list[str]:
        """Return the queries of a call that lock rows."""
        with CaptureQueriesContext(connection) as queries:
            call()
        return [query["sql"] for query in queries if " FOR " in query["sql"] and "UPDATE" in query["sql"]]

    def test_order_and_strength(self) -> None:
        """Domains are locked in the order of their IDs, and rows that only refer to them are left alone."""
        for name in ("B", "A"):
            self.make_domain(name)
        found = self.locks(lambda: lock_plans_of(TimingDomain.objects.all()))
        self.assertEqual(len(found), 1)
        self.assertRegex(found[0], self.LOCK)

    def test_clock_that_moves(self) -> None:
        """A clock that goes to another domain locks both; a new one locks the domain it is to go to."""
        domains = [self.make_domain(name) for name in ("One", "Two")]
        clock = self.make_clock(domains[0], "BC", "t-bc")
        clock.domain = domains[1]
        self.assertEqual(_domains_of(clock), {domain.pk for domain in domains})
        self.assertEqual(_domains_of(ClockNode(domain=domains[1])), {domains[1].pk})

    def test_deletion_locks_the_domain_first(self) -> None:
        """Rows that a queryset deletes lock their domain, for each model of a plan."""
        plan = self.make_chain(self.make_domain())
        spare = self.make_clock(plan.domain, "Spare", "t-bc")
        port = self.make_port(self.make_clock(plan.domain, "With port", "t-bc"))
        rows: tuple[Model, ...] = (plan.sources[4, 1], port, spare)
        for row in rows:
            with self.subTest(model=type(row).__name__):
                found = self.locks(type(row)._default_manager.filter(pk=row.pk).delete)
                self.assertRegex(found[0], self.LOCK)

    def test_rest_update_locks_the_domain_first(self) -> None:
        """A change through the REST API locks the domain before the row."""
        clock = self.make_clock(self.make_domain(), "BC", "t-bc")
        self.client.force_login(User.objects.create_user(username="admin", is_superuser=True))
        url = reverse("plugins-api:netbox_timing-api:clocknode-detail", args=[clock.pk])

        def send() -> None:
            """Change the description."""
            answer = self.client.patch(url, {"description": "New"}, content_type="application/json")
            self.assertEqual(answer.status_code, 200)

        found = self.locks(send)
        self.assertRegex(found[0], self.LOCK)

    def test_other_errors_of_the_database(self) -> None:
        """Only a deadlock is turned into a message."""
        with self.assertRaises(OperationalError), refuse_deadlock():
            raise OperationalError("The connection is lost.")


class SaveOrderDetailTest(TimingObjectsMixin, TestCase):
    """The order of a bulk write in small cases."""

    def test_few_and_independent_changes(self) -> None:
        """No, one and independent changes keep their order."""
        rows = [self.make_domain(name) for name in ("C", "A", "B")]
        self.assertEqual(save_order([]), [])
        self.assertEqual(save_order([changed(rows[0], {"name": "D"})]), [0])
        self.assertEqual(save_order([changed(row, {"description": "New"}) for row in rows]), [0, 1, 2])

    def test_value_is_given_up_first(self) -> None:
        """A name is given up before another row takes it, and the rows themselves stay as they are."""
        one, two = self.make_domain("One"), self.make_domain("Two")
        changes = [changed(one, {"name": "Two"}), changed(two, {"name": "Three"})]
        self.assertEqual(save_order(changes), [1, 0])
        self.assertEqual(save_order(changes[::-1]), [0, 1])
        self.assertEqual((one.name, changes[0].before.name, changes[0].after.name), ("One", "One", "Two"))
        new = Change(None, TimingDomain(name="Two"))
        self.assertEqual(save_order([new, changes[1]]), [1, 0])

    def test_status_of_a_part_of_a_chain(self) -> None:
        """Clocks become active downwards and leave upwards; an upstream clock that is not changed does not matter."""
        plan = self.make_chain(self.make_domain())
        _gm, one, two, last = plan.clocks
        up = [changed(clock, {"status": "active"}) for clock in (last, two, one)]
        self.assertEqual(save_order(up), [2, 1, 0])
        down = [changed(clock, {"status": "planned"}) for clock in (one, two, last)]
        self.assertEqual(save_order(down), [2, 1, 0])

    def test_new_ports(self) -> None:
        """An interface is given up before a new port takes it; a port without a clock does not disturb that."""
        plan = self.make_chain(self.make_domain())
        port = plan.sources[2, 1].port
        spare = self.make_interface(port.interface.device, "spare")
        changes = [
            Change(None, TimingPort(interface=spare)),
            Change(None, TimingPort(clock=port.clock, interface=port.interface)),
            changed(port, {"interface": spare}),
        ]
        order = save_order(changes)
        self.assertCountEqual(order, [0, 1, 2])
        self.assertLess(order.index(2), order.index(1))

    def test_primary_sources_of_a_chain(self) -> None:
        """Of the clocks of a chain the upper one gets its primary source first, be it a new or a stored source."""
        plan = self.make_chain(self.make_domain())
        rows = [plan.sources[number, 1] for number in (4, 3, 2)]
        TimingSource.objects.update(rank=2)
        for row in rows:
            row.refresh_from_db()
        raised = [changed(row, {"rank": 1}) for row in rows]
        self.assertEqual(save_order(raised), [2, 1, 0])
        self.assertEqual(save_order(raised[::-1]), [0, 1, 2])
        new = [Change(None, change.after) for change in raised]
        self.assertEqual(save_order(new), [2, 1, 0])
        backups = [changed(row, {"rank": 3}) for row in rows]
        self.assertEqual(save_order(backups), [0, 1, 2])
        # A source that is no primary one before and after is in nobody's way.
        self.assertEqual(save_order([raised[0], backups[1]]), [0, 1])

    def test_ports_that_are_in_the_way_of_each_other(self) -> None:
        """An interface counts within a domain, and a clock only when its role has one port."""
        metro, other = self.make_domain("Metro"), self.make_domain("Other")
        for role, clock_given_up_first in (("t-tsc", True), ("t-bc", False)):
            devices = [self.make_device(f"{role} {number}") for number in (1, 2, 3)]
            one, two, elsewhere = (
                self.make_clock(domain, device, role)
                for domain, device in zip((metro, metro, other), devices, strict=True)
            )
            port = self.make_port(one, "eth1")
            used, spare, new = (self.make_interface(devices[0], name) for name in ("eth1", "eth2", "eth3"))
            for case, taker, interface, leaver, first in (
                ("interface in the domain", two, used, {"interface": spare}, True),
                ("interface in another domain", elsewhere, used, {"interface": spare}, False),
                ("clock", one, new, {"clock": two, "interface": spare}, clock_given_up_first),
            ):
                with self.subTest(role=role, case=case):
                    changes = [Change(None, TimingPort(clock=taker, interface=interface)), changed(port, leaver)]
                    self.assertEqual(save_order(changes), [1, 0] if first else [0, 1])

    def test_rows_in_a_given_order(self) -> None:
        """A queryset is put into the order of a list of IDs."""
        rows = [self.make_domain(name) for name in ("A", "B", "C")]
        wanted = [rows[at] for at in (1, 2, 0)]
        self.assertEqual(list(in_order(TimingDomain.objects.all(), [row.pk for row in wanted])), wanted)


class WorkTest(TimingObjectsMixin, TestCase):
    """The work depends on the rows that are asked for, not on all rows there are."""

    def test_other_clocks_are_not_read(self) -> None:
        """What a user may view, and the names of refused clocks, are read for the given clocks only."""
        domain, other = self.make_domain("Metro"), self.make_domain("Other")
        clock, foreign = self.make_clock(domain, "BC", "t-bc"), self.make_clock(other, "Foreign", "t-bc")
        user = User.objects.create_user(username="admin", is_superuser=True)
        calls: dict[str, Any] = {
            "view": lambda: viewable([clock], user),
            "names": lambda: activation_failures(domain, user, [foreign.pk]),
        }
        before = {name: [rows for _sql, rows in queries(call)] for name, call in calls.items()}
        for number in range(3):
            self.make_clock(other, f"More {number}", "t-bc")
        for name, call in calls.items():
            with self.subTest(name=name):
                self.assertEqual([rows for _sql, rows in queries(call)], before[name])

    def test_new_row_is_not_looked_for(self) -> None:
        """A row that is not stored yet costs no query to find out what is stored of it."""
        with self.assertNumQueries(0):
            self.assertIsNone(stored(ClockNode()))
            self.assertEqual(_domains_of(TimingDomain()), set())

    def test_one_link_for_each_change(self) -> None:
        """Each source of a chain waits for the next change above it only, not for every one up to the top."""
        plan = self.make_chain(self.make_domain())
        changes = [changed(plan.sources[number, 1], {}) for number in (2, 3, 4)]
        self.assertCountEqual(_chain_links(changes), [(1, 0), (2, 1)])


class DomainOfClocksTest(BulkCase):
    """Clocks on one device pass from domain to domain in one request."""

    def test_domains_pass_on(self) -> None:
        """A clock leaves its domain before the other clock of the device takes the place, whatever the names are."""
        for number, names in enumerate((("A", "B", "C"), ("Z", "Y", "X"))):
            with self.subTest(names=names):
                first, second, third = (self.make_domain(f"{name}{number}") for name in names)
                device = self.make_device(f"Device {number}")
                clocks = [self.make_clock(domain, device, "t-bc") for domain in (first, second)]
                self.assert_stored("patch", {clocks[0]: {"domain": second}, clocks[1]: {"domain": third}})
