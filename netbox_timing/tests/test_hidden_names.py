"""Names that several rows have: rows the user may not view count as not there and are never told of."""

from typing import Any

from dcim.models import Device, Interface, Site
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Model
from django.test import TestCase
from django.urls import reverse
from tenancy.models import Tenant, TenantGroup
from users.models import User

from netbox_timing.analysis.drift import compare
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.tests.csv_files import CsvFilesMixin, read_csv

PLUGIN_ROWS = ("timingdomain", "clocknode", "timingport", "timingsource")


class NameCases(CsvFilesMixin, TestCase):
    """A domain, and devices of one name at different sites."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create the domain."""
        super().setUpTestData()
        cls.domain = cls.make_domain("Metro")

    def make_twins(self, count: int, name: str = "Twin") -> list[Device]:
        """Create devices of one name, each at its own site."""
        sites = [
            Site.objects.create(name=f"{name} {number}", slug=f"{name}-{number}".lower()) for number in range(count)
        ]
        return [self.make_device(name, site=site) for site in sites]

    def make_reader(self, name: str = "reader", **limits: Any) -> User:
        """Return a user who may add and view the rows of the plugin, devices and interfaces.

        A limit is named after a model, for example ``device``, and holds the rows of it that the user
        may view; None stands for no permission at all.
        """
        user = self.make_user(name, *(f"netbox_timing.add_{model}" for model in PLUGIN_ROWS))
        models = {**dict.fromkeys(PLUGIN_ROWS, "netbox_timing"), "device": "dcim", "interface": "dcim"}
        for model, app in models.items():
            rows = limits.get(model, "all")
            if rows is not None:
                constraints = None if rows == "all" else {"pk__in": [row.pk for row in rows]}
                self.grant(user, f"{app}.view_{model}", constraints)
        return user


class HiddenNameImportTest(NameCases):
    """The CSV import with names that hidden rows have."""

    def errors(self, model: Any, row: dict[str, Any], **limits: Any) -> list[str]:
        """Return the messages of an import by a user with these limits."""
        name = f"reader {User.objects.count()}"
        return self.import_rows(model, row, user=self.make_reader(name, **limits))

    def test_devices(self) -> None:
        """No, one and two hidden devices give the same message; two visible ones are a clash."""
        row = {"domain": "Metro", "device": "Twin", "role": "t-bc"}
        answers = [self.errors(ClockNode, row, device=None)]
        one, two, three = self.make_twins(3)
        Device.objects.filter(pk__in=[two.pk, three.pk]).update(name="Other")
        answers.append(self.errors(ClockNode, row, device=None))
        Device.objects.filter(pk=two.pk).update(name="Twin")
        answers.append(self.errors(ClockNode, row, device=None))
        self.assertEqual(answers, [["Record 1 device: No device is named Twin."]] * 3)
        clash = ["Record 1 device: Several devices are named Twin."]
        self.assertEqual(self.errors(ClockNode, row, device=[one, two]), clash)
        self.assertEqual(self.errors(ClockNode, row, device=[two]), [])
        self.assertEqual(ClockNode.objects.get().device, two)

    def test_clocks(self) -> None:
        """Two hidden clocks on devices of one name read like none, in a port file and as an upstream device."""
        clocks = [self.make_clock(self.domain, device, "t-bc") for device in self.make_twins(2)]
        for clock in clocks:
            self.make_interface(clock.device, "eth1")
        row = {"domain": "Metro", "device": "Twin", "interface": "eth1", "master_only": "false"}
        unknown = "The domain has no clock on a device named %s."
        self.assertEqual(self.errors(TimingPort, row, clocknode=[]), [f"Record 1 device: {unknown % 'Twin'}"])
        self.assertEqual(
            self.errors(TimingPort, {**row, "device": "Nobody"}, clocknode=[]),
            [f"Record 1 device: {unknown % 'Nobody'}"],
        )
        clash = ["Record 1 device: Domain Metro has several clocks on devices named Twin."]
        self.assertEqual(self.errors(TimingPort, row), clash)
        self.assertEqual(self.errors(TimingPort, row, clocknode=[clocks[1]]), [])
        self.assertEqual(TimingPort.objects.get().clock, clocks[1])

        single = self.make_clock(self.domain, "Single", "t-bc")
        self.make_port(single, "eth1")
        source = {
            "domain": "Metro",
            "device": "Single",
            "rank": 1,
            "interface": "eth1",
            "upstream_device": "Twin",
            "upstream_interface": "eth1",
        }
        self.assertEqual(
            self.errors(TimingSource, source, clocknode=[single]), [f"Record 1 upstream_device: {unknown % 'Twin'}"]
        )

    def make_stack(self) -> tuple[ClockNode, list[Interface]]:
        """Create a clock on the first of three members, and ``eth1`` on the two others."""
        members = [self.make_device(f"Member {number}") for number in (1, 2, 3)]
        self.make_chassis("Stack", *members)
        clock = self.make_clock(self.domain, members[0], "t-bc")
        return clock, [self.make_interface(member, "eth1") for member in members[1:]]

    def test_chassis_interfaces(self) -> None:
        """A clash of hidden interfaces reads like an unknown name; a visible interface is taken."""
        _clock, (two, three) = self.make_stack()
        row = {"domain": "Metro", "device": "Member 1", "interface": "eth1", "master_only": "false"}
        unknown = "Record 1 interface: Neither the device nor its virtual chassis has an interface named %s."
        self.assertEqual(self.errors(TimingPort, row, interface=None), [unknown % "eth1"])
        self.assertEqual(self.errors(TimingPort, {**row, "interface": "no"}, interface=None), [unknown % "no"])
        clash = "Record 1 interface: Several members of the virtual chassis of Member 1 have an interface named eth1."
        self.assertEqual(self.errors(TimingPort, row), [clash])
        self.assertEqual(self.errors(TimingPort, row, interface=[three]), [])
        self.assertEqual(TimingPort.objects.get().interface, three)
        self.assertNotEqual(two, three)

    def test_own_interface_goes_first(self) -> None:
        """A hidden interface of the device itself is not replaced by a visible one of another member."""
        clock, others = self.make_stack()
        own = self.make_interface(clock.device, "eth1")
        row = {"domain": "Metro", "device": "Member 1", "interface": "eth1", "master_only": "false"}
        self.assertEqual(
            self.errors(TimingPort, row, interface=others[:1]),
            ["Record 1 interface: Neither the device nor its virtual chassis has an interface named eth1."],
        )
        self.assertFalse(TimingPort.objects.exists())
        self.assertEqual(self.errors(TimingPort, row), [])
        self.assertEqual(TimingPort.objects.get().interface, own)

    def test_ports(self) -> None:
        """A source file names ports; hidden ones on several members read like none, and own ports go first."""
        clock, (two, three) = self.make_stack()
        ports = [self.make_port(clock, interface) for interface in (two, three)]
        upstream = self.make_port(self.make_clock(self.domain, "GM", "t-gm", clock_class=6), "eth1")
        row = {
            "domain": "Metro",
            "device": "Member 1",
            "rank": 1,
            "interface": "eth1",
            "upstream_device": "GM",
            "upstream_interface": "eth1",
        }
        unknown = "Record 1 interface: The clock has no port on an interface named %s."
        self.assertEqual(self.errors(TimingSource, row, timingport=[upstream]), [unknown % "eth1"])
        self.assertEqual(self.errors(TimingSource, {**row, "interface": "no"}, timingport=[upstream]), [unknown % "no"])
        clash = "Record 1 interface: Several members of the virtual chassis of Member 1 have an interface named eth1."
        self.assertEqual(self.errors(TimingSource, row), [clash])
        self.make_interface(clock.device, "eth1")
        self.assertEqual(self.errors(TimingSource, row), [unknown % "eth1"])
        Interface.objects.get(device=clock.device).delete()
        self.assertEqual(self.errors(TimingSource, row, timingport=[upstream, ports[1]]), [])
        self.assertEqual(TimingSource.objects.get().port, ports[1])

    def test_addresses(self) -> None:
        """Several hidden IP addresses of one value read like none."""
        domain = self.make_domain("Partial", "g8275-2")
        clock = self.make_clock(domain, "BC", "t-bc-p")
        interface = self.make_interface(clock.device, "eth1")
        addresses = [self.make_address(interface, "10.0.0.1/32"), self.make_address(None, "10.0.0.1/32")]
        row = {
            "domain": "Partial",
            "device": "BC",
            "interface": "eth1",
            "master_only": "false",
            "ip_address": "10.0.0.1/32",
        }
        unknown = "Record 1 ip_address: Object not found: 10.0.0.%d/32"
        self.assertEqual(self.errors(TimingPort, row), [unknown % 1])
        self.assertEqual(self.errors(TimingPort, {**row, "ip_address": "10.0.0.2/32"}), [unknown % 2])
        user = self.make_reader("one address")
        self.grant(user, "ipam.view_ipaddress", {"pk": addresses[0].pk})
        with transaction.atomic():
            self.assertEqual(self.import_rows(TimingPort, row, user=user), [])
            self.assertEqual(TimingPort.objects.get().ip_address, addresses[0])
            transaction.set_rollback(True)
        self.grant(user, "ipam.view_ipaddress", {"pk": addresses[1].pk})
        self.assertEqual(
            self.import_rows(TimingPort, row, user=user),
            ["Record 1 ip_address: Several IP addresses are 10.0.0.1/32."],
        )


class HiddenNameExportTest(NameCases):
    """The export for import does not tell of hidden rows by an empty cell."""

    def cells(self, model: Any, user: User) -> list[dict[str, str]]:
        """Return the rows a user gets from the export for import of a list."""
        self.client.force_login(user)
        return read_csv(self.client.get(self.page(model, "list"), {"export": "import"}))

    def test_devices(self) -> None:
        """A device name is left out only when the user may view another device or row that has it."""
        twins = self.make_twins(2)
        clock = self.make_clock(self.domain, twins[0], "t-bc")
        for number, (seen, expected) in enumerate(((twins[:1], "Twin"), (twins, ""), (twins[1:], ""), ([], "Twin"))):
            with self.subTest(seen=len(seen), number=number):
                user = self.make_reader(f"reader {number}", device=seen)
                self.assertEqual([row["device"] for row in self.cells(ClockNode, user)], [expected])
        other = self.make_clock(self.domain, twins[1], "t-bc")
        self.make_port(clock, "eth1")
        for number, (seen_clocks, expected) in enumerate((([clock], "Twin"), ([clock, other], ""))):
            with self.subTest(clocks=len(seen_clocks)):
                user = self.make_reader(f"clock reader {number}", clocknode=seen_clocks)
                self.assertEqual([row["device"] for row in self.cells(TimingPort, user)], [expected])

    def test_chassis_interfaces(self) -> None:
        """An interface name is left out only when the user may view another member's interface that has it."""
        members = [self.make_device(f"Member {number}") for number in (1, 2, 3)]
        self.make_chassis("Stack", *members)
        clock = self.make_clock(self.domain, members[0], "t-bc")
        own, other = (self.make_interface(member, "eth1") for member in members[1:])
        self.make_port(clock, own)
        for number, (seen, expected) in enumerate((([own], "eth1"), ([own, other], ""), ([other], ""), ([], "eth1"))):
            with self.subTest(number=number):
                user = self.make_reader(f"reader {number}", interface=seen)
                self.assertEqual([row["interface"] for row in self.cells(TimingPort, user)], [expected])

    def test_tenants(self) -> None:
        """A tenant name that a hidden tenant has as well is written."""
        groups = [None, TenantGroup.objects.create(name="Group", slug="group")]
        tenants = [
            Tenant.objects.create(name="Carrier", slug=f"carrier-{number}", group=group)
            for number, group in enumerate(groups)
        ]
        TimingDomain.objects.filter(pk=self.domain.pk).update(tenant=tenants[0])
        user = self.make_reader()
        self.assertEqual([row["tenant"] for row in self.cells(TimingDomain, user)], ["Carrier"])
        self.grant(user, "tenancy.view_tenant")
        self.assertEqual([(row["name"], row["tenant"]) for row in self.cells(TimingDomain, user)], [("", "")])


class HiddenNameDriftTest(NameCases):
    """The drift check with names that hidden rows have."""

    @staticmethod
    def entry(device: str, interface: str, parent: tuple[str, str] | None = None) -> dict[str, Any]:
        """Return an entry for the domain; a parent makes it a slave."""
        found = {
            "device": device,
            "interface": interface,
            "domain_number": 24,
            "state": "slave" if parent else "master",
        }
        return found | ({"parent_device": parent[0], "parent_interface": parent[1]} if parent else {})

    def outcome(self, *entries: dict[str, Any], user: User) -> Any:
        """Return the unknown entries by position and whether something is hidden, or the refusals."""
        try:
            result = compare(self.domain, list(entries), user)
        except ValidationError as error:
            return error.messages
        return [entry.position for entry in result.unknown_entries], result.hidden_rows

    def test_devices(self) -> None:
        """Several hidden devices of one name are left out like a single hidden one; no message tells their number."""
        twins = self.make_twins(2)
        self.make_device("Alone")
        user = self.make_reader(device=[])
        self.assertEqual(self.outcome(self.entry("Alone", "eth1"), user=user), ([], True))
        self.assertEqual(self.outcome(self.entry("Twin", "eth1"), user=user), ([], True))
        self.assertEqual(self.outcome(self.entry("Nobody", "eth1"), user=user), ([1], False))
        self.assertEqual(
            self.outcome(self.entry("Twin", "eth1"), user=self.make_reader("both", device=twins)),
            ["Entry 1: several devices are named Twin."],
        )
        one = self.make_reader("one", device=twins[:1])
        self.assertEqual(self.outcome(self.entry("Twin", "eth1"), user=one), ([1], False))
        page = reverse("plugins:netbox_timing:timingdomain_drift", args=[self.domain.pk])
        self.client.force_login(user)
        response = self.client.post(
            page, {"text": '[{"device":"Twin","interface":"e","domain_number":24,"state":"other"}]'}
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "everal devices")

    def test_clocks(self) -> None:
        """Several hidden clocks on devices of one name are left out; visible ones are a clash."""
        clocks = [self.make_clock(self.domain, device, "t-bc") for device in self.make_twins(2)]
        for clock in clocks:
            self.make_port(clock, "eth1")
        entry = self.entry("Twin", "eth1")
        self.assertEqual(self.outcome(entry, user=self.make_reader("none", clocknode=[], device=[])), ([], True))
        # Whoever may view both devices is told that the name fits two devices, and nothing about clocks.
        self.assertEqual(
            self.outcome(entry, user=self.make_reader("devices", clocknode=[])),
            ["Entry 1: several devices are named Twin."],
        )
        self.assertEqual(
            self.outcome(entry, user=self.make_reader("all", device=[])),
            ["Entry 1: several clocks of the domain are on devices named Twin."],
        )
        one = self.make_reader("one", clocknode=clocks[:1])
        result = compare(self.domain, [entry], one)
        self.assertEqual([found.clock for found in result.not_judged], [clocks[0]])

    def test_chassis_interfaces(self) -> None:
        """Several hidden interfaces of a chassis are left out like a single one; a visible one is meant."""
        members = [self.make_device(f"Member {number}") for number in (1, 2, 3)]
        self.make_chassis("Stack", *members)
        clock = self.make_clock(self.domain, members[0], "t-bc")
        two, three = (self.make_interface(member, "eth1") for member in members[1:])
        self.make_port(clock, two)
        entry = self.entry("Member 1", "eth1")
        self.assertEqual(self.outcome(entry, user=self.make_reader("none", interface=[])), ([], True))
        self.assertEqual(
            self.outcome(entry, user=self.make_reader("all")),
            ["Entry 1: several members of the virtual chassis of Member 1 have an interface named eth1."],
        )
        result = compare(self.domain, [entry], self.make_reader("one", interface=[two]))
        self.assertEqual([found.clock for found in result.not_judged], [clock])
        self.assertFalse(result.hidden_rows)
        self.assertNotEqual(two, three)

    def test_entries_for_one_port(self) -> None:
        """That two names mean one hidden port, or a port of a hidden member, is not told."""
        members = [self.make_device(f"Member {number}") for number in (1, 2)]
        self.make_chassis("Stack", *members)
        clock = self.make_clock(self.domain, members[0], "t-bc")
        port = self.make_port(clock, self.make_interface(members[1], "eth1"))
        entries = [self.entry(device.name, "eth1") for device in members]
        clash = ["Entries 1, 2 name the same port."]
        self.assertEqual(self.outcome(*entries, user=self.make_reader("all")), clash)
        self.assertEqual(self.outcome(*entries, user=self.make_reader("port", timingport=[])), ([], True))
        self.assertEqual(self.outcome(*entries, user=self.make_reader("devices", device=[])), ([], True))
        user = self.make_reader("one device", device=members[:1])
        result = compare(self.domain, entries, user)
        self.assertEqual([found.entry.position for found in result.not_judged], [1])
        self.assertTrue(result.hidden_rows)
        self.assertEqual(port.clock, clock)

    def test_parents(self) -> None:
        """A clock follows its source when one of the hidden devices with the parent's name is the right one."""
        plan = self.make_chain(self.domain, active=True)
        device = plan.clocks[0].device
        twin = self.make_device("GM", site=Site.objects.create(name="Else", slug="else"))
        self.make_interface(twin, "down")
        clock = plan.clocks[1]
        entry = self.entry("BC1", "up", parent=("GM", "down"))
        limits = {"device": [clock.device], "clocknode": plan.clocks[1:]}
        result = compare(self.domain, [entry], self.make_reader("one", **limits))
        self.assertEqual([found.clock for found in result.primary], [clock])
        # Without a clock on either device named GM the parent is unknown to the plan, whoever has the name.
        moved = self.make_device("Moved")
        ClockNode.objects.filter(pk=plan.clocks[0].pk).update(device=moved)
        result = compare(self.domain, [entry], self.make_reader("two", **limits))
        self.assertEqual([found.clock for found in result.primary], [clock])
        Interface.objects.filter(device=device, name="down").update(device=moved)
        self.make_interface(device, "down")
        result = compare(self.domain, [entry], self.make_reader("three", **limits))
        self.assertEqual([found.clock for found in result.not_in_plan], [clock])


class HiddenRowsBesideTest(NameCases):
    """What other pages show beside a row, or do with a linked row the user may not view."""

    def test_search_shows_no_linked_rows(self) -> None:
        """The search page shows neither the ports of a source, nor the clock of a port, nor a tenant."""
        tenant = Tenant.objects.create(name="Carrier", slug="carrier")
        with self.indexed():
            domain = self.make_domain("Region", tenant=tenant)
            clock = self.make_clock(domain, "Region BC", "t-bc")
            port = self.make_port(clock, "region-up")
            upstream = self.make_port(self.make_clock(domain, "GM", "t-gm", clock_class=6), "eth1")
            source = self.make_source(port, upstream)
        for model, row in ((TimingDomain, domain), (TimingPort, port), (TimingSource, source)):
            with self.subTest(model=model.__name__):
                user = self.make_user(f"finder {model.__name__}", f"netbox_timing.view_{model._meta.model_name}")
                self.client.force_login(user)
                response = self.client.get(reverse("search"), {"q": "region", "obj_types": model._meta.label_lower})
                (found,) = response.context["table"].rows
                self.assertEqual(found.record.object, row)
                shown = found.record.display_attrs.values()
                self.assertEqual([value for value in shown if isinstance(value, Model)], [])
                for hidden in ("Carrier", "region-up") if model is not TimingPort else ("Carrier",):
                    self.assertNotContains(response, hidden)

    def test_hidden_tenant_is_emptied_as_by_netbox(self) -> None:
        """Saving an edit form with a hidden tenant empties it, for a domain as for NetBox's own site."""
        tenant = Tenant.objects.create(name="Carrier", slug="carrier")
        site = Site.objects.create(name="Site", slug="site", tenant=tenant)
        domain = self.make_domain("Region", tenant=tenant)
        user = self.make_reader()
        for permission in ("dcim.view_site", "dcim.change_site", "netbox_timing.change_timingdomain"):
            self.grant(user, permission)
        self.client.force_login(user)
        own = {name: getattr(domain, name) for name in ("name", "profile", "domain_number", "transport")}
        forms = (
            (site, reverse("dcim:site_edit", args=[site.pk]), {"name": "Site", "slug": "site", "status": "active"}),
            (
                domain,
                reverse("plugins:netbox_timing:timingdomain_edit", args=[domain.pk]),
                {**own, "delay_mechanism": domain.delay_mechanism},
            ),
        )
        for row, url, data in forms:
            with self.subTest(row=str(row)):
                self.assertNotContains(self.client.get(url), "Carrier")
                self.assertEqual(self.client.post(url, {**data, "tenant": tenant.pk}).status_code, 200)
                row.refresh_from_db()
                self.assertEqual(row.tenant, tenant)
                self.assertEqual(self.client.post(url, {**data, "tenant": ""}).status_code, 302)
                row.refresh_from_db()
                self.assertIsNone(row.tenant)

    def test_hidden_linked_rows_kept_by_other_ways(self) -> None:
        """An import with an ``id`` column and a PATCH request keep a hidden tenant and owner they do not name."""
        tenant = Tenant.objects.create(name="Carrier", slug="carrier")
        owner = self.make_owner()
        domain = self.make_domain("Region", tenant=tenant, owner=owner)
        user = self.make_reader()
        self.grant(user, "netbox_timing.change_timingdomain")
        self.assertEqual(self.import_rows(TimingDomain, {"id": domain.pk, "description": "Imported"}, user=user), [])
        url = reverse("plugins-api:netbox_timing-api:timingdomain-detail", args=[domain.pk])
        response = self.client.patch(url, {"comments": "Patched"}, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        domain.refresh_from_db()
        self.assertEqual((domain.description, domain.comments), ("Imported", "Patched"))
        self.assertEqual((domain.tenant, domain.owner), (tenant, owner))

    def test_hidden_owner_and_address_are_emptied(self) -> None:
        """The edit form empties a hidden owner of a clock and a hidden IP address of a port as well."""
        domain = self.make_domain("Partial", "g8275-2")
        clock = self.make_clock(domain, "BC", "t-bc-p", owner=self.make_owner())
        interface = self.make_interface(clock.device, "eth1")
        port = self.make_port(clock, interface, ip_address=self.make_address(interface, "192.0.2.1/32"))
        user = self.make_reader()
        for model in ("clocknode", "timingport"):
            self.grant(user, f"netbox_timing.change_{model}")
        self.client.force_login(user)
        for row, field in ((clock, "owner"), (port, "ip_address")):
            with self.subTest(field=field):
                url = reverse(f"plugins:netbox_timing:{row._meta.model_name}_edit", args=[row.pk])
                form = self.client.get(url).context["form"]
                self.assertIn(form[field].value(), ("", None))
                data = {name: form[name].value() for name in form.fields}
                sent = {name: value for name, value in data.items() if value not in (None, "", [])}
                self.assertEqual(self.client.post(url, sent).status_code, 302)
                row.refresh_from_db()
                self.assertIsNone(getattr(row, field))
