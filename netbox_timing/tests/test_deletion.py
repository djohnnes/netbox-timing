"""Deletions: what the foreign keys protect, in which order a selection is deleted, and how a refusal is answered."""

from typing import Any

from core.models import ObjectChange
from django.contrib.messages import get_messages
from django.db.models import PROTECT, Model, ProtectedError
from django.http import HttpResponse
from django.test import TestCase
from django.urls import reverse
from tenancy.models import Tenant

from netbox_timing.choices import ProfileChoices, RoleChoices
from netbox_timing.deletion_order import sort_clocks, sort_ports
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.tests.base import Plan, TimingObjectsMixin

MODELS = (TimingDomain, ClockNode, TimingPort, TimingSource)

# Names of the clocks of a chain from the grandmaster down. Without an order of its own NetBox would
# delete the upstream clock first with the one set of names, and last with the other.
NAME_ORDERS = (("A", "B", "C", "D"), ("Z", "Y", "X", "W"))


class DeletionCase(TimingObjectsMixin, TestCase):
    """What the tests of deletions share: a superuser, the ways to delete, and a picture of all rows."""

    def setUp(self) -> None:
        """Log a superuser in, for the pages and the REST API."""
        self.user = self.make_user("deleter")
        self.user.is_superuser = True
        self.user.save()
        self.client.force_login(self.user)

    @staticmethod
    def rows() -> list[Any]:
        """Return the values of every row of the plugin and the number of change log entries."""
        return [list(model.objects.order_by("pk").values()) for model in MODELS] + [ObjectChange.objects.count()]

    @staticmethod
    def messages(response: HttpResponse) -> list[str]:
        """Return the texts of the messages a page has left for the user."""
        return [str(message) for message in get_messages(response.wsgi_request)]

    def post(self, url: str, data: dict[str, Any]) -> HttpResponse:
        """Send a form in a session of its own, so that no message of an earlier page is left in it."""
        self.client.logout()
        self.client.force_login(self.user)
        return self.client.post(url, data)

    def page_delete(self, row: Model) -> HttpResponse:
        """Confirm the deletion of one row on its page."""
        url = reverse(f"plugins:netbox_timing:{row._meta.model_name}_delete", args=[row.pk])
        return self.post(url, {"confirm": True})

    def page_bulk_delete(self, *rows: Model) -> HttpResponse:
        """Confirm the deletion of several rows of one model on the bulk delete page."""
        url = reverse(f"plugins:netbox_timing:{rows[0]._meta.model_name}_bulk_delete")
        return self.post(url, {"pk": [row.pk for row in rows], "confirm": True, "_confirm": True})

    def rest_delete(self, row: Model) -> HttpResponse:
        """Delete one row through the REST API."""
        return self.client.delete(
            reverse(f"plugins-api:netbox_timing-api:{row._meta.model_name}-detail", args=[row.pk])
        )

    def rest_bulk_delete(self, *rows: Model) -> HttpResponse:
        """Delete several rows of one model through the REST API."""
        return self.client.delete(
            reverse(f"plugins-api:netbox_timing-api:{rows[0]._meta.model_name}-list"),
            [{"id": row.pk} for row in rows],
            content_type="application/json",
        )

    def assert_page_refused(self, response: HttpResponse, text: str, before: list[Any]) -> None:
        """Assert that a page leads back with one message that contains the text and has changed nothing."""
        self.assertEqual(response.status_code, 302)
        messages = self.messages(response)
        self.assertEqual(len(messages), 1, messages)
        self.assertIn(text, messages[0])
        self.assertEqual(self.rows(), before)

    def assert_rest_refused(self, response: Any, status: int, text: str, before: list[Any]) -> None:
        """Assert the status and the detail text of a refused REST deletion that has changed nothing."""
        self.assertEqual(response.status_code, status, response.content)
        self.assertIn(text, response.json()["detail"])
        self.assertEqual(self.rows(), before)


class SortTest(TimingObjectsMixin, TestCase):
    """Selections are put into an order in which the rows downstream come first."""

    def test_clocks_of_a_chain(self) -> None:
        """Clocks are ordered from the far end up, whatever order they are given in."""
        gm, one, two, last = self.make_chain(self.make_domain()).clocks
        for given in ([gm, one, two, last], [last, two, one, gm], [two, gm, last, one]):
            self.assertEqual(sort_clocks(given), [last, two, one, gm])

    def test_fallback_sources_count(self) -> None:
        """A clock that is only the upstream of a fallback comes after the clock that uses it."""
        plan = self.make_ring(self.make_domain())
        plan.sources[2, 2].delete()
        plan.sources[3, 2].delete()
        gm, one, two, last = plan.clocks
        plan.sources[4, 1].delete()
        self.assertEqual(sort_clocks([gm, last]), [last, gm])
        self.assertEqual(sort_clocks([one, two]), [two, one])

    def test_rows_without_an_order(self) -> None:
        """Clocks that use each other are all returned, once each, and independent rows keep their order."""
        gm, one, two, last = self.make_ring(self.make_domain()).clocks
        self.assertCountEqual(sort_clocks([gm, one, two, last]), [gm, one, two, last])
        others = [self.make_clock(gm.domain, name, RoleChoices.T_BC) for name in ("P", "O", "Q")]
        self.assertEqual(sort_clocks(others), others)
        self.assertEqual(sort_clocks([]), [])

    def test_ports_of_a_chain(self) -> None:
        """A receiving port comes before the upstream ports of all its sources."""
        plan = self.make_chain(self.make_domain())
        source = plan.sources[2, 1]
        spare = self.make_port(plan.gm, "spare")
        self.make_source(source.port, spare, rank=2)
        for given in ([source.upstream, spare, source.port], [source.port, source.upstream, spare]):
            self.assertEqual(sort_ports(given), [source.port, source.upstream, spare])

    def test_queries_do_not_grow(self) -> None:
        """The order is found with one query per table, however many rows are given."""
        plan = self.make_chain(self.make_domain())
        ports = list(TimingPort.objects.all())
        with self.assertNumQueries(2):
            sort_clocks(plan.clocks)
        with self.assertNumQueries(1):
            sort_ports(ports)


class ProtectTest(DeletionCase):
    """The protected foreign keys, and the order in which a plan can be deleted."""

    def assert_protected(self, row: Model, *by: Model) -> None:
        """Assert that these rows, and no others, keep a row from being deleted, and that nothing is changed."""
        before = self.rows()
        with self.assertRaises(ProtectedError) as caught:
            row.delete()
        self.assertCountEqual(caught.exception.protected_objects, by)
        self.assertTrue(type(row)._base_manager.filter(pk=row.pk).exists())
        self.assertEqual(self.rows(), before)

    def test_device(self) -> None:
        """A device with a clock is protected; without the clock it can be deleted."""
        clock = self.make_clock(self.make_domain(), "Device", RoleChoices.T_BC)
        device = clock.device
        self.assert_protected(device, clock)
        clock.delete()
        device.delete()
        self.assertFalse(type(device).objects.filter(name="Device").exists())

    def test_interface(self) -> None:
        """An interface with a port is protected; without the port it can be deleted."""
        port = self.make_port(self.make_clock(self.make_domain(), "Device", RoleChoices.T_BC))
        interface = port.interface
        self.assert_protected(interface, port)
        port.delete()
        interface.delete()
        self.assertFalse(type(interface).objects.filter(name="eth1").exists())

    def test_ip_address(self) -> None:
        """An IP address used by a port is protected; when the port no longer names it, it can be deleted."""
        port = self.make_udp_port()
        address = port.ip_address
        self.assert_protected(address, port)
        port.ip_address = None
        self.store(port)
        address.delete()
        self.assertFalse(type(address).objects.exists())

    def test_tenant(self) -> None:
        """The tenant of a domain is protected; when the domain no longer names it, it can be deleted."""
        tenant = Tenant.objects.create(name="Tenant", slug="tenant")
        domain = self.make_domain(tenant=tenant)
        self.assert_protected(tenant, domain)
        domain.tenant = None
        self.store(domain)
        tenant.delete()
        self.assertFalse(Tenant.objects.exists())

    def make_udp_port(self) -> TimingPort:
        """Create a port with an IP address on a clock of a G.8275.2 domain."""
        clock = self.make_clock(self.make_domain("Partial", ProfileChoices.G8275_2), "Partial", RoleChoices.T_BC_P)
        interface = self.make_interface(clock.device, "eth1")
        return self.make_port(clock, interface, ip_address=self.make_address(interface, "192.0.2.1/24"))

    def test_every_protected_key(self) -> None:
        """Exactly these six foreign keys of the plugin are protected, and each keeps its row from being deleted."""
        tenant = Tenant.objects.create(name="Tenant", slug="tenant")
        plan = self.make_chain(self.make_domain(tenant=tenant))
        port = self.make_udp_port()
        source = plan.sources[2, 1]
        users: dict[tuple[str, str], Model] = {
            ("timingdomain", "tenant"): plan.domain,
            ("clocknode", "device"): plan.gm,
            ("clocknode", "domain"): plan.gm,
            ("timingport", "interface"): source.port,
            ("timingport", "ip_address"): port,
            ("timingsource", "upstream"): source,
        }
        # The owner is a field of NetBox's own base class.
        protected = {
            (model._meta.model_name, field.name)
            for model in MODELS
            for field in model._meta.concrete_fields
            if field.remote_field and field.remote_field.on_delete is PROTECT and field.name != "owner"
        }
        self.assertEqual(protected, set(users))
        for (_model, field), row in users.items():
            with self.subTest(field=field), self.assertRaises(ProtectedError) as caught:
                getattr(row, field).delete()
            self.assertIn(row, caught.exception.protected_objects)

    def test_domain_with_clocks(self) -> None:
        """A domain is protected by its clocks and can be deleted without them."""
        clock = self.make_clock(self.make_domain(), "Device", RoleChoices.T_BC)
        self.assert_protected(clock.domain, clock)
        clock.delete()
        clock.domain.delete()
        self.assertFalse(TimingDomain.objects.exists())

    def test_upstream_port(self) -> None:
        """A port is protected by a source of another clock that names it as upstream, of any rank."""
        plan = self.make_ring(self.make_domain())
        for key in ((2, 1), (2, 2)):
            with self.subTest(source=key):
                source = plan.sources[key]
                upstream = source.upstream
                TimingSource.objects.filter(port=upstream).delete()
                self.assert_protected(upstream, source)
                source.delete()
                upstream.delete()
                self.assertFalse(TimingPort.objects.filter(clock=upstream.clock, interface=upstream.interface).exists())

    def test_clock_after_sources(self) -> None:
        """A clock whose port is an upstream can be deleted only after the source that uses it."""
        plan = self.make_chain(self.make_domain())
        source = plan.sources[2, 1]
        self.assert_protected(plan.gm, source)
        source.delete()
        plan.gm.delete()
        self.assertEqual(list(ClockNode.objects.order_by("pk")), plan.clocks[1:])

    def test_ring_clocks_protected_before_backups_deleted(self) -> None:
        """While the fallback sources of a ring exist, none of its clocks can be deleted."""
        plan = self.make_ring(self.make_domain(), active=True)
        gm, a, b, c = plan.clocks
        sources = plan.sources
        self.assert_protected(gm, sources[2, 1], sources[4, 2])
        self.assert_protected(a, sources[3, 1])
        self.assert_protected(b, sources[4, 1], sources[2, 2])
        self.assert_protected(c, sources[3, 2])

    def test_delete_ring_plan_in_order(self) -> None:
        """Without the fallbacks the clocks go one by one from the far end, their ports and sources with them."""
        plan = self.make_ring(self.make_domain(), active=True)
        for source in TimingSource.objects.filter(rank__gte=2):
            source.delete()
        gm, a, b, c = plan.clocks
        for upstream, source in ((b, plan.sources[4, 1]), (a, plan.sources[3, 1]), (gm, plan.sources[2, 1])):
            self.assert_protected(upstream, source)
            source.clock.delete()
        gm.delete()
        self.assertEqual([model.objects.count() for model in MODELS], [1, 0, 0, 0])

    def test_bulk_delete_refused_as_a_whole(self) -> None:
        """All clocks of a ring cannot be deleted together while the fallback sources exist."""
        for names in NAME_ORDERS:
            plan = self.make_ring(self.make_domain(names[0]), names=names, active=True)
            with self.subTest(names=names):
                before = self.rows()
                response = self.page_bulk_delete(*plan.clocks)
                self.assert_page_refused(response, "dependent objects were found", before)
                response = self.rest_bulk_delete(*plan.clocks)
                self.assert_rest_refused(response, 409, "of 4 objects could not be deleted.", before)

    def test_refusal_changes_nothing(self) -> None:
        """A clock that could be deleted alone stays when another one of the selection is protected."""
        for names in NAME_ORDERS:
            plan = self.make_chain(self.make_domain(names[0]), names=names, active=True)
            gm, last = plan.gm, plan.clocks[-1]
            with self.subTest(names=names):
                before = self.rows()
                response = self.page_bulk_delete(gm, last)
                self.assert_page_refused(response, "1 dependent objects were found", before)
                response = self.rest_bulk_delete(gm, last)
                self.assert_rest_refused(response, 409, "1 of 2 objects could not be deleted.", before)
                self.assertEqual([error["id"] for error in response.json()["errors"]], [gm.pk])
            last.delete()

    def test_bulk_delete_all_both_name_orders(self) -> None:
        """After the fallback sources all clocks of a ring are deleted in one bulk delete."""
        for names in NAME_ORDERS:
            for bulk_delete in (self.page_bulk_delete, self.rest_bulk_delete):
                with self.subTest(names=names, way=bulk_delete.__name__):
                    domain = self.make_domain(f"{names[0]} {bulk_delete.__name__}")
                    names_here = tuple(f"{name} {bulk_delete.__name__}" for name in names)
                    plan = self.make_ring(domain, names=names_here, active=True)  # type: ignore[arg-type]
                    bulk_delete(*(plan.sources[number, 2] for number in (2, 3, 4)))
                    self.assertEqual(TimingSource.objects.filter(clock__domain=domain).count(), 3)
                    bulk_delete(*plan.clocks)
                    self.assertFalse(domain.clocks.exists())
                    self.assertFalse(TimingPort.objects.filter(clock__domain=domain).exists())

    def test_own_sources_pass_in_bulk_delete(self) -> None:
        """The rank 1 sources of active clocks go with their clocks when several clocks are deleted at once."""
        ways = {
            "page": self.page_bulk_delete,
            "rest": self.rest_bulk_delete,
            "queryset": lambda *clocks: ClockNode.objects.filter(pk__in=[clock.pk for clock in clocks]).delete(),
        }
        for way, bulk_delete in ways.items():
            with self.subTest(way=way):
                domain = self.make_domain(way)
                plan = self.make_chain(domain, names=(f"{way} GM", f"{way} BC"), roles=("t-gm", "t-bc"), active=True)
                leaves = [self.make_clock(domain, f"{way} {number}", RoleChoices.T_BC) for number in (1, 2)]
                for leaf in leaves:
                    self.make_source(self.make_port(leaf), plan.sources[2, 1].upstream)
                self.activate(*leaves)
                bulk_delete(*leaves)
                self.assertCountEqual(domain.clocks.all(), plan.clocks)
                self.assertCountEqual(TimingSource.objects.filter(clock__domain=domain), plan.sources.values())


class RestStatusTest(DeletionCase):
    """The REST API answers 409 when a foreign key protects a row and 400 when rule 13 does."""

    RULE_13 = "The rank 1 source of an active clock without a primary reference cannot be deleted"

    def setUp(self) -> None:
        """Create an active chain, and a clock on its own."""
        super().setUp()
        self.plan = self.make_chain(self.make_domain(), active=True)
        self.source = self.plan.sources[4, 1]
        self.free = self.make_clock(self.plan.domain, "Free", RoleChoices.T_BC)
        self.free_port = self.make_port(self.free)

    def test_protected_409(self) -> None:
        """An upstream clock and an upstream port are refused with 409."""
        for row in (self.plan.gm, self.plan.sources[2, 1].upstream):
            with self.subTest(row=str(row)):
                before = self.rows()
                self.assert_rest_refused(self.rest_delete(row), 409, "1 dependent objects were found", before)

    def test_rule_13_400(self) -> None:
        """The rank 1 source of an active clock and its receiving port are refused with 400."""
        for row in (self.source, self.source.port):
            with self.subTest(row=str(row)):
                before = self.rows()
                self.assert_rest_refused(self.rest_delete(row), 400, self.RULE_13, before)

    def test_bulk_409_400(self) -> None:
        """A bulk deletion answers with the same status, and the rows that are free stay as well."""
        before = self.rows()
        response = self.rest_bulk_delete(self.free, self.plan.gm)
        self.assert_rest_refused(response, 409, "1 of 2 objects could not be deleted.", before)
        response = self.rest_bulk_delete(self.free_port, self.plan.sources[2, 1].upstream)
        self.assert_rest_refused(response, 409, "1 of 2 objects could not be deleted.", before)
        response = self.rest_bulk_delete(self.free_port, self.source.port)
        self.assert_rest_refused(response, 400, "1 of 2 objects could not be deleted.", before)
        self.assertEqual(self.rest_bulk_delete(self.free).status_code, 204)
        self.assertFalse(ClockNode.objects.filter(pk=self.free.pk).exists())

    def test_rule_13_bulk_400(self) -> None:
        """A selection of sources that holds a protected one is refused with 400 and names it."""
        fallback = self.make_source(self.source.port, self.plan.sources[2, 1].upstream, rank=2)
        before = self.rows()
        response: Any = self.rest_bulk_delete(fallback, self.source)
        self.assert_rest_refused(response, 400, "1 of 2 objects could not be deleted.", before)
        (error,) = response.json()["errors"]
        self.assertEqual(error["id"], self.source.pk)
        self.assertIn(self.RULE_13, error["errors"]["__all__"][0])
        self.assertEqual(self.rest_bulk_delete(fallback).status_code, 204)


class BulkOrderTest(DeletionCase):
    """A selection that can be deleted as a whole is deleted whatever the rows are called."""

    def chain(self, names: tuple[str, ...], active: bool = False) -> Plan:
        """Create a domain with a chain of clocks with these names."""
        return self.make_chain(self.make_domain(names[0]), names=names, active=active)

    def chain_ports(self, plan: Plan) -> list[TimingPort]:
        """Return the ports of a chain."""
        return list(TimingPort.objects.filter(clock__domain=plan.domain))

    def test_clocks_ui_both_name_orders(self) -> None:
        """The page deletes all clocks of an active chain."""
        for names in NAME_ORDERS:
            with self.subTest(names=names):
                response = self.page_bulk_delete(*self.chain(names, active=True).clocks)
                self.assertEqual(self.messages(response), ["Deleted 4 clocks"])
                self.assertEqual([model.objects.count() for model in MODELS[1:]], [0, 0, 0])

    def test_clocks_rest_both_name_orders(self) -> None:
        """The REST API deletes all clocks of an active chain, listed in either direction."""
        for names in NAME_ORDERS:
            for step in (1, -1):
                with self.subTest(names=names, step=step):
                    plan = self.chain(tuple(f"{name}{step}" for name in names), active=True)
                    response = self.rest_bulk_delete(*plan.clocks[::step])
                    self.assertEqual(response.status_code, 204, response.content)
                    self.assertEqual([model.objects.count() for model in MODELS[1:]], [0, 0, 0])

    def test_undeletable_selection_refused(self) -> None:
        """A selection without the clock that uses one of its clocks is refused as a whole; so it is for ports."""
        for names in NAME_ORDERS:
            plan = self.chain(names)
            gm, one, two, last = plan.clocks
            ports = [plan.sources[2, 1].port, plan.sources[3, 1].upstream]
            for rows in ([gm, one, last], ports):
                with self.subTest(names=names, model=rows[0]._meta.model_name):
                    before = self.rows()
                    self.assert_page_refused(self.page_bulk_delete(*rows), "dependent objects were found", before)
                    response = self.rest_bulk_delete(*rows)
                    self.assert_rest_refused(response, 409, f"of {len(rows)} objects could not be deleted.", before)

    def test_ports_ui_both_name_orders(self) -> None:
        """The page deletes all ports of a planned chain, and the sources with them."""
        for names in NAME_ORDERS:
            with self.subTest(names=names):
                plan = self.chain(names)
                response = self.page_bulk_delete(*self.chain_ports(plan))
                self.assertEqual(self.messages(response), ["Deleted 6 timing ports"])
                self.assertEqual([model.objects.count() for model in MODELS[2:]], [0, 0])
                self.assertEqual(plan.domain.clocks.count(), 4)

    def test_ports_rest_both_name_orders(self) -> None:
        """The REST API deletes all ports of a planned chain, and the sources with them."""
        for names in NAME_ORDERS:
            with self.subTest(names=names):
                plan = self.chain(names)
                response = self.rest_bulk_delete(*self.chain_ports(plan))
                self.assertEqual(response.status_code, 204, response.content)
                self.assertEqual([model.objects.count() for model in MODELS[2:]], [0, 0])
                self.assertEqual(plan.domain.clocks.count(), 4)
