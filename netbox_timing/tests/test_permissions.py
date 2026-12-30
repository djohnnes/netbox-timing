"""Who may open which page, use which request and start which action, and that hidden rows stay hidden."""

import json
import re
from typing import Any, ClassVar

from django.core.exceptions import PermissionDenied
from django.db import connection
from django.db.models import Model
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from tenancy.models import Tenant
from users.constants import TOKEN_PREFIX
from users.models import Token, User

from netbox_timing import actions
from netbox_timing.choices import RoleChoices
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.tests.pages import without_token
from netbox_timing.tests.rest import MODELS, ActionCase, RestCase

KINDS = ("view", "add", "change", "delete")
HIDDEN_CHAIN = "Part of the chain is not visible to you"
# The pages say in words that rows are hidden.
HIDDEN_NOTE = re.compile(r"not visible to you|may not view|not allowed to view|do not have (the )?permission to view")


class ModelPermissionCase(RestCase):
    """The pages and requests of one model, and the permission each of them needs."""

    model: ClassVar[type[Model]]
    # A field path from the model to the name of a device or of the domain, for limited permissions.
    name_path: ClassVar[str]
    pages: ClassVar[dict[str, str]] = {}

    @classmethod
    def setUpTestData(cls) -> None:
        """Create two plans; the row that is judged is ``mine``, and ``theirs`` is the same row of the other plan."""
        super().setUpTestData()
        plans = [
            cls.make_chain(cls.make_domain(name), names=(f"{name}-GM", f"{name}-BC"), roles=("t-gm", "t-bc"))
            for name in ("Mine", "Theirs")
        ]
        cls.mine, cls.theirs = (cls.pick(plan) for plan in plans)

    @classmethod
    def pick(cls, plan: Any) -> Any:
        """Return the row of a plan that the tests are about."""
        raise NotImplementedError

    def page(self, name: str, *args: int) -> str:
        """Return the path of a page of the model."""
        return reverse(f"plugins:netbox_timing:{self.model._meta.model_name}_{name}", args=args)

    def reads(self, pk: int) -> list[tuple[str, str]]:
        """Return the permission and path of every page and request that only reads a row or offers a form."""
        api = self.list_url(self.model)
        single = [(kind, self.page(name, pk)) for name, kind in self.pages.items()]
        return [
            ("view", self.page("list")),
            ("view", self.mine.get_absolute_url().replace(str(self.mine.pk), str(pk))),
            ("view", self.page("changelog", pk)),
            ("add", self.page("add")),
            ("add", self.page("bulk_import")),
            ("change", self.page("edit", pk)),
            ("delete", self.page("delete", pk)),
            *single,
            ("view", api),
            ("view", f"{api}{pk}/"),
        ]

    def user_with(self, *kinds: str, constraints: Any = None) -> User:
        """Create and log in a user who has these permissions for the model."""
        user = self.make_user(f"user {User.objects.count()}")
        for kind in kinds:
            self.grant(user, f"netbox_timing.{kind}_{self.model._meta.model_name}", constraints)
        self.client.force_login(user)
        return user

    def check_denied(self) -> None:
        """Assert that nothing opens and nothing is deleted with only the three other permissions."""
        before = self.rows()
        for kind, url in self.reads(self.mine.pk):
            with self.subTest(without=kind, url=url):
                self.user_with(*(other for other in KINDS if other != kind))
                # NetBox answers a change log like a row that does not exist.
                status = 404 if url.endswith("/changelog/") else 403
                self.assertEqual(self.client.get(url).status_code, status)
        self.user_with("view", "add", "change")
        for url, data in self.deletions():
            self.assertEqual(self.client.post(url, data).status_code, 403, url)
        self.ok("delete", self.detail_url(self.mine), status=403)
        self.user_with("view", "add", "delete")
        self.assertEqual(self.client.post(self.page("bulk_edit"), {"pk": [self.mine.pk]}).status_code, 403)
        self.ok("patch", self.detail_url(self.mine), {}, 403)
        self.user_with("view", "change", "delete")
        self.ok("post", self.list_url(self.model), {}, 403)
        self.assertEqual(self.rows(), before)

    def deletions(self) -> list[tuple[str, dict[str, Any]]]:
        """Return the paths and forms that delete the row."""
        return [
            (self.page("delete", self.mine.pk), {"confirm": True}),
            (self.page("bulk_delete"), {"pk": [self.mine.pk], "confirm": True, "_confirm": True}),
        ]

    def check_allowed(self) -> None:
        """Assert that each page and request works with its own permission alone."""
        for kind, url in self.reads(self.mine.pk):
            with self.subTest(only=kind, url=url):
                self.user_with(kind)
                self.assertEqual(self.client.get(url).status_code, 200)
        self.user_with("change")
        self.ok("patch", self.detail_url(self.mine), {"tags": []})
        self.user_with("add")
        # The request is let in and then refused for its missing fields.
        self.ok("post", self.list_url(self.model), {}, 400)

    def check_constraint(self) -> None:
        """Assert that a permission limited to one row opens this row alone, and does not survive leaving the limit."""
        constraints = {self.name_path: self.name_of(self.mine)}
        self.user_with(*KINDS, constraints=constraints)
        for kind, url in self.reads(self.theirs.pk):
            if f"/{self.theirs.pk}/" in url:
                with self.subTest(kind=kind, url=url):
                    self.assertEqual(self.client.get(url).status_code, 404)
                    mine = url.replace(f"/{self.theirs.pk}/", f"/{self.mine.pk}/")
                    self.assertEqual(self.client.get(mine).status_code, 200)
        page = self.client.get(self.page("list"))
        self.assertContains(page, self.mine.get_absolute_url())
        self.assertNotContains(page, self.theirs.get_absolute_url())
        listed = self.ok("get", self.list_url(self.model))["results"]
        self.assertIn(self.mine.pk, [row["id"] for row in listed])
        self.assertNotIn(self.theirs.pk, [row["id"] for row in listed])
        before = self.rows()
        for method in ("patch", "delete"):
            self.ok(method, self.detail_url(self.theirs), {}, 404)
        self.ok("delete", self.list_url(self.model), [{"id": self.theirs.pk}], 400)
        self.assertEqual(self.rows(), before)

    def name_of(self, row: Any) -> str:
        """Return the name that ``name_path`` leads to."""
        for part in self.name_path.split("__"):
            row = getattr(row, part)
        return str(row)


class TimingDomainPermissionTest(ModelPermissionCase):
    """The permissions of the timing domain."""

    model = TimingDomain
    name_path = "name"
    pages: ClassVar[dict[str, str]] = {"tree": "view", "failure": "view", "drift": "view"}

    @classmethod
    def pick(cls, plan: Any) -> Any:
        """Return a domain without clocks beside the plan, because NetBox offers no form to delete the others."""
        return cls.make_domain(f"{plan.domain} alone")

    def test_denied_without(self) -> None:
        """Without its permission a page or request is refused."""
        self.check_denied()

    def test_allowed_with(self) -> None:
        """With its permission alone a page or request works, and the domain is deleted."""
        self.check_allowed()
        self.user_with("delete")
        url, data = self.deletions()[0]
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertFalse(TimingDomain.objects.filter(pk=self.mine.pk).exists())

    def test_constraint(self) -> None:
        """A limited permission opens one domain; a new name outside the limit is refused."""
        self.check_constraint()
        before = self.rows()
        self.ok("patch", self.detail_url(self.mine), {"name": "Elsewhere"}, 403)
        self.assertEqual(self.rows(), before)


class ClockNodePermissionTest(ModelPermissionCase):
    """The permissions of the clock."""

    model = ClockNode
    name_path = "device__name"

    @classmethod
    def pick(cls, plan: Any) -> Any:
        """Return the clock at the far end."""
        return plan.clocks[1]

    def test_denied_without(self) -> None:
        """Without its permission a page or request is refused."""
        self.check_denied()

    def test_allowed_with(self) -> None:
        """With its permission alone a page or request works, and the clock is deleted."""
        self.check_allowed()
        self.user_with("delete")
        url, data = self.deletions()[0]
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertFalse(ClockNode.objects.filter(pk=self.mine.pk).exists())

    def test_constraint(self) -> None:
        """A limited permission opens one clock."""
        self.check_constraint()


class TimingPortPermissionTest(ModelPermissionCase):
    """The permissions of the timing port."""

    model = TimingPort
    name_path = "clock__device__name"

    @classmethod
    def pick(cls, plan: Any) -> Any:
        """Return the receiving port."""
        return plan.sources[2, 1].port

    def test_denied_without(self) -> None:
        """Without its permission a page or request is refused."""
        self.check_denied()

    def test_allowed_with(self) -> None:
        """With its permission alone a page or request works, and the port is deleted."""
        self.check_allowed()
        self.user_with("delete")
        url, data = self.deletions()[0]
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertFalse(TimingPort.objects.filter(pk=self.mine.pk).exists())

    def test_constraint(self) -> None:
        """A limited permission opens the ports of one clock."""
        self.check_constraint()


class TimingSourcePermissionTest(ModelPermissionCase):
    """The permissions of the timing source."""

    model = TimingSource
    name_path = "clock__device__name"
    pages: ClassVar[dict[str, str]] = {}

    @classmethod
    def pick(cls, plan: Any) -> Any:
        """Return the rank 1 source."""
        return plan.sources[2, 1]

    def test_denied_without(self) -> None:
        """Without its permission a page or request is refused."""
        self.check_denied()

    def test_allowed_with(self) -> None:
        """With its permission alone a page or request works, and the source is deleted."""
        self.check_allowed()
        self.user_with("delete")
        url, data = self.deletions()[0]
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertFalse(TimingSource.objects.filter(pk=self.mine.pk).exists())

    def test_constraint(self) -> None:
        """A limited permission opens the sources of one clock."""
        self.check_constraint()


class StartCase(ActionCase):
    """The four actions started on the page and over REST, on a plan in which each of them can succeed.

    ``Free`` follows ``GM`` and ``Low`` follows ``Free``; both are planned and can be activated.
    """

    ACTIONS = ("activate", "make-primary", "failure", "drift")

    @classmethod
    def setUpTestData(cls) -> None:
        """Give the free clock a source and a clock below it."""
        super().setUpTestData()
        cls.low = cls.make_clock(cls.domain, "Low", RoleChoices.T_BC)
        cls.make_source(cls.make_port(cls.free, "up"), cls.make_port(cls.gm, "free"))
        cls.make_source(cls.make_port(cls.low, "up"), cls.make_port(cls.free, "down"))

    def user_with(self, *kinds: str) -> User:
        """Create and log in a user who has these permissions for all four models."""
        user = self.make_user(f"user {User.objects.count()}")
        for kind in kinds:
            for model in MODELS:
                self.grant(user, f"netbox_timing.{kind}_{model._meta.model_name}")
        self.client.force_login(user)
        return user

    def body(self, action: str) -> Any:
        """Return a request with which the action succeeds."""
        bodies = {"failure": {"clock": self.one.pk}, "drift": [self.entry(self.one, self.plan.sources[2, 1].upstream)]}
        return bodies.get(action)

    def over_rest(self, action: str) -> int:
        """Start an action over REST and return the status."""
        row = self.fallback if action == "make-primary" else self.domain
        return self.start(action, self.body(action), row).status_code

    def on_page(self, action: str) -> int:
        """Submit the page of an action and return the status."""
        return self.submit(action, self.body(action)).status_code

    def submit(self, action: str, body: Any = None) -> Any:
        """Submit the page of an action with the input a user would give, and return the response."""
        row = self.fallback if action == "make-primary" else self.domain
        url = self.page_url(row, action.replace("-", "_"))
        data: dict[str, Any] = {"confirm": True}
        if action == "failure":
            data = body
        elif action == "drift":
            page = self.client.get(url).content.decode()
            name = re.search(r'<textarea[^>]*\bname="([^"]+)"', page)
            data = {name[1] if name else "text": json.dumps(body)}
        return self.client.post(url, data)

    def assert_statuses(self, start: Any, **expected: int) -> None:
        """Assert the status of each named action, and that a refused one changes nothing."""
        for name, status in expected.items():
            action = name.replace("_", "-")
            with self.subTest(action=action):
                before = self.rows()
                self.assertEqual(start(action), status)
                if status != 200:
                    self.assertEqual(self.rows(), before)


class ActionPermissionTest(StartCase):
    """Activate and Make primary need the change permission, all four actions the view permission."""

    def test_activate(self) -> None:
        """One chosen clock that the user may not change stops all of them."""
        user = self.make_user("limited 2", "netbox_timing.view_timingdomain", "netbox_timing.view_clocknode")
        self.grant(user, "netbox_timing.change_clocknode", {"device__name": "Free"})
        self.client.force_login(user)
        before = self.rows()
        response = self.start("activate")
        self.assertEqual(response.status_code, 403, response.content)
        self.assertEqual(
            response.json(), {"detail": "You do not have the permission to view and change every chosen clock."}
        )
        self.assertEqual(self.rows(), before)
        self.grant(user, "netbox_timing.change_clocknode", {"device__name": "Low"})
        self.client.force_login(user)
        response = self.start("activate")
        self.assertEqual(response.json(), {"activated": [self.row(self.free), self.row(self.low)]})

    def test_make_primary(self) -> None:
        """One source that would move and that the user may not change stops the exchange."""
        user = self.make_user("limited 2", "netbox_timing.view_timingsource")
        self.grant(user, "netbox_timing.change_timingsource", {"pk": self.fallback.pk})
        self.client.force_login(user)
        before = self.rows()
        response = self.start("make-primary", row=self.fallback)
        self.assertEqual(response.status_code, 403, response.content)
        self.assertEqual(
            response.json(),
            {"detail": "You do not have the permission to change every source whose rank would change."},
        )
        self.assertEqual(self.rows(), before)
        first = self.plan.sources[3, 1]
        self.grant(user, "netbox_timing.change_timingsource", {"pk": first.pk})
        self.client.force_login(user)
        response = self.start("make-primary", row=self.fallback)
        self.assertEqual([row["id"] for row in response.json()["changed"]], [self.fallback.pk, first.pk])

    def test_activate_needs_permission_on_chosen_only(self) -> None:
        """A planned clock the user may not change does not matter when it is not chosen."""
        user = self.make_user("limited 2", "netbox_timing.view_timingdomain", "netbox_timing.view_clocknode")
        self.grant(user, "netbox_timing.change_clocknode", {"device__name": "Free"})
        self.client.force_login(user)
        self.assertEqual(self.start("activate", {"clocks": [self.free.pk, self.low.pk]}).status_code, 403)
        response = self.start("activate", {"clocks": [self.free.pk]})
        self.assertEqual((response.status_code, response.json()), (200, {"activated": [self.row(self.free)]}))
        self.low.refresh_from_db()
        self.assertEqual(self.low.status, "planned")

    def test_add_does_not_stand_for_change(self) -> None:
        """The two changing actions raise a missing permission for a user who may view and add."""
        user = self.user_with("view", "add")
        before = self.rows()
        with self.assertRaises(PermissionDenied) as caught:
            actions.activate(self.domain, user)
        self.assertEqual(str(caught.exception), "You do not have the permission to change clocks.")
        with self.assertRaises(PermissionDenied) as caught:
            actions.make_primary(self.fallback, user)
        self.assertEqual(str(caught.exception), "You do not have the permission to change timing sources.")
        self.assertEqual(self.rows(), before)

    def test_add_only_refused_everywhere(self) -> None:
        """A user who may only add is refused all four actions, on the pages and over REST."""
        self.user_with("add")
        for start in (self.over_rest, self.on_page):
            self.assert_statuses(start, activate=403, make_primary=403, failure=403, drift=403)

    def test_refused_on_pages(self) -> None:
        """A user who may view and add is refused the two changing actions on the pages."""
        self.user_with("view", "add")
        self.assert_statuses(self.on_page, activate=403, make_primary=403)

    def test_refused_over_rest(self) -> None:
        """A user who may view and add is refused the two changing actions over REST."""
        self.user_with("view", "add")
        self.assert_statuses(self.over_rest, activate=403, make_primary=403)

    def test_view_only(self) -> None:
        """The two changing actions raise a missing permission for a user who may only view."""
        user = self.user_with("view")
        before = self.rows()
        for call in (
            lambda: actions.activate(self.domain, user, [self.free.pk]),
            lambda: actions.make_primary(self.fallback, user),
        ):
            with self.assertRaises(PermissionDenied):
                call()
        self.assertEqual(self.rows(), before)

    def test_view_only_on_pages(self) -> None:
        """A user who may only view can use the two asking pages and not the two changing ones."""
        self.user_with("view")
        self.assert_statuses(self.on_page, activate=403, make_primary=403, failure=200, drift=200)

    def test_view_only_over_rest(self) -> None:
        """A user who may only view can use the two asking requests and not the two changing ones."""
        self.user_with("view")
        self.assert_statuses(self.over_rest, activate=403, make_primary=403, failure=200, drift=200)

    def test_change_only_refused(self) -> None:
        """A user who may change but not view is refused all four actions."""
        self.user_with("change")
        for start in (self.over_rest, self.on_page):
            self.assert_statuses(start, activate=403, make_primary=403, failure=403, drift=403)

    def test_view_and_change_succeed(self) -> None:
        """With both permissions, and no other, all four actions succeed."""
        self.user_with("view", "change")
        self.assert_statuses(self.over_rest, activate=200, make_primary=200, failure=200, drift=200)
        self.assertEqual(ClockNode.objects.filter(status="active").count(), 6)
        self.fallback.refresh_from_db()
        self.assertEqual(self.fallback.rank, 1)

    def test_read_only_token_refused(self) -> None:
        """A token without write access is refused all four actions, whatever its user may do."""
        self.client.logout()
        for write_enabled, status in ((False, 403), (True, 200)):
            token = Token(user=self.admin, write_enabled=write_enabled)
            token.save()
            header = f"Bearer {TOKEN_PREFIX}{token.key}.{token.token}"
            self.client.defaults["HTTP_AUTHORIZATION"] = header
            with self.subTest(write_enabled=write_enabled):
                self.ok("get", self.detail_url(self.domain))
                self.assert_statuses(self.over_rest, activate=status, make_primary=status, failure=status, drift=status)


class ReadOnlyActionTest(StartCase):
    """The failure question and the drift check only read."""

    def test_view_only(self) -> None:
        """The view permission is enough to open and submit the pages and to send the requests."""
        self.user_with("view")
        for action in ("failure", "drift"):
            self.assertEqual(self.client.get(self.page_url(self.domain, action)).status_code, 200)
        for start in (self.over_rest, self.on_page):
            self.assert_statuses(start, failure=200, drift=200)

    def test_no_writes(self) -> None:
        """No statement of either action writes to the plugin's tables or to the change log."""
        self.user_with("view")
        before = self.rows()
        for start in (self.over_rest, self.on_page):
            for action in ("failure", "drift"):
                with self.subTest(way=start.__name__, action=action):
                    with CaptureQueriesContext(connection) as queries:
                        self.assertEqual(start(action), 200)
                    writes = [
                        query["sql"]
                        for query in queries
                        if re.match(r"\s*(INSERT|UPDATE|DELETE)", query["sql"])
                        and re.search(r"netbox_timing_|core_objectchange", query["sql"])
                    ]
                    self.assertEqual(writes, [])
        self.assertEqual(self.rows(), before)


class HiddenCase(StartCase):
    """A user who may view everything but the third clock of the chain, its ports and its sources."""

    SECRET = "Secret-BC2"
    SEEN = ("GM", "BC1", "TSC", "Free", "Low")

    @classmethod
    def setUpTestData(cls) -> None:
        """Give the third clock a name that is found wherever it leaks, and limit the user."""
        super().setUpTestData()
        cls.two.device.name = cls.SECRET
        cls.two.device.save()
        cls.two = ClockNode.objects.get(pk=cls.two.pk)
        cls.viewer = cls.make_viewer("viewer")

    @classmethod
    def make_viewer(cls, name: str, *change: str) -> User:
        """Create the limited user, with the change permission for the named models."""
        user = cls.make_user(name, "netbox_timing.view_timingdomain", "dcim.view_device")
        cls.grant(user, "netbox_timing.view_clocknode", {"device__name__in": cls.SEEN})
        for model in ("timingport", "timingsource"):
            cls.grant(user, f"netbox_timing.view_{model}", {"clock__device__name__in": cls.SEEN})
        for model in change:
            cls.grant(user, f"netbox_timing.change_{model}")
        return user

    def setUp(self) -> None:
        """Log the limited user in."""
        self.client.force_login(self.viewer)

    def json(self, response: Any, status: int = 200) -> Any:
        """Assert the status of an answer and that it does not name the hidden clock, and return it."""
        self.assertEqual(response.status_code, status, response.content)
        self.assertNotIn(self.SECRET, response.content.decode())
        return response.json()

    def page(self, response: Any) -> str:
        """Assert that a page is shown and does not name the hidden clock, and return its text."""
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, self.SECRET)
        self.assertNotContains(response, f"/plugins/timing/clocks/{self.two.pk}/")
        return without_token(response)

    def tree(self) -> dict[str, Any]:
        """Return the answer of the tree action."""
        return self.json(self.client.get(self.detail_url(self.domain, "tree")))

    def tab(self, clock: ClockNode) -> Any:
        """Open the timing tab of the device of a clock."""
        return self.client.get(reverse("dcim:device_timing", args=[clock.device_id]))

    def top(self, clock: ClockNode) -> dict[str, Any]:
        """Return the node of a clock at the top of the tree."""
        return next(node for node in self.tree()["tree"] if node["id"] == clock.pk)


class ListedRowsTest(HiddenCase):
    """Every page and action lists only the rows the user may view."""

    def test_tree(self) -> None:
        """The tree lists the five visible clocks, on the page and over REST."""

        def names(nodes: list[dict[str, Any]]) -> list[str]:
            """Return the display texts of all nodes."""
            return [name for node in nodes for name in (node["display"], *names(node["children"]))]

        self.assertCountEqual(names(self.tree()["tree"]), [f"{name} (Core)" for name in self.SEEN])
        page = self.page(self.client.get(self.page_url(self.domain, "tree")))
        for clock in (self.gm, self.one, self.last, self.free, self.low):
            self.assertIn(f"/plugins/timing/clocks/{clock.pk}/", page)

    def test_device_tab(self) -> None:
        """The tab of a visible clock's device names neither a hidden upstream nor a hidden clock on the device."""
        self.page(self.tab(self.last))
        response = self.tab(self.two)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, f"/plugins/timing/clocks/{self.two.pk}/")

    def test_failure(self) -> None:
        """The answer lists only visible clocks."""
        answer = self.json(self.start("failure", {"clock": self.gm.pk}))
        listed = [row["id"] for group in ("primary", "fallback", "holdover") for row in answer[group]]
        self.assertCountEqual(listed, [self.one.pk, self.last.pk])
        self.page(self.client.get(self.page_url(self.domain, "failure")))
        self.assertIn("TSC", self.page(self.submit("failure", {"clock": self.gm.pk})))

    def test_drift(self) -> None:
        """The answer lists only visible clocks."""
        answer = self.json(self.start("drift", []))
        self.assertCountEqual([row["id"] for row in answer["no_entries"]], [self.one.pk, self.last.pk])
        self.assertIn("TSC", self.page(self.submit("drift", [])))

    def test_actions(self) -> None:
        """Activate and Make primary list only rows the user may view."""
        user = self.make_viewer("changer", "clocknode", "timingsource")
        backup = self.make_source(self.make_port(self.low, "alt"), self.make_port(self.one, "alt"), rank=2)
        self.client.force_login(user)
        self.assertEqual(self.json(self.start("activate"))["activated"], [self.row(self.free), self.row(self.low)])
        first = TimingSource.objects.get(clock=self.low, rank=1)
        changed = self.json(self.start("make-primary", row=backup))["changed"]
        self.assertEqual([(row["id"], row["rank"]) for row in changed], [(backup.pk, 1), (first.pk, 2)])
        self.assertEqual(self.start("make-primary", row=self.fallback).status_code, 404)


class HiddenReferenceTest(HiddenCase):
    """A write cannot name a row the user may not view, and no refusal of a write names one."""

    maxDiff = None
    HIDDEN = "Hidden"

    @classmethod
    def setUpTestData(cls) -> None:
        """Hide a tenant, an address, a device, an interface and a domain too, and let the user write everything."""
        super().setUpTestData()
        cls.tenant = Tenant.objects.create(name=cls.HIDDEN, slug="hidden")
        cls.secret_domain = cls.make_domain(cls.HIDDEN)
        cls.secret_device = cls.make_device(cls.HIDDEN)
        cls.open_device = cls.make_device("Open")
        cls.secret_interface = cls.make_interface(cls.one.device, cls.HIDDEN)
        cls.open_interface = cls.make_interface(cls.one.device, "open")
        cls.address = cls.make_address(cls.open_interface, "192.0.2.77/24")
        cls.writer = cls.make_user("writer")
        for kind in ("add", "change", "delete"):
            for model in MODELS:
                cls.grant(cls.writer, f"netbox_timing.{kind}_{model._meta.model_name}")
        cls.grant(cls.writer, "netbox_timing.view_timingdomain", {"name": "Core"})
        cls.grant(cls.writer, "dcim.view_device", {"name__in": [*cls.SEEN, "Open"]})
        cls.grant(cls.writer, "dcim.view_interface", {"name__in": ["open", "up"]})
        cls.grant(cls.writer, "ipam.view_ipaddress", {"pk": 0})
        cls.grant(cls.writer, "tenancy.view_tenant", {"pk": 0})
        cls.grant(cls.writer, "netbox_timing.view_clocknode", {"device__name__in": cls.SEEN})
        for name in ("timingport", "timingsource"):
            cls.grant(cls.writer, f"netbox_timing.view_{name}", {"clock__device__name__in": cls.SEEN})

    def setUp(self) -> None:
        """Log in the user who may write everything and view some rows."""
        self.client.force_login(self.writer)

    def test_hidden_id_refused_like_unknown(self) -> None:
        """In every field that names a row, a hidden ID gets the answer of an ID that does not exist."""
        hidden_port = self.plan.sources[3, 1].port
        source = self.plan.sources[2, 1]
        domain = {"name": "New", "profile": "g8275-1", "domain_number": 24, "transport": "ethernet"}
        domain["delay_mechanism"] = "e2e"
        clock = {"device": self.open_device.pk, "domain": self.domain.pk, "role": "t-bc"}
        port = {"clock": self.one.pk, "interface": self.open_interface.pk, "master_only": False}
        link = {"clock": self.one.pk, "rank": 5, "port": source.port_id, "upstream": source.upstream_id}
        cases: list[tuple[Any, dict[str, Any], str, Any]] = [
            (self.domain, domain, "tenant", self.tenant),
            (self.one, clock, "device", self.secret_device),
            (self.one, clock, "domain", self.secret_domain),
            (source.port, port, "clock", self.two),
            (source.port, port, "interface", self.secret_interface),
            (source.port, port, "ip_address", self.address),
            (source, link, "clock", self.two),
            (source, link, "port", hidden_port),
            (source, link, "upstream", hidden_port),
        ]
        unknown = 987654321
        for row, values, field, hidden in cases:
            url = self.list_url(type(row))
            for form in (lambda pk: pk, str, lambda pk: {"id": pk}):
                with self.subTest(model=type(row).__name__, field=field, form=form(1)):
                    before = self.rows()
                    for method, path, data in (
                        ("post", url, values),
                        ("patch", self.detail_url(row), {}),
                        ("put", self.detail_url(row), values),
                    ):
                        found = self.ok(method, path, {**data, field: form(hidden.pk)}, 400)
                        self.assertEqual(list(found), [field])
                        expected = self.ok(method, path, {**data, field: form(unknown)}, 400)
                        self.assertEqual(
                            json.dumps(found).replace(str(hidden.pk), "ID"),
                            json.dumps(expected).replace(str(unknown), "ID"),
                        )
                    found = self.ok("post", url, [{**values, field: form(hidden.pk)}], 400)
                    self.assertNotIn(self.HIDDEN, json.dumps(found))
                    self.assertEqual(self.rows(), before)

    def assert_names(self, answer: dict[str, Any], values: dict[str, Any]) -> None:
        """Assert which rows an answer names, by their IDs."""
        found = {key: answer[key]["id"] for key in values if isinstance(answer[key], dict) and "id" in answer[key]}
        self.assertEqual(found, {key: values[key] for key in found})
        self.assertGreater(len(found), 1)

    def test_visible_id_accepted(self) -> None:
        """The same user can name every row that is visible."""
        clock = {"device": self.open_device.pk, "domain": self.domain.pk, "role": "t-bc"}
        self.assert_names(self.ok("post", self.list_url(ClockNode), clock, 201), clock)
        port = {"clock": self.one.pk, "interface": self.open_interface.pk, "master_only": False}
        answer = self.ok("post", self.list_url(TimingPort), port, 201)
        self.assert_names(answer, {"clock": self.one.pk, "interface": self.open_interface.pk})
        upstream = self.plan.sources[2, 1].upstream_id
        link = {"clock": self.one.pk, "rank": 5, "port": answer["id"], "upstream": {"id": upstream}}
        self.assertEqual(self.ok("post", self.list_url(TimingSource), link, 201)["upstream"]["id"], upstream)

    def test_protected_deletion_names_no_hidden_row(self) -> None:
        """A refused deletion counts the hidden rows that need the row, and does not name them."""
        before = self.rows()
        upstream = self.plan.sources[3, 1].upstream
        answer = self.json(self.call("delete", self.detail_url(upstream)), 409)
        self.assertIn("1 object you do not have permission to view", answer["detail"])
        self.assertEqual(self.rows(), before)

    def test_rules_name_no_hidden_row(self) -> None:
        """A rule broken because of a hidden row is explained without naming the row."""
        # The hidden clock follows BC1, so BC1 cannot leave the active status.
        before = self.rows()
        answer = self.json(self.call("patch", self.detail_url(self.one), {"status": "planned"}), 400)
        self.assertIn("rank 1 upstream of 1 active clock", json.dumps(answer))
        self.assertEqual(self.rows(), before)


class HiddenRowsTest(HiddenCase):
    """Results are computed over all rows, never name a hidden row, and say that rows are hidden."""

    def plan_hidden(self) -> None:
        """Set the hidden clock and the clock below it back to planned."""
        for clock in (self.last, self.two):
            clock.status = "planned"
            self.store(clock)

    def test_activate_all_with_hidden_clock_refused(self) -> None:
        """Without a choice a hidden planned clock counts as a missing permission, and nothing is changed."""
        self.plan_hidden()
        self.client.force_login(self.make_viewer("changer", "clocknode"))
        before = self.rows()
        answer = self.json(self.start("activate"), 403)
        self.assertEqual(answer, {"detail": "You do not have the permission to view and change every chosen clock."})
        self.assertEqual(self.rows(), before)
        answer = self.json(self.start("activate", {"clocks": [self.free.pk]}))
        self.assertEqual(answer, {"activated": [self.row(self.free)]})

    def test_activate_reason_names_no_hidden_row(self) -> None:
        """A clock below a hidden planned clock fails with a reason that does not name it."""
        self.plan_hidden()
        self.client.force_login(self.make_viewer("changer", "clocknode"))
        before = self.rows()
        answer = self.json(self.start("activate", {"clocks": [self.last.pk, self.two.pk]}), 400)
        self.assertEqual(
            answer["failures"],
            [
                self.row(self.last, reason="The upstream clock of the rank 1 source is not active."),
                {"id": self.two.pk, "display": "", "reason": "This is not a planned clock of the domain."},
            ],
        )
        self.assertEqual(self.rows(), before)

    def test_activate_page_lists_viewable_only(self) -> None:
        """The page offers the visible planned clocks."""
        self.plan_hidden()
        self.client.force_login(self.make_viewer("changer", "clocknode"))
        page = self.page(self.client.get(self.page_url(self.domain, "activate")))
        for clock in (self.last, self.free, self.low):
            self.assertIn(f'value="{clock.pk}"', page)
        self.assertNotIn(f'value="{self.two.pk}"', page)

    def test_failure_computes_with_hidden_clock(self) -> None:
        """The hidden clock moves to its fallback, so the clock below it keeps its rank 1 source."""
        answer = self.json(self.start("failure", {"clock": self.one.pk}))
        self.assertCountEqual([row["id"] for row in answer["primary"]], [self.gm.pk, self.last.pk])
        self.assertEqual((answer["fallback"], answer["holdover"]), ([], []))
        answer = self.json(self.start("failure", {"clock": self.gm.pk}))
        self.assertCountEqual([row["id"] for row in answer["holdover"]], [self.one.pk, self.last.pk])

    def test_failure_flags_hidden_rows(self) -> None:
        """The answer and the page say that hidden rows took part, and only then."""
        self.assertIs(self.json(self.start("failure", {"clock": self.gm.pk}))["hidden_rows"], True)
        self.assertRegex(self.page(self.submit("failure", {"clock": self.gm.pk})), HIDDEN_NOTE)
        self.client.force_login(self.admin)
        self.assertIs(self.start("failure", {"clock": self.gm.pk}).json()["hidden_rows"], False)
        self.assertNotRegex(self.submit("failure", {"clock": self.gm.pk}).content.decode(), HIDDEN_NOTE)

    def test_failure_hidden_input_refused(self) -> None:
        """A hidden clock as input gives the same answer as an ID that does not exist."""
        hidden = self.json(self.start("failure", {"clock": self.two.pk}), 400)
        unknown = self.json(self.start("failure", {"clock": 987654321}), 400)
        self.assertEqual(hidden["failures"], [])
        self.assertEqual(hidden["detail"].replace(str(self.two.pk), "ID"), unknown["detail"].replace("987654321", "ID"))

    def test_drift_hidden_entry_not_called_unknown(self) -> None:
        """An entry for a hidden port is left out, and one for a port nobody has is listed."""
        hidden = self.entry(self.two, self.plan.sources[3, 1].upstream)
        unknown = {"device": "Nobody", "interface": "eth1", "domain_number": 24, "state": "master"}
        answer = self.json(self.start("drift", [hidden, unknown]))
        self.assertEqual(answer["unknown_entries"], [unknown])
        self.assertEqual(answer["not_judged"], [])
        self.assertIs(answer["hidden_rows"], True)

    def test_drift_hidden_parent_counts(self) -> None:
        """A clock that follows a hidden port of its plan follows its rank 1 source."""
        answer = self.json(self.start("drift", [self.entry(self.last, self.plan.sources[4, 1].upstream)]))
        self.assertEqual(answer["primary"], [self.row(self.last)])
        self.assertEqual(answer["not_in_plan"], [])
        self.assertEqual(answer["no_entries"], [self.row(self.one)])

    def test_drift_flags_hidden_rows(self) -> None:
        """The answer and the page say that hidden rows took part, and only then."""
        self.assertIs(self.json(self.start("drift", []))["hidden_rows"], True)
        self.assertRegex(self.page(self.submit("drift", [])), HIDDEN_NOTE)
        self.client.force_login(self.admin)
        self.assertIs(self.start("drift", []).json()["hidden_rows"], False)
        self.assertNotRegex(self.submit("drift", []).content.decode(), HIDDEN_NOTE)

    def synce_warnings(self) -> list[list[dict[str, Any]]]:
        """Return the rows that the warnings about missing SyncE name; every rank 1 source has one."""
        return [found["objects"] for found in self.tree()["warnings"] if found["code"] == "synce-missing"]

    def test_warning_with_hidden_row_left_out(self) -> None:
        """Of the warnings about the sources, those of and below the hidden clock are left out, and the page says so."""
        rows = self.synce_warnings()
        named = {row["display"] for objects in rows for row in objects}
        self.assertEqual(len(rows), 3)
        self.assertIn("BC1 (Core)", named)
        self.assertNotIn("TSC (Core)", named)
        for url in (self.domain.get_absolute_url(), self.page_url(self.domain, "tree")):
            with self.subTest(url=url):
                self.assertRegex(self.page(self.client.get(url)), HIDDEN_NOTE)
        self.client.force_login(self.admin)
        answer = self.ok("get", self.detail_url(self.domain, "tree"))
        self.assertEqual(len([found for found in answer["warnings"] if found["code"] == "synce-missing"]), 5)

    def test_budget_hidden_chain_not_judged(self) -> None:
        """A clock below the hidden one is not judged, and no figure is given."""
        self.assertEqual(
            self.top(self.last)["budget"],
            {
                "state": "not_judged",
                "sum_ns": None,
                "remaining_ns": None,
                "over_by_ns": None,
                "missing_links": 0,
                "reasons": [HIDDEN_CHAIN],
            },
        )
        self.assertIn(HIDDEN_CHAIN, self.page(self.client.get(self.page_url(self.domain, "tree"))))
        (one,) = (node for node in self.top(self.gm)["children"] if node["id"] == self.one.pk)
        self.assertEqual((one["budget"]["state"], one["budget"]["sum_ns"]), ("within", 130))

    def test_tree_hidden_upstream_marked(self) -> None:
        """The clock below the hidden one stands at the top and is marked; the others are not."""
        answer = self.tree()
        self.assertEqual(
            {node["id"]: node["upstream_hidden"] for node in answer["tree"]}, {self.gm.pk: False, self.last.pk: True}
        )
        self.assertRegex(self.page(self.client.get(self.page_url(self.domain, "tree"))), HIDDEN_NOTE)

    def test_device_tab_hidden_rows(self) -> None:
        """The tab says that the chain is hidden and gives no figure drawn from it."""
        page = self.page(self.tab(self.last))
        self.assertIn(HIDDEN_CHAIN, page)
        self.client.force_login(self.admin)
        self.assertNotContains(self.tab(self.last), HIDDEN_CHAIN)

    def test_tree_action_hidden_rows(self) -> None:
        """The tree action says that rows are hidden, and only then."""
        self.assertIs(self.tree()["hidden_rows"], True)
        self.client.force_login(self.admin)
        answer = self.ok("get", self.detail_url(self.domain, "tree"))
        self.assertIs(answer["hidden_rows"], False)
        self.assertEqual({node["upstream_hidden"] for node in answer["tree"]}, {False})
