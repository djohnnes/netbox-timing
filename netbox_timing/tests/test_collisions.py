"""Changes that the database refuses, because another one was stored at the same moment, end in a readable refusal."""

from collections.abc import Callable
from typing import Any, NamedTuple
from unittest.mock import Mock

from core.models import Job
from core.signals import clear_events
from dcim.models import Interface
from django.db import IntegrityError, transaction
from django.db.models import Model
from django.db.models.signals import post_save
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from extras.models import Tag
from tenancy.models import Tenant
from users.models import User

from netbox_timing.actions import ActionRefused, activate
from netbox_timing.collisions import refuse_collision
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.tests.base import TimingObjectsMixin
from netbox_timing.tests.connections import Request, TwoConnectionsMixin, jobs_at_once, request_for

DOMAIN = "Timing domain with this Name already exists."
CLOCK = "The device already has a clock in this domain."
PORT = "The clock already has a port on this interface."
RANK = "Another source of the clock already has rank 1."


class Pair(NamedTuple):
    """A row that is stored first, and the same values for a request that comes at the same moment."""

    first: Model
    sentence: str
    values: dict[str, Any]
    line: dict[str, Any]


class CollisionTest(TwoConnectionsMixin, TimingObjectsMixin, TransactionTestCase):
    """The later of two requests is refused with the sentence of the rule, on every page and over REST."""

    CREATE = ("add page", "import page", "post", "bulk post")
    CHANGE = ("edit page", "import page", "patch", "bulk patch")

    def setUp(self) -> None:
        """Create the user, and a domain with a grandmaster and a clock that has one port."""
        self.user = User.objects.create_superuser(username="planner")
        self.domain = self.make_domain("Metro")
        self.gm = self.make_clock(self.domain, "GM", "t-gm")
        self.down = self.make_port(self.gm, "down")
        self.clock = self.make_clock(self.domain, "BC", "t-bc")
        self.up = self.make_port(self.clock, "up")

    def pairs(self) -> list[Pair]:
        """Return a row of each model that is not stored yet, with the CSV columns that create it."""
        clock = {"domain": self.domain, "device": self.make_device("New"), "role": "t-bc"}
        port = {"clock": self.clock, "interface": self.make_interface(self.clock.device, "new"), "master_only": False}
        source = {"clock": self.clock, "port": self.up, "upstream": self.down, "rank": 1}
        place = {"domain": "Metro", "device": "BC"}
        domain = {"name": "New", **self.domain_fields()}
        upstream = {"interface": "up", "upstream_device": "GM", "upstream_interface": "down"}
        return [
            Pair(TimingDomain(**domain), DOMAIN, domain, domain),
            Pair(
                ClockNode(**clock),
                CLOCK,
                clock,
                {"domain": "Metro", "device": "New", "status": "planned", "role": "t-bc"},
            ),
            Pair(TimingPort(**port), PORT, port, {**place, "interface": "new", "master_only": "false"}),
            Pair(TimingSource(**source), RANK, source, {**place, "rank": 1, **upstream}),
        ]

    def assert_answer(self, first: Callable[[], object], request: Request, sentence: str) -> None:
        """Assert that a request that waits for an uncommitted change is refused with this sentence."""
        self.assertIsNone(self.run_behind(first, request))
        self.assertIn(request.status, (200, 400), request.body)
        self.assertIn(sentence, request.body)

    def test_same_row_created_twice(self) -> None:
        """Of two rows with the same name, place or rank, the later one is refused."""
        for pair in self.pairs():
            model = type(pair.first)
            for way in self.CREATE:
                with self.subTest(model=model.__name__, way=way):
                    count = model._base_manager.count()
                    pair.first.pk = None
                    pair.first._state.adding = True
                    pair.first.full_clean()
                    request = request_for(self.user, way, model(), pair.values, pair.line)
                    self.assert_answer(pair.first.save, request, pair.sentence)
                    self.assertEqual(model._base_manager.count(), count + 1)
                    pair.first.delete()

    def test_change_to_the_values_of_a_new_row(self) -> None:
        """A change that gives a row the values of one that is being stored is refused.

        Over REST the change waits before it is validated, so the rule itself refuses it.
        """
        others: list[tuple[Any, tuple[str, ...]]] = [
            (self.make_domain("Other"), ("name",)),
            (self.make_clock(self.domain, "Other", "t-bc"), ("device",)),
            (self.make_port(self.clock, "other"), ("interface",)),
            (self.make_source(self.up, self.down, rank=2), ("rank",)),
        ]
        for pair, (other, names) in zip(self.pairs(), others, strict=True):
            model = type(other)
            ways = self.CHANGE + (("bulk edit page",) if model is TimingSource else ())
            values = {name: pair.values[name] for name in names}
            line = {name: pair.line[name] for name in names}
            for way in ways:
                with self.subTest(model=model.__name__, way=way):
                    row = model._base_manager.get(pk=other.pk)
                    before = model._base_manager.filter(pk=other.pk).values(*names).get()
                    pair.first.pk = None
                    pair.first._state.adding = True
                    self.assert_answer(pair.first.save, request_for(self.user, way, row, values, line), pair.sentence)
                    self.assertEqual(model._base_manager.filter(pk=other.pk).values(*names).get(), before)
                    pair.first.delete()

    def test_row_of_netbox_deleted(self) -> None:
        """A row is refused when the device, interface, address or tenant it names is deleted at the same moment."""
        clock = {"domain": self.domain, "role": "t-bc"}
        port = {"clock": self.clock, "master_only": False}
        udp = self.make_domain("UDP", "g8275-2")
        udp_port = self.make_port(self.make_clock(udp, "UDP device", "t-tsc-p"), "udp")
        lines: dict[str, dict[str, Any]] = {
            "device": {"domain": "Metro", "device": "Gone", "status": "planned", "role": "t-bc"},
            "interface": {"domain": "Metro", "device": "BC", "interface": "gone", "master_only": "false"},
        }

        def device() -> tuple[Model, Model, dict[str, Any]]:
            """Return a device and a new clock on it."""
            gone = self.make_device("Gone")
            return gone, ClockNode(), {**clock, "device": gone}

        def new_interface() -> tuple[Model, Model, dict[str, Any]]:
            """Return an interface and a new port on it."""
            gone = self.make_interface(self.clock.device, "gone")
            return gone, TimingPort(), {**port, "interface": gone}

        def address() -> tuple[Model, Model, dict[str, Any]]:
            """Return an address and a port that is to get it."""
            gone = self.make_address(udp_port.interface, "192.0.2.1/32")
            return gone, TimingPort.objects.get(pk=udp_port.pk), {"ip_address": gone}

        def tenant() -> tuple[Model, Model, dict[str, Any]]:
            """Return a tenant and a domain that is to get it."""
            gone = Tenant.objects.create(name="Gone", slug="gone")
            return gone, TimingDomain.objects.get(pk=self.domain.pk), {"tenant": gone}

        cases = [
            (device, "device", ("add page", "import page", "post")),
            (new_interface, "interface", ("add page", "import page", "post")),
            (address, "IP address", ("edit page", "patch")),
            (tenant, "tenant", ("edit page", "bulk edit page", "patch")),
        ]
        for make, name, ways in cases:
            for way in ways:
                with self.subTest(row=name, way=way):
                    gone, row, values = make()
                    request = request_for(self.user, way, row, values, lines.get(name))
                    self.assert_answer(gone.delete, request, f"The {name} no longer exists.")
                    self.assertFalse(type(gone)._base_manager.filter(pk=gone.pk or 0).exists())

    def test_events_are_dropped(self) -> None:
        """A REST request that fails when the transaction ends sends no event for what was not stored."""
        pair = self.pairs()[-1]
        cleared = Mock()
        clear_events.connect(cleared)
        self.addCleanup(clear_events.disconnect, cleared)
        self.assert_answer(pair.first.save, request_for(self.user, "post", TimingSource(), pair.values), RANK)
        cleared.assert_called()

    def test_make_primary(self) -> None:
        """Make primary is refused when a writer that does not lock the domain takes a rank it needs."""
        for rank in (1, 3):
            self.make_source(self.up, self.down, rank=rank)
        chosen = self.clock.sources.get(rank=3)
        row = TimingSource(clock=self.clock, port=self.up, upstream=self.down, rank=2)
        sentence = "Another source of the clock already has rank 2."
        url = reverse("plugins-api:netbox_timing-api:timingsource-make-primary", args=[chosen.pk])
        page = reverse("plugins:netbox_timing:timingsource_make_primary", args=[chosen.pk])
        for request in (Request(self.user, "post", url), Request(self.user, "post", page, page=True)):
            with self.subTest(url=request.url):
                self.assertIsNone(self.run_behind(lambda: TimingSource.objects.bulk_create([row]), request))
                self.assertIn(request.status, (200, 400), request.body)
                self.assertIn(sentence, request.body)
                self.assertEqual(sorted(self.clock.sources.values_list("rank", flat=True)), [1, 2, 3])
                TimingSource.objects.filter(rank=2).delete()
                row.pk = None


class OtherErrorTest(TimingObjectsMixin, TestCase):
    """Only the plugin's own constraints are translated."""

    def test_activate(self) -> None:
        """Activate is refused with the sentence of a constraint that a writer inside its transaction violates."""
        domain = self.make_domain()
        gm = self.make_clock(domain, "GM", "t-gm", primary_reference="prtc-a", **self.master_values("t-gm", "prtc-a"))

        def write(instance: ClockNode, **kwargs: Any) -> None:
            """Write the same clock a second time."""
            ClockNode.objects.bulk_create([ClockNode(domain=domain, device=instance.device, role="t-bc")])

        post_save.connect(write, sender=ClockNode)
        self.addCleanup(post_save.disconnect, write, sender=ClockNode)
        with self.assertRaises(ActionRefused) as caught:
            activate(domain, User.objects.create_superuser(username="planner"))
        self.assertEqual(caught.exception.detail, CLOCK)
        self.assertEqual(ClockNode.objects.get(pk=gm.pk).status, "planned")

    def test_in_the_background(self) -> None:
        """A job that stores rows over REST is refused with the sentence too, and sends no event."""
        domain = self.make_domain()
        clock = self.make_clock(domain, "One", "t-bc")
        user = User.objects.create_superuser(username="planner")
        cleared = Mock()

        def write(instance: ClockNode, **kwargs: Any) -> None:
            """Write the same clock a second time."""
            ClockNode.objects.bulk_create([ClockNode(domain=domain, device=instance.device, role="t-bc")])

        post_save.connect(write, sender=ClockNode)
        self.addCleanup(post_save.disconnect, write, sender=ClockNode)
        clear_events.connect(cleared)
        self.addCleanup(clear_events.disconnect, cleared)
        url = reverse("plugins-api:netbox_timing-api:clocknode-list")
        new = {"domain": domain.pk, "device": self.make_device("Two").pk, "role": "t-bc"}
        for method, body in (("post", [new]), ("patch", [{"id": clock.pk, "description": "Later"}])):
            with self.subTest(method=method), jobs_at_once():
                cleared.reset_mock()
                request = Request(user, method, f"{url}?background=true", body)
                request()
                self.assertEqual(request.status, 202, request.body)
                job = Job.objects.get(pk=request.json()["job"]["id"])
                self.assertEqual(job.data, {"status_code": 400, "data": {"detail": CLOCK}}, job.error)
                cleared.assert_called()

    def test_other_constraints_stay_errors(self) -> None:
        """A constraint of another table, and one of the plugin's that no rule stands for, are not translated."""
        clock = self.make_clock(self.make_domain(), "One", "t-bc")
        interface = self.make_interface(clock.device, "eth1")
        writes: list[Callable[[], object]] = [
            lambda: Interface.objects.bulk_create([Interface(device=clock.device, name=interface.name)]),
            lambda: ClockNode.objects.bulk_create(
                [ClockNode(pk=clock.pk, domain=clock.domain, device=self.make_device("Two"), role="t-bc")]
            ),
            lambda: ClockNode.objects.filter(pk=clock.pk).update(role=None),
        ]
        for write in writes:
            with self.assertRaises(IntegrityError), transaction.atomic(), refuse_collision():
                write()

    def test_error_of_another_table_over_rest(self) -> None:
        """A REST request that violates a constraint of another table is still answered as an error of the server."""
        tag = Tag.objects.create(name="Tag", slug="tag")
        user = User.objects.create_superuser(username="planner")

        def write(**kwargs: Any) -> None:
            """Write the same tag a second time."""
            Tag.objects.bulk_create([Tag(name=tag.name, slug=tag.slug)])

        post_save.connect(write, sender=TimingDomain)
        self.addCleanup(post_save.disconnect, write, sender=TimingDomain)
        request = request_for(user, "post", TimingDomain(), {"name": "New", **self.domain_fields()})
        request()
        self.assertEqual(request.status, 500)
        self.assertIn("extras_tag", request.body)
