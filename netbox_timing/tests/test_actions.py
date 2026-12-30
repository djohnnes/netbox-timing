"""Activate and Make primary: what they change, what they refuse, and that a refusal changes nothing."""

from typing import Any
from unittest.mock import patch

from core.choices import ObjectChangeActionChoices
from core.models import ObjectChange
from core.signals import clear_events
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.db.models import Model
from django.test import TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from users.models import User
from utilities.exceptions import AbortRequest

from netbox_timing.actions import ActionRefused, activate, activation_failures, make_primary, viewable
from netbox_timing.choices import ClockStatusChoices, PrimaryReferenceChoices, RoleChoices
from netbox_timing.locking import lock_plan
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.tests.base import Plan, TimingObjectsMixin
from netbox_timing.tests.connections import OtherConnection, Request, TwoConnectionsMixin, request_for

INACTIVE_UPSTREAM = "The upstream clock of the rank 1 source is not active."
NO_SOURCE = "An active clock needs a primary reference or a rank 1 source."
NOT_PLANNED = "This is not a planned clock of the domain."
LOOP = "This source would close a loop: the rank 1 sources of the upstream clock lead back to the clock itself."
NOT_PRIMARY = "No rank has been changed, because the source cannot be made primary."


class ActionCase(TimingObjectsMixin, TestCase):
    """What the tests of the actions share: a superuser, the REST calls, and a picture of all rows."""

    def setUp(self) -> None:
        """Log a superuser in."""
        self.user = User.objects.create_superuser(username="planner")
        self.client.force_login(self.user)

    def rest(self, action: str, row: Model, data: Any = None) -> Any:
        """Start an action on a row through the REST API; without data the request has no body."""
        url = reverse(f"plugins-api:netbox_timing-api:{row._meta.model_name}-{action}", args=[row.pk])
        if data is None:
            return self.client.post(url)
        return self.client.post(url, data, content_type="application/json")

    @staticmethod
    def rows() -> list[Any]:
        """Return the values of every clock and source and the number of change log entries."""
        return [list(model.objects.order_by("pk").values()) for model in (ClockNode, TimingSource)] + [
            ObjectChange.objects.count()
        ]

    @staticmethod
    def changes(model: type[Model]) -> list[ObjectChange]:
        """Return the change log entries of the rows of a model, the oldest first."""
        return list(ObjectChange.objects.filter(changed_object_type__model=model._meta.model_name).order_by("pk"))

    def assert_refused(self, call: Any, detail: str, failures: list[tuple[int, str, str]]) -> None:  # type: ignore[override]
        """Assert that a call is refused with this sentence and these failures and changes nothing."""
        before = self.rows()
        with self.assertRaises(ActionRefused) as caught:
            call()
        self.assertEqual(caught.exception.detail, detail)
        self.assertEqual([(row.id, row.display, row.reason) for row in caught.exception.failures], failures)
        self.assertEqual(self.rows(), before)


class ActivateTest(ActionCase):
    """Chosen planned clocks become active together, upstream clocks first, or not at all."""

    # In the order of the clock list the grandmaster of these names comes last.
    NAMES = ("Z", "Y", "X", "W")

    @staticmethod
    def not_activated(count: int) -> str:
        """Return the sentence of a refusal in which this many clocks fail."""
        if count == 1:
            return "No clock has been activated, because one of the chosen clocks cannot be activated."
        return f"No clock has been activated, because {count} of the chosen clocks cannot be activated."

    def statuses(self, plan: Plan) -> list[str]:
        """Return the stored statuses of the clocks of a plan."""
        stored = dict(ClockNode.objects.values_list("pk", "status"))
        return [stored[clock.pk] for clock in plan.clocks]

    def test_chain_order(self) -> None:
        """The clocks of a chain are stored from the grandmaster down, whatever order they are given in."""
        plan = self.make_chain(self.make_domain(), names=self.NAMES)
        response = self.rest("activate", plan.domain, {"clocks": [plan.clocks[at].pk for at in (2, 0, 3, 1)]})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual([row["display"] for row in response.json()["activated"]], [str(row) for row in plan.clocks])
        self.assertEqual([change.changed_object_id for change in self.changes(ClockNode)], [c.pk for c in plan.clocks])
        self.assertEqual(self.statuses(plan), ["active"] * 4)

    def test_order_in_a_ring(self) -> None:
        """Fallback sources do not disturb the order; without a selection all planned clocks are taken."""
        plan = self.make_ring(self.make_domain(), names=("Z", "Y", "X", "W"))
        self.assertEqual(activate(plan.domain, self.user), plan.clocks)
        self.assertEqual(self.statuses(plan), ["active"] * 4)

    def test_rest(self) -> None:
        """The REST action names the clocks, and each change is logged once with the state before."""
        plan = self.make_chain(self.make_domain(), names=("GM", "BC"), roles=("t-gm", "t-bc"))
        response = self.rest("activate", plan.domain, {"clocks": [clock.pk for clock in plan.clocks]})
        self.assertEqual(response.status_code, 200, response.content)
        gm, bc = plan.clocks
        self.assertEqual(
            response.json(),
            {"activated": [{"id": gm.pk, "display": "GM (Domain)"}, {"id": bc.pk, "display": "BC (Domain)"}]},
        )
        changes = self.changes(ClockNode)
        self.assertEqual([change.changed_object_id for change in changes], [gm.pk, bc.pk])
        for change in changes:
            self.assertEqual(change.action, ObjectChangeActionChoices.ACTION_UPDATE)
            self.assertEqual(change.user, self.user)
            self.assertEqual(change.prechange_data["status"], "planned")
            self.assertEqual(change.postchange_data["status"], "active")
            changed = {key for key, value in change.postchange_data.items() if change.prechange_data[key] != value}
            self.assertEqual(changed - {"last_updated"}, {"status"})

    def test_other_statuses_unchanged(self) -> None:
        """Active and decommissioning clocks of the domain, and other domains, are left alone."""
        plan = self.make_chain(self.make_domain())
        gm, one, two, last = plan.clocks
        self.activate(gm)
        leaving = self.make_clock(
            plan.domain, "Old", RoleChoices.T_BC, status=ClockStatusChoices.DECOMMISSIONING, performance_class="B"
        )
        other = self.make_chain(self.make_domain("Other"), names=("G2", "B2"), roles=("t-gm", "t-bc"))
        untouched = ClockNode.objects.filter(pk__in=[gm.pk, leaving.pk, *(c.pk for c in other.clocks)]).order_by("pk")
        before = list(untouched.values())
        self.assertEqual(activate(plan.domain, self.user), [one, two, last])
        self.assertEqual(list(untouched.values()), before)
        self.assertEqual(self.statuses(plan), ["active"] * 4)

    def test_chosen_only(self) -> None:
        """A planned clock that is not chosen stays planned; an ID given twice counts once."""
        plan = self.make_chain(self.make_domain())
        gm, one, two, last = plan.clocks
        self.assertEqual(activate(plan.domain, self.user, [one.pk, gm.pk, one.pk]), [gm, one])
        self.assertEqual(self.statuses(plan), ["active", "active", "planned", "planned"])
        self.assertEqual(activate(plan.domain, self.user, [two.pk]), [two])
        self.assertEqual(self.statuses(plan), ["active", "active", "active", "planned"])

    def test_rest_without_clocks_takes_all(self) -> None:
        """Without the key, with an empty object or without a body, all planned clocks are activated."""
        bodies: tuple[Any, ...] = (None, {})
        for number, data in enumerate(bodies):
            with self.subTest(data=data):
                names = (f"GM{number}", f"BC{number}")
                plan = self.make_chain(self.make_domain(f"D{number}"), names=names, roles=("t-gm", "t-bc"))
                response = self.rest("activate", plan.domain, data)
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual([row["id"] for row in response.json()["activated"]], [c.pk for c in plan.clocks])
                self.assertEqual(self.statuses(plan), ["active", "active"])

    def test_rest_with_clocks(self) -> None:
        """With the key only the clocks in the list are activated."""
        plan = self.make_chain(self.make_domain())
        response = self.rest("activate", plan.domain, {"clocks": [plan.gm.pk]})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json(), {"activated": [{"id": plan.gm.pk, "display": "GM (Domain)"}]})
        self.assertEqual(self.statuses(plan), ["active", "planned", "planned", "planned"])

    def test_rest_malformed_choice_refused(self) -> None:
        """A choice that cannot be understood is refused and does not count as no choice."""
        plan = self.make_chain(self.make_domain())
        pk = plan.gm.pk
        before = self.rows()
        for data in (
            {"clocks": None},
            {"clocks": pk},
            {"clocks": ["GM"]},
            {"clocks": [True]},
            {"clocks": [[pk]]},
            {"clock": [pk]},
            {"clocks": [pk], "status": "active"},
            [pk],
            [],
            "null",
            "{",
        ):
            with self.subTest(data=data):
                response = self.rest("activate", plan.domain, data)
                self.assertEqual(response.status_code, 400, response.content)
                body = response.json()
                self.assertEqual(body["failures"], [])
                if data != "{":
                    self.assertEqual(
                        body["detail"], 'The request can only have the key "clocks" with a list of clock IDs.'
                    )
                self.assertEqual(self.rows(), before)

    def test_all_or_nothing_lists_all(self) -> None:
        """When clocks fail, all of them are listed with every reason, and the good ones are not activated either."""
        domain = self.make_domain()
        plan = self.make_chain(domain, reference=None)
        gm, one, two, last = plan.clocks
        ClockNode.objects.filter(pk=gm.pk).update(clock_accuracy=None)
        alone = self.make_clock(domain, "Alone", RoleChoices.T_BC)
        good = self.make_clock(
            domain, "Good", RoleChoices.T_GM, primary_reference="prtc-a", **self.master_values("t-gm", "prtc-a")
        )
        chosen = [good.pk, last.pk, alone.pk, gm.pk, two.pk, one.pk]
        gm_reasons = "An active T-GM needs a primary reference. An active T-GM needs a value for clock accuracy."
        expected = [
            (last.pk, "TSC (Domain)", INACTIVE_UPSTREAM),
            (alone.pk, "Alone (Domain)", NO_SOURCE),
            (gm.pk, "GM (Domain)", gm_reasons),
            (two.pk, "BC2 (Domain)", INACTIVE_UPSTREAM),
            (one.pk, "BC1 (Domain)", INACTIVE_UPSTREAM),
        ]
        self.assert_refused(lambda: activate(domain, self.user, chosen), self.not_activated(5), expected)
        found = activation_failures(domain, self.user, chosen)
        self.assertEqual([(row.id, row.display, row.reason) for row in found], expected)
        self.assertEqual(activate(domain, self.user, [good.pk]), [good])

    def test_upstream_not_chosen(self) -> None:
        """A clock whose upstream is planned and not chosen fails, and so does every chosen clock below it."""
        plan = self.make_chain(self.make_domain())
        gm, one, two, last = plan.clocks
        self.assert_refused(
            lambda: activate(plan.domain, self.user, [gm.pk, two.pk, last.pk]),
            self.not_activated(2),
            [(two.pk, "BC2 (Domain)", INACTIVE_UPSTREAM), (last.pk, "TSC (Domain)", INACTIVE_UPSTREAM)],
        )
        self.assert_refused(
            lambda: activate(plan.domain, self.user, [one.pk]),
            self.not_activated(1),
            [(one.pk, "BC1 (Domain)", INACTIVE_UPSTREAM)],
        )
        self.assertEqual(activation_failures(plan.domain, self.user, [gm.pk, one.pk, two.pk, last.pk]), [])

    def refuse_id(self, domain: TimingDomain, good: ClockNode, pk: int, display: str) -> None:
        """Assert that an ID is refused beside a clock that could be activated, by the function and by REST."""
        self.assert_refused(
            lambda: activate(domain, self.user, [good.pk, pk]), self.not_activated(1), [(pk, display, NOT_PLANNED)]
        )
        before = self.rows()
        response = self.rest("activate", domain, {"clocks": [good.pk, pk]})
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(response.json()["failures"], [{"id": pk, "display": display, "reason": NOT_PLANNED}])
        self.assertEqual(self.rows(), before)

    def test_foreign_domain_refused(self) -> None:
        """A planned clock of another domain is refused."""
        plan = self.make_chain(self.make_domain())
        other = self.make_chain(self.make_domain("Other"), names=("G2", "B2"), roles=("t-gm", "t-bc"))
        self.refuse_id(plan.domain, plan.gm, other.gm.pk, "G2 (Other)")

    def test_already_active_refused(self) -> None:
        """A clock that is active already is refused."""
        plan = self.make_chain(self.make_domain())
        self.activate(plan.gm)
        self.refuse_id(plan.domain, plan.clocks[1], plan.gm.pk, "GM (Domain)")

    def test_decommissioning_refused(self) -> None:
        """A decommissioning clock is refused."""
        plan = self.make_chain(self.make_domain())
        old = self.make_clock(plan.domain, "Old", RoleChoices.T_BC, status=ClockStatusChoices.DECOMMISSIONING)
        self.refuse_id(plan.domain, plan.gm, old.pk, "Old (Domain)")

    def test_unknown_id_refused(self) -> None:
        """An ID that no clock has is refused, also one the database could not store."""
        plan = self.make_chain(self.make_domain())
        for pk in (0, -1, 2**31, 2**63 - 1, 2**63, 10**30):
            with self.subTest(pk=pk):
                self.refuse_id(plan.domain, plan.gm, pk, "")

    def test_empty_selection_refused(self) -> None:
        """An empty list is refused, and so is a domain without planned clocks."""
        plan = self.make_chain(self.make_domain())
        self.assert_refused(lambda: activate(plan.domain, self.user, []), "No clock has been chosen.", [])
        response = self.rest("activate", plan.domain, {"clocks": []})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"detail": "No clock has been chosen.", "failures": []})
        self.activate(*plan.clocks)
        self.assert_refused(lambda: activate(plan.domain, self.user), "The domain has no planned clocks.", [])
        response = self.rest("activate", self.make_domain("Empty"))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"detail": "The domain has no planned clocks.", "failures": []})

    def test_hidden_id_refused_like_unknown(self) -> None:
        """A clock the user may not view gives the same answer as an ID that does not exist."""
        plan = self.make_chain(self.make_domain())
        user = self.make_user("limited", "netbox_timing.view_timingdomain", "netbox_timing.change_clocknode")
        self.grant(user, "netbox_timing.view_clocknode", {"device__name": "GM"})
        hidden = plan.clocks[1].pk
        for pk in (hidden, 987654321):
            self.assert_refused(
                lambda pk=pk: activate(plan.domain, user, [plan.gm.pk, pk]),
                self.not_activated(1),
                [(pk, "", NOT_PLANNED)],
            )
        self.assertEqual(activate(plan.domain, user, [plan.gm.pk]), [plan.gm])

    @override_settings(CUSTOM_VALIDATORS={"netbox_timing.clocknode": [{"description": {"required": True}}]})
    def test_validator_of_the_administrator(self) -> None:
        """A validator set for clocks is judged as on every other write, and one failure stops all clocks."""
        plan = self.make_chain_without_validators()
        gm, one, *_rest = plan.clocks
        ClockNode.objects.filter(pk=gm.pk).update(description="Roof")
        with self.assertRaises(ActionRefused) as caught:
            activate(plan.domain, self.user, [gm.pk, one.pk])
        (failure,) = caught.exception.failures
        self.assertEqual((failure.id, failure.display), (one.pk, "BC1 (Domain)"))
        self.assertIn("This field must not be empty", failure.reason)
        self.assertEqual(self.statuses(plan), ["planned"] * 4)
        self.assertEqual(activate(plan.domain, self.user, [gm.pk]), [gm])

    def make_chain_without_validators(self) -> Plan:
        """Create a chain while no custom validator is set."""
        with override_settings(CUSTOM_VALIDATORS={}):
            return self.make_chain(self.make_domain())

    def test_change_permission_judged_after_the_change(self) -> None:
        """A permission to change planned clocks only does not cover a clock that becomes active."""
        plan = self.make_chain(self.make_domain())
        user = self.make_user("limited", "netbox_timing.view_clocknode")
        self.grant(user, "netbox_timing.change_clocknode", {"status": "planned"})
        cleared: list[object] = []

        def note(**kwargs: Any) -> None:
            """Note that the queued events are dropped."""
            cleared.append(kwargs)

        clear_events.connect(note)
        self.addCleanup(clear_events.disconnect, note)
        before = self.rows()
        with self.assertRaises(PermissionDenied):
            activate(plan.domain, user)
        self.assertEqual(self.rows(), before)
        self.assertEqual(len(cleared), 1)
        self.grant(user, "netbox_timing.change_clocknode", {"status": "active"})
        self.assertEqual(activate(plan.domain, user), plan.clocks)
        self.assertEqual(len(cleared), 1)

    def test_missing_permission_comes_before_the_reasons(self) -> None:
        """A clock the user may not change is a missing permission, also when it could not be activated anyway."""
        plan = self.make_chain(self.make_domain())
        user = self.make_user("limited", "netbox_timing.view_clocknode")
        self.grant(user, "netbox_timing.change_clocknode", {"device__name": "GM"})
        with self.assertRaises(PermissionDenied):
            activate(plan.domain, user, [plan.clocks[2].pk])
        self.assertEqual(self.statuses(plan), ["planned"] * 4)

    def test_view_permission_needed(self) -> None:
        """A user who may view no clock at all is refused for that, and not told that an ID is unknown."""
        plan = self.make_chain(self.make_domain())
        user = self.make_user("limited", "netbox_timing.change_clocknode")
        with self.assertRaises(PermissionDenied):
            activate(plan.domain, user, [plan.gm.pk])
        self.assertEqual(self.statuses(plan), ["planned"] * 4)

    def test_judging_needs_no_query_per_clock(self) -> None:
        """The failures of three and of eight clocks are found with the same number of queries."""
        counts = []
        for number in (3, 8):
            names = tuple(f"{number}-{at}" for at in range(number))
            roles = (RoleChoices.T_GM, *[RoleChoices.T_BC] * (number - 1))
            plan = self.make_chain(self.make_domain(str(number)), names=names, roles=roles, reference=None)
            chosen = [clock.pk for clock in plan.clocks]
            with CaptureQueriesContext(connection) as queries:
                self.assertEqual(len(activation_failures(plan.domain, self.user, chosen)), number)
            counts.append(len(queries))
        self.assertEqual(counts[0], counts[1])


class MakePrimaryTest(ActionCase):
    """A source moves to rank 1, and the sources that had a lower rank follow."""

    def make_plan(self, *ranks: int, active: bool = False) -> Plan:
        """Create a grandmaster GM and a boundary clock BC that has one source from it for each rank."""
        domain = self.make_domain()
        values = self.master_values(RoleChoices.T_GM, PrimaryReferenceChoices.PRTC_A)
        gm = self.make_clock(domain, "GM", RoleChoices.T_GM, primary_reference="prtc-a", **values)
        bc = self.make_clock(domain, "BC", RoleChoices.T_BC)
        plan = Plan(domain, [gm, bc])
        for rank in ranks:
            plan.sources[2, rank] = self.make_source(
                self.make_port(bc, f"up{rank}"), self.make_port(gm, f"down{rank}"), rank=rank
            )
        if active:
            self.activate(gm, bc)
        return plan

    @staticmethod
    def ranks(plan: Plan) -> list[int]:
        """Return the stored ranks of the sources of BC in the order in which they were created."""
        stored = dict(TimingSource.objects.values_list("pk", "rank"))
        return [stored[source.pk] for source in plan.sources.values()]

    def test_rank_shift(self) -> None:
        """Of the ranks 1, 2, 3 and 5, making 3 primary gives 2, 3, 1 and 5; other clocks keep their ranks."""
        plan = self.make_plan(1, 2, 3, 5)
        other = self.make_ring(self.make_domain("Ring"), names=("G", "A", "B", "C"))
        others = TimingSource.objects.filter(clock__domain=other.domain).order_by("pk")
        before = list(others.values())
        unchanged = TimingSource.objects.filter(pk=plan.sources[2, 5].pk)
        fifth = unchanged.values().get()
        changed = make_primary(plan.sources[2, 3], self.user)
        self.assertEqual(changed, [plan.sources[2, 3], plan.sources[2, 1], plan.sources[2, 2]])
        self.assertEqual([source.rank for source in changed], [1, 2, 3])
        self.assertEqual(self.ranks(plan), [2, 3, 1, 5])
        self.assertEqual(unchanged.values().get(), fifth)
        self.assertEqual(list(others.values()), before)

    def test_already_primary(self) -> None:
        """A source with rank 1 is left as it is, and the action succeeds without a change log entry."""
        plan = self.make_plan(1, 2)
        before = self.rows()
        self.assertEqual(make_primary(plan.sources[2, 1], self.user), [])
        response = self.rest("make-primary", plan.sources[2, 1])
        self.assertEqual((response.status_code, response.json()), (200, {"changed": []}))
        self.assertEqual(self.rows(), before)

    def test_no_rank_1(self) -> None:
        """On a clock without a rank 1 source the chosen source gets rank 1."""
        plan = self.make_plan(4)
        self.assertEqual(make_primary(plan.sources[2, 4], self.user), [plan.sources[2, 4]])
        self.assertEqual(self.ranks(plan), [1])

    def test_no_rank_1_shifts_lower(self) -> None:
        """Of the ranks 2 and 3, making 3 primary gives 3 and 1; making 2 primary would leave 3 alone."""
        plan = self.make_plan(2, 3)
        make_primary(plan.sources[2, 3], self.user)
        self.assertEqual(self.ranks(plan), [3, 1])
        TimingSource.objects.filter(pk=plan.sources[2, 3].pk).update(rank=4)
        make_primary(plan.sources[2, 2], self.user)
        self.assertEqual(self.ranks(plan), [1, 4])

    def test_rest(self) -> None:
        """The REST action names each changed source with its new rank and logs each change with the state before."""
        plan = self.make_plan(1, 2, 3, active=True)
        ObjectChange.objects.all().delete()
        response = self.rest("make-primary", plan.sources[2, 2])
        self.assertEqual(response.status_code, 200, response.content)
        first, second = plan.sources[2, 1], plan.sources[2, 2]
        self.assertEqual(
            response.json(),
            {
                "changed": [
                    {"id": second.pk, "display": "BC (Domain) rank 1", "rank": 1},
                    {"id": first.pk, "display": "BC (Domain) rank 2", "rank": 2},
                ]
            },
        )
        self.assertEqual(self.ranks(plan), [2, 1, 3])
        found = {
            change.changed_object_id: (change.action, change.prechange_data["rank"], change.postchange_data["rank"])
            for change in self.changes(TimingSource)
        }
        self.assertEqual(found, {first.pk: ("update", 1, 2), second.pk: ("update", 2, 1)})
        self.assertEqual(ObjectChange.objects.count(), 2)

    def test_refused_loop(self) -> None:
        """A source that would close a loop at rank 1 is refused with status 400."""
        plan = self.make_ring(self.make_domain())
        source = plan.sources[2, 2]
        failures = [(source.pk, "A (Domain) rank 2", LOOP)]
        self.assert_refused(lambda: make_primary(source, self.user), NOT_PRIMARY, failures)
        before = self.rows()
        response = self.rest("make-primary", source)
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(
            response.json(),
            {
                "detail": NOT_PRIMARY,
                "failures": [{"id": source.pk, "display": "A (Domain) rank 2", "reason": LOOP}],
            },
        )
        self.assertEqual(self.rows(), before)

    def test_refused_inactive_upstream(self) -> None:
        """An active clock cannot get a planned upstream at rank 1; a planned clock can."""
        plan = self.make_plan(1, active=True)
        bc = plan.clocks[1]
        spare = self.make_clock(plan.domain, "Spare", RoleChoices.T_BC)
        source = self.make_source(self.make_port(bc, "spare"), self.make_port(spare, "down"), rank=2)
        self.assert_refused(
            lambda: make_primary(source, self.user),
            NOT_PRIMARY,
            [(source.pk, "BC (Domain) rank 2", INACTIVE_UPSTREAM)],
        )
        bc.status = ClockStatusChoices.PLANNED
        self.store(bc)
        self.assertEqual(make_primary(source, self.user), [source, plan.sources[2, 1]])

    def test_judged_by_end_result(self) -> None:
        """The ranks of an active clock are exchanged, though it has no or two primary sources on the way."""
        plan = self.make_plan(1, 2, active=True)
        for key, ranks in (((2, 2), [2, 1]), ((2, 1), [1, 2])):
            make_primary(plan.sources[key], self.user)
            self.assertEqual(self.ranks(plan), ranks)
        self.assertEqual(ClockNode.objects.get(pk=plan.clocks[1].pk).status, "active")

    def test_new_primary_replaces_a_loop_free_one(self) -> None:
        """The present rank 1 source does not count when the new one is judged for a loop."""
        plan = self.make_ring(self.make_domain())
        last = plan.sources[4, 2]
        self.assertEqual(make_primary(last, self.user), [last, plan.sources[4, 1]])
        # Now C follows the grandmaster, so B can follow C, which it could not before.
        self.assertEqual(make_primary(plan.sources[3, 2], self.user), [plan.sources[3, 2], plan.sources[3, 1]])

    def test_deleted_source(self) -> None:
        """A source that was deleted after it had been read is refused and does not come back."""
        plan = self.make_plan(1, 2)
        source = TimingSource.objects.get(pk=plan.sources[2, 2].pk)
        plan.sources[2, 2].delete()
        self.assert_refused(lambda: make_primary(source, self.user), "The source no longer exists.", [])

    def test_hidden_source_changed_but_not_named(self) -> None:
        """A source the user may change but not view follows, and the answer leaves it out."""
        plan = self.make_plan(1, 2)
        user = self.make_user("limited", "netbox_timing.change_timingsource")
        self.grant(user, "netbox_timing.view_timingsource", {"pk": plan.sources[2, 2].pk})
        self.client.force_login(user)
        response = self.rest("make-primary", plan.sources[2, 2])
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual([row["id"] for row in response.json()["changed"]], [plan.sources[2, 2].pk])
        self.assertEqual(self.ranks(plan), [2, 1])

    def test_change_permission_judged_after_the_change(self) -> None:
        """A permission limited to the present ranks does not cover the new ones."""
        plan = self.make_plan(1, 2)
        first, second = plan.sources[2, 1], plan.sources[2, 2]
        user = self.make_user("limited", "netbox_timing.view_timingsource")
        self.grant(user, "netbox_timing.change_timingsource", [{"pk": first.pk, "rank": 1}, {"pk": second.pk}])
        with self.assertRaises(PermissionDenied):
            make_primary(second, user)
        self.assertEqual(self.ranks(plan), [1, 2])
        self.grant(user, "netbox_timing.change_timingsource", {"pk": first.pk, "rank": 2})
        self.assertEqual([row.pk for row in make_primary(second, user)], [second.pk, first.pk])

    def test_failure_of_a_hidden_source(self) -> None:
        """When a hidden source cannot take its new rank, the refusal is given for the chosen source."""
        plan = self.make_plan(1, 2)
        first, second = plan.sources[2, 1], plan.sources[2, 2]
        TimingSource.objects.filter(pk=second.pk).update(link_time_error_ns=5)
        user = self.make_user("limited", "netbox_timing.change_timingsource")
        self.grant(user, "netbox_timing.view_timingsource", {"pk": second.pk})
        validators = {"netbox_timing.timingsource": [{"link_time_error_ns": {"min": 1}}]}
        TimingSource.objects.filter(pk=first.pk).update(link_time_error_ns=0)
        before = self.rows()
        for asker, named in ((user, (second.pk, "BC (Domain) rank 2")), (self.user, (first.pk, "BC (Domain) rank 1"))):
            with (
                self.subTest(user=asker.username),
                override_settings(CUSTOM_VALIDATORS=validators),
                self.assertRaises(ActionRefused) as caught,
            ):
                make_primary(second, asker)
            (failure,) = caught.exception.failures
            self.assertEqual((failure.id, failure.display), named)
            self.assertEqual(self.rows(), before)


class SharedTest(ActionCase):
    """What both actions rest on."""

    def test_domain_is_locked_first(self) -> None:
        """Both actions lock the domain before they read or lock a row that they judge or change."""
        plan = self.make_ring(self.make_domain())
        calls: dict[str, Any] = {
            "activate": lambda: activate(plan.domain, self.user),
            "make_primary": lambda: make_primary(plan.sources[4, 2], self.user),
        }
        for name, call in calls.items():
            with self.subTest(action=name):
                with CaptureQueriesContext(connection) as queries:
                    call()
                statements = [query["sql"] for query in queries if 'FROM "netbox_timing' in query["sql"]]
                locks = [at for at, statement in enumerate(statements) if "FOR NO KEY UPDATE" in statement]
                self.assertIn('FROM "netbox_timing_timingdomain"', statements[locks[0]])
                # Before the lock only the ID of the domain is read.
                for statement in statements[: locks[0]]:
                    self.assertRegex(
                        statement, r'^SELECT "netbox_timing_\w+"\."(domain_id|id)" AS|^SELECT "[^,]*" FROM'
                    )

    def test_refused_lock(self) -> None:
        """An action whose lock is refused is refused with that message, which the page and REST show."""
        plan = self.make_chain(self.make_domain())
        source = plan.sources[2, 1]
        pages = {"activate": plan.domain, "make_primary": source}
        with patch("netbox_timing.locking._stored_domains", side_effect=AbortRequest("Please try again.")):
            for call in (lambda: activate(plan.domain, self.user), lambda: make_primary(source, self.user)):
                self.assert_refused(call, "Please try again.", [])
            for name, row in pages.items():
                response = self.rest(name.replace("_", "-"), row)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), {"detail": "Please try again.", "failures": []})

    def test_viewable(self) -> None:
        """Only the rows the user may view are returned, in the given order."""
        plan = self.make_chain(self.make_domain())
        user = self.make_user("limited")
        self.grant(user, "netbox_timing.view_clocknode", {"device__name__in": ["TSC", "GM"]})
        gm, one, two, last = plan.clocks
        self.assertEqual(viewable([last, two, one, gm], user), [last, gm])
        self.assertEqual(viewable([], user), [])
        self.assertEqual(TimingPort.objects.count(), 6)


class ActionConcurrencyTest(TwoConnectionsMixin, TimingObjectsMixin, TransactionTestCase):
    """Requests on two connections end within the time limit, with a valid plan and an answer that explains itself."""

    def setUp(self) -> None:
        """Create the user who sends every request."""
        self.user = User.objects.create_superuser(username="planner")

    def make_plan(self, active: bool = False, sources: int = 3) -> Plan:
        """Create a domain with a grandmaster and a clock that has this many sources from it."""
        domain = self.make_domain(f"Domain {TimingDomain.objects.count()}")
        values = self.master_values(RoleChoices.T_GM, PrimaryReferenceChoices.PRTC_A)
        gm = self.make_clock(domain, f"GM of {domain}", RoleChoices.T_GM, primary_reference="prtc-a", **values)
        bc = self.make_clock(domain, f"BC of {domain}", RoleChoices.T_BC)
        plan = Plan(domain, [gm, bc])
        for rank in range(1, sources + 1):
            ports = self.make_port(bc, f"up{rank}"), self.make_port(gm, f"down{rank}")
            plan.sources[2, rank] = self.make_source(*ports, rank=rank)
        if active:
            self.activate(gm, bc)
        return plan

    def request(self, method: str, row: Model, data: Any = None, name: str = "detail") -> Request:
        """Return a REST request for a row, or for an action on it."""
        url = reverse(f"plugins-api:netbox_timing-api:{row._meta.model_name}-{name}", args=[row.pk])
        return Request(self.user, method, url, data)

    def assert_valid(self, plan: Plan) -> None:
        """Assert that every stored row of the plan still passes all rules."""
        clocks = ClockNode.objects.filter(domain=plan.domain)
        for rows in (
            clocks,
            TimingPort.objects.filter(clock__in=clocks),
            TimingSource.objects.filter(clock__in=clocks),
        ):
            for row in rows:
                row.full_clean()

    def ranks(self, plan: Plan) -> list[int]:
        """Return the stored ranks of the sources in the order in which they were created."""
        stored = dict(TimingSource.objects.values_list("pk", "rank"))
        return [stored[source.pk] for source in plan.sources.values()]

    def run_every_way(self, make: Any, judge: Any) -> None:
        """Run two requests one behind the other in both orders, and started together, each on a plan of its own.

        ``make`` returns a plan and its two requests; ``judge`` is called with them afterwards.
        """
        for way in ("first", "second", "together"):
            with self.subTest(way=way):
                plan, one, two = make()
                if way == "first":
                    self.assertIsNone(self.run_behind(one, two))
                elif way == "second":
                    self.assertIsNone(self.run_behind(two, one))
                else:
                    self.assertEqual(self.run_together(one, two), [None, None])
                judge(plan, one, two, way)
                self.assert_valid(plan)

    def test_activate_and_delete_the_source(self) -> None:
        """Either the clocks are active and keep the source, or it is gone and they stay planned."""

        def make() -> tuple[Plan, Request, Request]:
            """Return a planned plan in which the clock has one source."""
            plan = self.make_plan(sources=1)
            source = plan.sources[2, 1]
            return plan, self.request("post", plan.domain, name="activate"), self.request("delete", source)

        def judge(plan: Plan, activation: Request, deletion: Request, way: str) -> None:
            """Compare the two answers with what is stored."""
            kept = TimingSource.objects.filter(clock__domain=plan.domain).exists()
            statuses = set(ClockNode.objects.filter(domain=plan.domain).values_list("status", flat=True))
            if way != "together":
                self.assertEqual(kept, way == "first")
            if kept:
                self.assertEqual((activation.status, deletion.status, statuses), (200, 400, {"active"}))
                self.assertIn("The rank 1 source of an active clock", deletion.body)
            else:
                self.assertEqual((activation.status, deletion.status, statuses), (400, 204, {"planned"}))
                self.assertIn(NO_SOURCE, activation.body)

        self.run_every_way(make, judge)

    def test_make_primary_twice(self) -> None:
        """Two sources of a clock are made primary one after the other; the later one has rank 1."""

        def make() -> tuple[Plan, Request, Request]:
            """Return an active plan and the requests for its second and third source."""
            plan = self.make_plan(active=True)
            one, two = (self.request("post", plan.sources[2, rank], name="make-primary") for rank in (2, 3))
            return plan, one, two

        def judge(plan: Plan, one: Request, two: Request, way: str) -> None:
            """Both requests succeed; the ranks are those of one order or the other."""
            self.assertEqual((one.status, two.status), (200, 200), (one.body, two.body))
            ends = {"first": [[3, 2, 1]], "second": [[3, 1, 2]], "together": [[3, 2, 1], [3, 1, 2]]}
            self.assertIn(self.ranks(plan), ends[way])

        self.run_every_way(make, judge)

    def test_make_primary_and_change_a_source(self) -> None:
        """A rank that a request changes and the ranks that Make primary shifts do not overwrite each other."""

        def make() -> tuple[Plan, Request, Request]:
            """Return an active plan; the third source is made primary, the second one gets rank 9."""
            plan = self.make_plan(active=True)
            change = self.request("patch", plan.sources[2, 2], {"rank": 9})
            return plan, self.request("post", plan.sources[2, 3], name="make-primary"), change

        def judge(plan: Plan, one: Request, two: Request, way: str) -> None:
            """Both requests succeed, and the result is the same in every order."""
            self.assertEqual((one.status, two.status), (200, 200), (one.body, two.body))
            self.assertEqual(self.ranks(plan), [2, 9, 1])

        self.run_every_way(make, judge)

    def test_change_and_delete_a_port(self) -> None:
        """A port is changed and then deleted, or it is deleted and the change does not find it."""

        def make() -> tuple[Plan, Request, Request]:
            """Return a planned plan and the requests for the receiving port of the third source."""
            plan = self.make_plan()
            port = plan.sources[2, 3].port
            return plan, self.request("patch", port, {"local_priority": 7}), self.request("delete", port)

        def judge(plan: Plan, change: Request, deletion: Request, way: str) -> None:
            """Find the port gone with its source; only the change can come too late."""
            self.assertEqual(deletion.status, 204, deletion.body)
            allowed = {"first": [200], "second": [404], "together": [200, 404]}
            self.assertIn(change.status, allowed[way], change.body)
            self.assertFalse(TimingPort.objects.filter(pk=plan.sources[2, 3].port_id).exists())
            self.assertEqual(TimingSource.objects.filter(clock__domain=plan.domain).count(), 2)

        self.run_every_way(make, judge)

    def test_delete_a_domain_that_gets_a_clock(self) -> None:
        """A REST deletion of a domain sees the clock that was stored while it waited, and is refused for it."""
        for bulk in (False, True):
            with self.subTest(bulk=bulk):
                domain = self.make_domain(f"Empty {bulk}")
                clock = ClockNode(domain=domain, device=self.make_device(f"New {bulk}"), role=RoleChoices.T_BC)
                deletion = self.request("delete", domain)
                if bulk:
                    url = reverse("plugins-api:netbox_timing-api:timingdomain-list")
                    deletion = Request(self.user, "delete", url, [{"id": domain.pk}])
                self.assertIsNone(self.run_behind(clock.save, deletion))
                self.assertEqual(deletion.status, 409, deletion.body)
                self.assertTrue(ClockNode.objects.filter(domain=domain).exists())

    def test_every_way_in_locks_the_domain_first(self) -> None:
        """A request that waits for the domain holds no row yet, whichever page or REST call it is."""
        values: dict[type[Model], dict[str, Any]] = {
            ClockNode: {"description": "Later"},
            TimingPort: {"local_priority": 7},
            TimingSource: {"rank": 8},
        }
        changes = ("patch", "bulk patch", "edit page", "bulk edit page", "import page")
        deletions = ("delete", "delete a version", "bulk delete", "delete page", "bulk delete page")
        for way in changes + deletions:
            source = self.make_plan(sources=1).sources[2, 1]
            # In this order a deletion takes no row away that is still needed.
            for row in (source, source.port, source.clock):
                model = type(row)
                change = values[model]
                with self.subTest(way=way, model=model.__name__):
                    before = model.objects.filter(pk=row.pk)
                    request = request_for(self.user, way, model.objects.get(pk=row.pk), change)
                    with transaction.atomic():
                        lock_plan(row)
                        other = OtherConnection(request)
                        self.assertTrue(other.is_held_up(), request.body)
                        model.objects.select_for_update(nowait=True).get(pk=row.pk)
                    self.assertIsNone(other.outcome())
                    self.assertIn(request.status, (302,) if way.endswith("page") else (200, 204), request.body)
                    self.assertEqual(list(before.values(*change)), [change] if way in changes else [])
