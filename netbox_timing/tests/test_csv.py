"""CSV files: the import of the four models, the names of its columns and rows, and the exports of the lists."""

import re
from typing import Any

from django.test import TestCase
from extras.models import ExportTemplate
from ipam.models import IPAddress
from tenancy.models import Tenant

from netbox_timing import tables
from netbox_timing.actions import activate
from netbox_timing.choices import (
    ClockStatusChoices,
    PrimaryReferenceChoices,
    ProfileChoices,
    RoleChoices,
    TransportChoices,
)
from netbox_timing.csv_export import import_columns
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.tests.csv_files import MODELS, UNREADABLE_NUMBERS, CsvFilesMixin, read_csv


class CsvCases(CsvFilesMixin, TestCase):
    """What the CSV tests of all models share."""

    def assert_stored(self, row: Any, **expected: Any) -> None:
        """Assert that a row holds these values; tags are given by their slugs."""
        row.refresh_from_db()
        tags = expected.pop("tags", None)
        self.assertEqual({name: getattr(row, name) for name in expected}, expected)
        if tags is not None:
            self.assertEqual(sorted(tag.slug for tag in row.tags.all()), tags)

    def assert_exports_every_column(self, model: Any, *expected: dict[str, str]) -> None:
        """Assert that the ordinary export holds every column of the table, and these cells row by row."""
        self.client.force_login(self.admin)
        response = self.client.get(self.page(model, "list"), {"export": ""})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"].split(";")[0], "text/csv")
        rows = read_csv(response)
        table = getattr(tables, f"{model.__name__}Table")(model.objects.none())
        columns = [column.header for name, column in table.columns.items() if name not in ("pk", "actions")]
        fields = {field.name for field in model._meta.fields if field.name not in ("custom_field_data",)}
        self.assertLessEqual(fields, set(table.columns.names()))
        self.assertEqual(sorted(rows[0]), sorted(columns))
        self.assertEqual([{name: row[name] for name in expected[0]} for row in rows], list(expected))


class TimingDomainCsvTest(CsvCases):
    """Import and ordinary export of domains."""

    def test_import_all_fields(self) -> None:
        """Every column of the import is stored in its field."""
        tenant = Tenant.objects.create(name="Railway", slug="railway")
        owner = self.make_owner()
        self.make_tags()
        self.make_custom_field("ring", "text", TimingDomain)
        row = {
            "name": "Metro",
            "tenant": "Railway",
            "profile": "g8275-1",
            "domain_number": "30",
            "transport": "ethernet",
            "delay_mechanism": "e2e",
            "network_limit_ns": "1000",
            "dynamic_allowance_ns": "150",
            "synce_option": "option-1",
            "description": "Metro ring",
            "comments": "First, second",
            "owner": owner.name,
            "tags": "blue,red",
            "cf_ring": "North",
        }
        self.assertEqual(import_columns(TimingDomain), list(row))
        self.assert_imported(TimingDomain, row)
        self.assert_stored(
            TimingDomain.objects.get(),
            name="Metro",
            tenant=tenant,
            profile="g8275-1",
            domain_number=30,
            transport="ethernet",
            delay_mechanism="e2e",
            network_limit_ns=1000,
            dynamic_allowance_ns=150,
            synce_option="option-1",
            description="Metro ring",
            comments="First, second",
            owner=owner,
            tags=["blue", "red"],
            custom_field_data={"ring": "North"},
        )

    def test_export(self) -> None:
        """The ordinary export downloads every column of the table."""
        self.make_domain("Metro", network_limit_ns=600, dynamic_allowance_ns=100, comments="Text")
        self.assert_exports_every_column(
            TimingDomain,
            {
                "Name": "Metro",
                "Domain number": "24",
                "Network limit (ns)": "600",
                "Dynamic allowance (ns)": "100",
                "Comments": "Text",
            },
        )


class ClockNodeCsvTest(CsvCases):
    """Import and ordinary export of clocks."""

    def test_import_all_fields(self) -> None:
        """Every column of the import is stored in its field."""
        domain = self.make_domain()
        ieee = self.make_domain("IEEE", ProfileChoices.IEEE1588_E2E)
        owner = self.make_owner()
        self.make_tags()
        self.make_custom_field("ring", "text", ClockNode)
        devices = [self.make_device(name) for name in ("BC", "OC")]
        row = {
            "domain": "Domain",
            "device": "BC",
            "status": "active",
            "role": "t-bc",
            "slave_only": "false",
            "primary_reference": "prtc-b",
            "clock_class": "165",
            "clock_accuracy": "0xFE",
            "offset_scaled_log_variance": "0xFFFF",
            "priority1": "128",
            "priority2": "100",
            "local_priority": "7",
            "performance_class": "C",
            "holdover_spec": "24 h",
            "description": "Edge",
            "comments": "Text",
            "owner": owner.name,
            "tags": "red",
            "cf_ring": "North",
        }
        slave = {
            **dict.fromkeys(row, ""),
            "domain": "IEEE",
            "device": "OC",
            "role": "ordinary",
            "slave_only": "true",
            "priority1": "200",
        }
        self.assertEqual(import_columns(ClockNode), list(row))
        self.assert_imported(ClockNode, row, slave)
        self.assert_stored(
            ClockNode.objects.get(device=devices[0]),
            domain=domain,
            status="active",
            role="t-bc",
            slave_only=False,
            primary_reference="prtc-b",
            clock_class=165,
            clock_accuracy=0xFE,
            offset_scaled_log_variance=0xFFFF,
            priority1=128,
            priority2=100,
            local_priority=7,
            performance_class="C",
            holdover_spec="24 h",
            description="Edge",
            comments="Text",
            owner=owner,
            tags=["red"],
            custom_field_data={"ring": "North"},
        )
        self.assert_stored(
            ClockNode.objects.get(device=devices[1]),
            domain=ieee,
            status="planned",
            role="ordinary",
            slave_only=True,
            priority1=200,
            clock_class=None,
            tags=[],
        )

    def test_export(self) -> None:
        """The ordinary export downloads every column of the table."""
        self.make_clock(self.make_domain(), "BC", RoleChoices.T_BC, priority2=77, holdover_spec="24 h")
        self.assert_exports_every_column(
            ClockNode, {"Domain": "Domain", "Device": "BC", "Priority 2": "77", "Holdover specification": "24 h"}
        )


class TimingPortCsvTest(CsvCases):
    """Import and ordinary export of ports."""

    def test_import_all_fields(self) -> None:
        """Every column of the import is stored in its field."""
        self.make_tags()
        self.make_custom_field("ring", "text", TimingPort)
        clocks = {
            "one": self.make_clock(self.make_domain("One", synce_option="option-1"), "One", RoleChoices.T_BC),
            "udp": self.make_clock(self.make_domain("Two", ProfileChoices.G8275_2), "Two", RoleChoices.T_BC_P),
            "p2p": self.make_clock(self.make_domain("P2P", ProfileChoices.IEEE1588_P2P), "P2P", RoleChoices.BOUNDARY),
        }
        interfaces = {name: self.make_interface(clock.device, "eth1") for name, clock in clocks.items()}
        address = self.make_address(interfaces["udp"], "10.0.0.1/32")
        row = {
            "domain": "One",
            "device": "One",
            "interface": "eth1",
            "master_only": "true",
            "local_priority": "9",
            "ip_address": "",
            "multicast_address": "01-1B-19-00-00-00",
            "log_announce_interval": "-3",
            "log_sync_interval": "-4",
            "log_min_delay_req_interval": "-4",
            "log_min_pdelay_req_interval": "",
            "delay_asymmetry_ns": "-25",
            "synce_enabled": "true",
            "synce_ql_out": "prc",
            "synce_ql_in_expected": "ssu-a",
            "tags": "blue",
            "cf_ring": "North",
        }
        empty = dict.fromkeys(row, "")
        udp = {**empty, "domain": "Two", "device": "Two", "interface": "eth1", "master_only": "no"}
        p2p = {**empty, "domain": "P2P", "device": "P2P", "interface": "eth1", "master_only": "False"}
        udp["ip_address"] = "10.0.0.1/32"
        p2p["log_min_pdelay_req_interval"] = "2"
        self.assertEqual(import_columns(TimingPort), list(row))
        self.assert_imported(TimingPort, row, udp, p2p)
        self.assert_stored(
            TimingPort.objects.get(clock=clocks["one"]),
            interface=interfaces["one"],
            master_only=True,
            local_priority=9,
            ip_address=None,
            multicast_address="01-1B-19-00-00-00",
            log_announce_interval=-3,
            log_sync_interval=-4,
            log_min_delay_req_interval=-4,
            log_min_pdelay_req_interval=None,
            delay_asymmetry_ns=-25,
            synce_enabled=True,
            synce_ql_out="prc",
            synce_ql_in_expected="ssu-a",
            tags=["blue"],
            custom_field_data={"ring": "North"},
        )
        self.assert_stored(
            TimingPort.objects.get(clock=clocks["udp"]),
            interface=interfaces["udp"],
            master_only=False,
            ip_address=address,
            synce_enabled=False,
        )
        self.assert_stored(
            TimingPort.objects.get(clock=clocks["p2p"]), master_only=False, log_min_pdelay_req_interval=2
        )

    def test_export(self) -> None:
        """The ordinary export downloads every column of the table."""
        clock = self.make_clock(self.make_domain(), "BC", RoleChoices.T_BC)
        self.make_port(clock, "eth7", master_only=True, delay_asymmetry_ns=-25)
        self.assert_exports_every_column(
            TimingPort,
            {"Interface": "eth7", "Master only": "True", "Delay asymmetry (ns)": "-25", "SyncE enabled": "False"},
        )


class TimingSourceCsvTest(CsvCases):
    """Import and ordinary export of sources."""

    def test_import_all_fields(self) -> None:
        """Every column of the import is stored in its field."""
        self.make_tags()
        self.make_custom_field("ring", "text", TimingSource)
        domain = self.make_domain()
        upstream = self.make_port(self.make_clock(domain, "Upper", RoleChoices.T_BC), "down")
        port = self.make_port(self.make_clock(domain, "Lower", RoleChoices.T_BC), "up")
        row = {
            "domain": "Domain",
            "device": "Lower",
            "rank": "2",
            "interface": "up",
            "upstream_device": "Upper",
            "upstream_interface": "down",
            "link_time_error_ns": "15",
            "tags": "blue,red",
            "cf_ring": "North",
        }
        self.assertEqual(import_columns(TimingSource), list(row))
        self.assert_imported(TimingSource, row)
        self.assert_stored(
            TimingSource.objects.get(),
            clock=port.clock,
            rank=2,
            port=port,
            upstream=upstream,
            link_time_error_ns=15,
            tags=["blue", "red"],
            custom_field_data={"ring": "North"},
        )

    def test_export(self) -> None:
        """The ordinary export downloads every column of the table."""
        self.make_chain(self.make_domain(), link_time_error_ns=15)
        self.assert_exports_every_column(TimingSource, *[{"Rank": "1", "Link time error (ns)": "15"}] * 3)


class NaturalKeyTest(CsvCases):
    """How a CSV row names clocks, ports, interfaces and addresses."""

    def port_row(self, clock: ClockNode, interface: str, **values: Any) -> dict[str, Any]:
        """Return a port row."""
        device = clock.device.name
        return {"domain": clock.domain.name, "device": device, "interface": interface, "master_only": "no", **values}

    def test_clock_by_domain_and_device(self) -> None:
        """The same device has a clock in two domains, and the pair of names picks the right one."""
        device = self.make_device("Router")
        clocks = [self.make_clock(self.make_domain(name), device, RoleChoices.T_BC) for name in ("One", "Two")]
        self.make_interface(device, "eth1")
        self.assert_imported(TimingPort, self.port_row(clocks[1], "eth1"))
        self.assertEqual(TimingPort.objects.get().clock, clocks[1])
        self.assert_import_refused(
            TimingPort,
            {**self.port_row(clocks[0], "eth1"), "domain": "Three"},
            errors=["Record 1 domain: Object not found: Three"],
        )
        self.make_device("Switch")
        self.assert_import_refused(
            TimingPort,
            {**self.port_row(clocks[0], "eth1"), "device": "Switch"},
            errors=["Record 1 device: The domain has no clock on a device named Switch."],
        )

    def test_port_columns(self) -> None:
        """A port row has the columns domain, device and interface; a clock column is refused."""
        self.assertEqual(import_columns(TimingPort)[:3], ["domain", "device", "interface"])
        self.assertNotIn("clock", import_columns(TimingPort))
        clock = self.make_clock(self.make_domain(), "Router", RoleChoices.T_BC)
        self.make_interface(clock.device, "eth1")
        row = self.port_row(clock, "eth1")
        errors = self.import_rows(TimingPort, {**row, "clock": clock.pk})
        self.assertEqual(errors, ["Record 1 : Unrecognized header: clock"])
        for column, message in (
            ("domain", "This field is required."),
            ("device", "Enter the name of the device."),
            ("interface", "This field is required."),
        ):
            missing = {name: value for name, value in row.items() if name != column}
            errors = self.import_rows(TimingPort, missing)
            self.assertEqual(len(errors), 1)
            self.assertTrue(errors[0].startswith(f"Record 1 {column}: {message}"), errors)
        self.assertFalse(TimingPort.objects.exists())

    def test_interface_own_first(self) -> None:
        """An interface of the clock's own device is taken although another member has one of the same name."""
        devices = [self.make_device(name) for name in ("Member 1", "Member 2", "Member 3")]
        interfaces = [self.make_interface(device, "eth1") for device in devices]
        self.make_chassis("Stack", *devices)
        clock = self.make_clock(self.make_domain(), devices[1], RoleChoices.T_BC)
        self.assert_imported(TimingPort, self.port_row(clock, "eth1"))
        self.assertEqual(TimingPort.objects.get().interface, interfaces[1])

    def test_interface_from_member(self) -> None:
        """An interface the own device lacks is taken from the only other member that has it."""
        devices = [self.make_device(name) for name in ("Member 1", "Member 2", "Outside")]
        self.make_chassis("Stack", *devices[:2])
        interface = self.make_interface(devices[1], "eth2")
        self.make_interface(devices[2], "eth3")
        clock = self.make_clock(self.make_domain(), devices[0], RoleChoices.T_BC)
        self.assert_imported(TimingPort, self.port_row(clock, "eth2"))
        self.assertEqual(TimingPort.objects.get().interface, interface)
        self.assert_import_refused(
            TimingPort,
            self.port_row(clock, "eth3"),
            errors=["Record 1 interface: Neither the device nor its virtual chassis has an interface named eth3."],
        )

    def test_interface_ambiguous(self) -> None:
        """A name that several other members have is refused."""
        devices = [self.make_device(name) for name in ("Member 1", "Member 2", "Member 3")]
        self.make_chassis("Stack", *devices)
        for device in devices[1:]:
            self.make_interface(device, "eth2")
        clock = self.make_clock(self.make_domain(), devices[0], RoleChoices.T_BC)
        self.assert_import_refused(
            TimingPort,
            self.port_row(clock, "eth2"),
            errors=[
                "Record 1 interface: Several members of the virtual chassis of Member 1 have an interface named eth2."
            ],
        )

    def make_twins(self, domain: TimingDomain) -> list[ClockNode]:
        """Create two clocks of a domain on two devices of the same name, at different sites."""
        site = self.make_device("Elsewhere").site
        devices = [
            self.make_device("Twin"),
            self.make_device("Twin", site=type(site).objects.create(name="Site 2", slug="site-2")),
        ]
        return [self.make_clock(domain, device, RoleChoices.T_BC) for device in devices]

    def test_ambiguous_device_names_row(self) -> None:
        """A device name that several clocks of the domain have is refused with the number of the row."""
        domain = self.make_domain()
        twins = self.make_twins(domain)
        single = self.make_clock(domain, "Single", RoleChoices.T_BC)
        port = self.make_port(single, "eth1")
        for twin in twins:
            self.make_port(twin, "eth1")
        self.make_interface(single.device, "eth2")
        message = "Domain Domain has several clocks on devices named Twin."
        self.assert_import_refused(
            TimingPort,
            self.port_row(single, "eth2"),
            self.port_row(twins[0], "eth1"),
            errors=[f"Record 2 device: {message}"],
        )
        source = {
            "domain": "Domain",
            "device": "Single",
            "rank": 1,
            "interface": "eth1",
            "upstream_device": "Twin",
            "upstream_interface": "eth1",
        }
        self.assert_import_refused(TimingSource, source, errors=[f"Record 1 upstream_device: {message}"])
        turned = {**source, "device": "Twin", "upstream_device": "Single"}
        self.assert_import_refused(TimingSource, turned, errors=[f"Record 1 device: {message}"])
        other = self.make_domain("Other")
        clock = self.make_clock(other, twins[1].device, RoleChoices.T_BC)
        self.assert_imported(TimingPort, self.port_row(clock, "eth1"))
        self.assertEqual(TimingPort.objects.get(clock=clock).interface.device, twins[1].device)
        self.assertEqual(port.clock, single)

    def test_clock_row_device_name_unique_among_devices(self) -> None:
        """A clock row needs a device name that only one device has, whether or not the devices have clocks."""
        self.make_domain()
        site = self.make_device("Twin").site
        self.make_device("Twin", site=type(site).objects.create(name="Site 2", slug="site-2"))
        single = self.make_device("Single")
        row = {"domain": "Domain", "device": "Single", "role": "t-bc"}
        self.assert_import_refused(
            ClockNode, row, {**row, "device": "Twin"}, errors=["Record 2 device: Several devices are named Twin."]
        )
        self.assert_import_refused(
            ClockNode, {**row, "device": "Nobody"}, errors=["Record 1 device: No device is named Nobody."]
        )
        self.assert_imported(ClockNode, row)
        self.assertEqual(ClockNode.objects.get().device, single)

    def test_column_names(self) -> None:
        """The columns are named after the fields; clock, port and source rows start with domain and device."""
        named_by = {
            TimingDomain: [],
            ClockNode: [],
            TimingPort: ["domain", "device"],
            TimingSource: ["domain", "device", "interface", "upstream_device", "upstream_interface"],
        }
        instead_of = {
            TimingDomain: set(),
            ClockNode: set(),
            TimingPort: {"clock"},
            TimingSource: {"clock", "port", "upstream"},
        }
        for model in MODELS:
            with self.subTest(model=model.__name__):
                columns = [column for column in import_columns(model) if column not in named_by[model]]
                fields = {field.name for field in model._meta.fields if field.editable} - {"id", "custom_field_data"}
                self.assertEqual(sorted(columns), sorted((fields | {"tags"}) - instead_of[model]))
        self.assertEqual(import_columns(ClockNode)[:2], ["domain", "device"])

    def test_update_by_id(self) -> None:
        """A row with an ID changes that row, and only in the columns of the file."""
        domain = self.make_domain()
        clocks = [self.make_clock(domain, name, RoleChoices.T_BC, priority2=5) for name in ("One", "Two")]
        port, upstream = self.make_port(clocks[0], "eth1", delay_asymmetry_ns=3), self.make_port(clocks[1], "eth1")
        source = self.make_source(port, upstream, link_time_error_ns=8)
        other = self.make_port(clocks[1], "eth2")
        free = self.make_port(clocks[0], "eth3")
        interface = self.make_interface(clocks[0].device, "eth4")
        self.assert_imported(TimingDomain, {"id": domain.pk, "name": "New", "domain_number": 31})
        self.assert_stored(domain, name="New", domain_number=31, profile="g8275-1")
        self.assert_imported(ClockNode, {"id": clocks[0].pk, "priority2": 6})
        self.assert_stored(clocks[0], priority2=6, role="t-bc", domain=domain)
        self.assert_imported(TimingPort, {"id": port.pk, "master_only": "no", "delay_asymmetry_ns": -4})
        self.assert_stored(port, delay_asymmetry_ns=-4, clock=clocks[0])
        self.assert_imported(TimingPort, {"id": free.pk, "interface": "eth4"})
        self.assert_stored(free, interface=interface, clock=clocks[0])
        self.assert_imported(TimingSource, {"id": source.pk, "upstream_interface": "eth2"})
        self.assert_stored(source, upstream=other, port=port, rank=1, link_time_error_ns=8)
        self.assertEqual([model.objects.count() for model in MODELS], [1, 2, 4, 1])

    def test_update_with_half_of_a_name(self) -> None:
        """A row with an ID cannot change the domain or the upstream device without the rest of the name."""
        clocks = [self.make_clock(self.make_domain(name), name, RoleChoices.T_BC) for name in ("One", "Two")]
        port = self.make_port(clocks[0], "eth1")
        self.assert_import_refused(
            TimingPort,
            {"id": port.pk, "domain": "Two"},
            errors=["Record 1 domain: Another domain can be given only together with the column device."],
        )
        plan = self.make_chain(self.make_domain("Chain"))
        self.assert_import_refused(
            TimingSource,
            {"id": plan.sources[3, 1].pk, "upstream_device": "GM"},
            errors=[
                "Record 1 upstream_device: Another device can be given only together with the column "
                "upstream_interface."
            ],
        )

    def test_ip_with_prefix(self) -> None:
        """An address is found by its value with the prefix length, and refused without one."""
        clock = self.make_clock(self.make_domain("UDP", ProfileChoices.G8275_2), "Router", RoleChoices.T_BC_P)
        interface = self.make_interface(clock.device, "eth1")
        self.make_address(interface, "10.0.0.1/24")
        wanted = self.make_address(interface, "10.0.0.1/32")
        for text, message in (
            ("10.0.0.1", "CIDR mask (e.g. /24) is required."),
            ("10.0.0.1/31", "Object not found: 10.0.0.1/31"),
        ):
            self.assert_import_refused(
                TimingPort,
                self.port_row(clock, "eth1", ip_address=text),
                errors=[f"Record 1 ip_address: {message}"],
            )
        self.assert_imported(TimingPort, self.port_row(clock, "eth1", ip_address="10.0.0.1/32"))
        self.assertEqual(TimingPort.objects.get().ip_address, wanted)

    def test_ip_ambiguous(self) -> None:
        """An address that several IP addresses have is refused."""
        clock = self.make_clock(self.make_domain("UDP", ProfileChoices.G8275_2), "Router", RoleChoices.T_BC_P)
        self.make_address(self.make_interface(clock.device, "eth1"), "10.0.0.1/32")
        IPAddress.objects.create(address="10.0.0.1/32")
        self.assert_import_refused(
            TimingPort,
            self.port_row(clock, "eth1", ip_address="10.0.0.1/32"),
            errors=["Record 1 ip_address: Several IP addresses are 10.0.0.1/32."],
        )

    def test_unnamed_device(self) -> None:
        """A row without a device name is refused, and the message says why such a device cannot be named."""
        domain = self.make_domain()
        clock = self.make_clock(domain, self.make_device(None), RoleChoices.T_BC)
        self.make_interface(clock.device, "eth1")
        for model, row in (
            (ClockNode, {"domain": "Domain", "device": "", "role": "t-bc"}),
            (TimingPort, {"domain": "Domain", "device": "", "interface": "eth1", "master_only": "no"}),
        ):
            errors = self.import_rows(model, row)
            self.assertEqual(len(errors), 1)
            self.assertTrue(errors[0].startswith("Record 1 device: Enter the name of the device."))
            self.assertIn("A device without a name cannot be named in a CSV file.", errors[0])
        self.assertEqual((ClockNode.objects.count(), TimingPort.objects.count()), (1, 0))

    def test_hidden_rows_reported_as_missing(self) -> None:
        """A clock or device the user may not view is answered like one that does not exist."""
        domain = self.make_domain()
        for name in ("Seen", "Secret"):
            self.make_interface(self.make_clock(domain, name, RoleChoices.T_BC).device, "eth1")
        user = self.make_user("planner", "netbox_timing.view_timingdomain", "dcim.view_interface")
        self.grant(user, "netbox_timing.add_timingport")
        self.grant(user, "netbox_timing.add_clocknode")
        self.grant(user, "netbox_timing.view_clocknode", {"device__name": "Seen"})
        self.grant(user, "dcim.view_device", {"name": "Seen"})
        row = {"domain": "Domain", "device": "Seen", "interface": "eth1", "master_only": "no"}
        for name in ("Secret", "Nobody"):
            self.assert_import_refused(
                TimingPort,
                {**row, "device": name},
                errors=[f"Record 1 device: The domain has no clock on a device named {name}."],
                user=user,
            )
            self.assert_import_refused(
                ClockNode,
                {"domain": "Domain", "device": name, "role": "t-bc"},
                errors=[f"Record 1 device: No device is named {name}."],
                user=user,
            )
        self.assert_imported(TimingPort, row, user=user)

    def test_boolean_cells(self) -> None:
        """A boolean cell takes true, yes, 1, false, no and 0 in any case; an empty master_only is refused."""
        clock = self.make_clock(self.make_domain(), "Router", RoleChoices.T_BC)
        for number, (text, stored) in enumerate(
            (("true", True), ("YES", True), ("1", True), ("False", False), ("no", False), ("0", False))
        ):
            self.make_interface(clock.device, f"eth{number}")
            self.assert_imported(TimingPort, self.port_row(clock, f"eth{number}", master_only=text))
            self.assertIs(TimingPort.objects.get(interface__name=f"eth{number}").master_only, stored)
        self.make_interface(clock.device, "last")
        for text, message in (("", "This field is required."), ("maybe", "maybe is neither true nor false.")):
            self.assert_import_refused(
                TimingPort,
                self.port_row(clock, "last", master_only=text),
                errors=[f"Record 1 master_only: {message}"],
            )

    def test_defaults(self) -> None:
        """A missing or empty cell gives a new row the default, and leaves the value of an existing row alone."""
        domain = self.make_domain("IEEE", ProfileChoices.IEEE1588_E2E)
        for name in ("Missing", "Empty"):
            self.make_interface(self.make_device(name), "eth1")
        clock_row = {"domain": "IEEE", "role": "ordinary"}
        port_row = {"domain": "IEEE", "interface": "eth1", "master_only": "no"}
        self.assert_imported(ClockNode, {**clock_row, "device": "Missing"})
        self.assert_imported(ClockNode, {**clock_row, "device": "Empty", "status": "", "slave_only": ""})
        self.assert_imported(TimingPort, {**port_row, "device": "Missing"})
        self.assert_imported(TimingPort, {**port_row, "device": "Empty", "synce_enabled": ""})
        for clock in ClockNode.objects.all():
            self.assert_stored(clock, status="planned", slave_only=False)
            self.assert_stored(clock.ports.get(), synce_enabled=False)
        clock = self.make_clock(domain, "Slave", RoleChoices.ORDINARY, slave_only=True, status="decommissioning")
        port = self.make_port(clock, synce_enabled=True)
        for cells in ({}, {"status": "", "slave_only": ""}):
            self.assert_imported(ClockNode, {"id": clock.pk, "description": "New", **cells})
            self.assert_stored(clock, status="decommissioning", slave_only=True, description="New")
        for cells in ({}, {"synce_enabled": ""}):
            self.assert_imported(TimingPort, {"id": port.pk, "delay_asymmetry_ns": 4, **cells})
            self.assert_stored(port, synce_enabled=True, delay_asymmetry_ns=4)

    def test_one_port_per_interface_and_domain(self) -> None:
        """An interface that carries a port of the domain is refused for a clock on another member of the chassis."""
        devices = [self.make_device(name) for name in ("Member 1", "Member 2")]
        self.make_chassis("Stack", *devices)
        interface = self.make_interface(devices[0], "eth1")
        domain = self.make_domain()
        clocks = [self.make_clock(domain, device, RoleChoices.T_BC) for device in devices]
        elsewhere = self.make_clock(self.make_domain("Other"), devices[1], RoleChoices.T_BC)
        self.assert_imported(TimingPort, self.port_row(clocks[0], "eth1"))
        errors = self.import_rows(TimingPort, self.port_row(clocks[1], "eth1"))
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0].startswith("Record 1 interface: "), errors)
        self.assertEqual(TimingPort.objects.get().clock, clocks[0])
        self.assert_imported(TimingPort, self.port_row(elsewhere, "eth1"))
        self.assertEqual(TimingPort.objects.get(clock=elsewhere).interface, interface)

    def assert_rule_message(self, row: Any, cells: dict[str, Any], *named: str) -> None:
        """Assert that an update of a row is refused with messages for these columns, in the file or not."""
        model = type(row)
        before = list(model.objects.order_by("pk").values())
        errors = self.import_rows(model, {"id": row.pk, **cells})
        prefixes = [f"Record 1 {name}: " if name in cells else f"Record 1 : {name}: " for name in named]
        for prefix in prefixes:
            self.assertTrue(any(error.startswith(prefix) and len(error) > len(prefix) for error in errors), errors)
        self.assertEqual(len(errors), len(named), errors)
        self.assertEqual(list(model.objects.order_by("pk").values()), before)

    def test_rule_messages_for_missing_columns(self) -> None:
        """A rule that speaks of a column the file does not have is answered with its message."""
        limits: dict[str, Any] = {"network_limit_ns": 1000, "dynamic_allowance_ns": 200}
        domain = self.make_domain("One", **limits, synce_option="option-1")
        for cells, named in (
            (
                {"profile": "g8275-2", "network_limit_ns": "", "dynamic_allowance_ns": ""},
                ("domain_number", "transport"),
            ),
            ({"dynamic_allowance_ns": ""}, ("dynamic_allowance_ns",)),
            ({"network_limit_ns": 100}, ("dynamic_allowance_ns",)),
        ):
            with self.subTest(model="domain", cells=cells):
                self.assert_rule_message(domain, cells, *named)
        peer = self.make_domain("P2P", ProfileChoices.IEEE1588_P2P)
        self.assert_rule_message(peer, {"profile": "ieee1588-e2e"}, "delay_mechanism")

        ieee = self.make_domain("IEEE", ProfileChoices.IEEE1588_E2E)
        slave = self.make_clock(ieee, "Slave", RoleChoices.ORDINARY, slave_only=True)
        timed = self.make_clock(ieee, "Timed", RoleChoices.ORDINARY, primary_reference="gnss", priority1=5)
        telecom = self.make_clock(domain, "Telecom", RoleChoices.T_BC, performance_class="D")
        self.make_clock(domain, slave.device, RoleChoices.T_BC)
        for clock, cells, named in (
            (slave, {"role": "boundary"}, ("slave_only",)),
            (slave, {"domain": "One"}, ("device",)),
            (timed, {"slave_only": "yes"}, ("primary_reference",)),
            (timed, {"domain": "One"}, ("role",)),
            (timed, {"role": "transparent"}, ("priority1",)),
            (telecom, {"role": "t-tsc"}, ("clock_class", "priority2")),
        ):
            with self.subTest(model="clock", cells=cells):
                self.assert_rule_message(clock, cells, *named)

        members = [self.make_device(name) for name in ("Member 1", "Member 2", "Member 3")]
        self.make_chassis("Stack", *members)
        first = self.make_clock(domain, members[0], RoleChoices.T_BC)
        single = self.make_clock(domain, members[1], RoleChoices.T_TSC)
        sending = self.make_port(first, "eth1", master_only=True)
        receiving = self.make_port(first, "eth2", synce_enabled=True, synce_ql_out="prc", local_priority=5)
        for port, cells, named in (
            (sending, {"device": "Member 2"}, ("master_only",)),
            (receiving, {"device": "Telecom"}, ("interface",)),
            (receiving, {"synce_enabled": "no"}, ("synce_ql_out",)),
            (receiving, {"interface": "eth1"}, ("interface",)),
        ):
            with self.subTest(model="port", cells=cells):
                self.assert_rule_message(port, cells, *named)
        self.make_port(single, "eth3")
        with self.subTest(model="port", rule="one port only"):
            self.assert_rule_message(receiving, {"device": "Member 2"}, "device")

        plan = self.make_ring(self.make_domain("Ring"))
        fallback, primary = plan.sources[2, 2], plan.sources[2, 1]
        self.make_port(plan.clocks[1], "send", master_only=True)
        for source, cells, named in (
            (fallback, {"rank": 1}, ("rank",)),
            (primary, {"device": "B"}, ("device",)),
            (primary, {"interface": "send"}, ("interface",)),
            (primary, {"upstream_device": "A", "upstream_interface": "east"}, ("upstream_interface",)),
            (primary, {"upstream_device": "B", "upstream_interface": "west"}, ("upstream_interface",)),
        ):
            with self.subTest(model="source", cells=cells):
                self.assert_rule_message(source, cells, *named)
        self.assert_imported(TimingSource, {"id": primary.pk, "rank": 3})
        self.assert_rule_message(fallback, {"rank": 1}, "upstream_interface")

    def test_accessor_refused(self) -> None:
        """A column found by its name cannot be given by another field, which would be ignored in silence."""
        device = self.make_device("Router")
        self.make_domain()
        self.assert_import_refused(
            ClockNode,
            {"domain": "Domain", "device.id": device.pk, "role": "t-bc"},
            errors=["Record 1 device: This column takes a name; id cannot be used here."],
        )


class SourceCsvTest(CsvCases):
    """The columns of a source row."""

    def test_columns(self) -> None:
        """Sources have their named columns, tags and custom fields; only domains and clocks have an owner."""
        for model in MODELS:
            self.make_custom_field(f"{model._meta.model_name}_note", "text", model)
        self.assertEqual(
            import_columns(TimingSource),
            [
                "domain",
                "device",
                "rank",
                "interface",
                "upstream_device",
                "upstream_interface",
                "link_time_error_ns",
                "tags",
                "cf_timingsource_note",
            ],
        )
        for model in MODELS:
            columns = import_columns(model)
            self.assertEqual(columns[-2:], ["tags", f"cf_{model._meta.model_name}_note"])
            self.assertEqual("owner" in columns, model in (TimingDomain, ClockNode))


class ClockCsvTest(CsvCases):
    """The status and the hexadecimal values of a clock row."""

    def test_planned_then_activate(self) -> None:
        """Clocks imported as planned become active once their sources are there."""
        self.make_domain()
        for name, interface in (("GM", "down"), ("BC", "up")):
            self.make_interface(self.make_device(name), interface)
        common = {"domain": "Domain", "status": "planned"}
        self.assert_imported(
            ClockNode,
            {**common, "device": "GM", "role": "t-gm", "primary_reference": "prtc-a"},
            {**common, "device": "BC", "role": "t-bc", "primary_reference": ""},
        )
        self.assertEqual(set(ClockNode.objects.values_list("status", flat=True)), {ClockStatusChoices.PLANNED})
        port = {"domain": "Domain", "master_only": "no"}
        self.assert_imported(
            TimingPort, {**port, "device": "GM", "interface": "down"}, {**port, "device": "BC", "interface": "up"}
        )
        self.assert_imported(
            TimingSource,
            {
                "domain": "Domain",
                "device": "BC",
                "rank": 1,
                "interface": "up",
                "upstream_device": "GM",
                "upstream_interface": "down",
            },
        )
        activate(TimingDomain.objects.get(), self.admin)
        self.assertEqual(set(ClockNode.objects.values_list("status", flat=True)), {ClockStatusChoices.ACTIVE})

    def test_active_checked(self) -> None:
        """A clock imported as active needs a reference or a source; with a reference it is imported."""
        self.make_domain()
        self.make_device("BC")
        row = {"domain": "Domain", "device": "BC", "status": "active", "role": "t-bc"}
        errors = self.import_rows(ClockNode, {**row, "primary_reference": ""})
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0].startswith("Record 1 "), errors)
        self.assertFalse(ClockNode.objects.exists())
        self.assert_imported(ClockNode, {**row, "primary_reference": PrimaryReferenceChoices.PRTC_A})
        self.assertEqual(ClockNode.objects.get().status, ClockStatusChoices.ACTIVE)

    def test_hex_and_decimal_imported(self) -> None:
        """Both notations are stored as the number; other texts and numbers out of range are refused."""
        self.make_domain("IEEE", ProfileChoices.IEEE1588_E2E)
        row = {"domain": "IEEE", "role": "boundary"}
        for name, accuracy, variance, stored in (
            ("One", "0x21", "0x4E5D", (33, 20061)),
            ("Two", "33", "20061", (33, 20061)),
            ("Three", "0xff", "0XFFFF", (255, 65535)),
            ("Four", "", "", (None, None)),
        ):
            clock = {**row, "device": name, "clock_accuracy": accuracy, "offset_scaled_log_variance": variance}
            self.make_device(name)
            self.assert_imported(ClockNode, clock)
            found = ClockNode.objects.filter(device__name=name)
            self.assertEqual(found.values_list("clock_accuracy", "offset_scaled_log_variance").get(), stored)
        self.make_device("Five")
        unreadable = "Enter a whole number in decimal or with 0x, for example 33 or 0x21."
        for field, text, message in (
            ("clock_accuracy", "0x100", "Ensure this value is less than or equal to 255."),
            *(("clock_accuracy", text, unreadable) for text in UNREADABLE_NUMBERS),
            *(("offset_scaled_log_variance", text, unreadable) for text in UNREADABLE_NUMBERS),
        ):
            with self.subTest(field=field, text=text):
                self.assert_import_refused(
                    ClockNode, {**row, "device": "Five", field: text}, errors=[f"Record 1 {field}: {message}"]
                )

    def test_export_shows_hex(self) -> None:
        """The ordinary export and the export for import write both values with 0x."""
        domain = self.make_domain("IEEE", ProfileChoices.IEEE1588_E2E)
        self.make_clock(domain, "A", RoleChoices.BOUNDARY, clock_accuracy=5, offset_scaled_log_variance=0x4E5D)
        self.client.force_login(self.admin)
        page = self.page(ClockNode, "list")
        row = read_csv(self.client.get(page, {"export": ""}))[0]
        self.assertEqual((row["Clock accuracy"], row["Offset scaled log variance"]), ("0x05", "0x4E5D"))
        row = read_csv(self.client.get(page, {"export": "import"}))[0]
        self.assertEqual((row["clock_accuracy"], row["offset_scaled_log_variance"]), ("0x05", "0x4E5D"))


class ExportOverrideTest(CsvCases):
    """The export for import on the lists, beside the exports of NetBox."""

    def setUp(self) -> None:
        """Create two rows of every model and log in."""
        self.make_chain(self.make_domain("One"), names=("GM 1", "BC 1", "TSC 1"), roles=("t-gm", "t-bc", "t-tsc"))
        self.make_domain("Two", ProfileChoices.G8275_2, transport=TransportChoices.UDP_IPV6)
        self.client.force_login(self.admin)

    def export(self, model: Any, name: str, **filters: Any) -> Any:
        """Return the answer of a list to an export of this name."""
        return self.client.get(self.page(model, "list"), {"export": name, **filters})

    def make_template(self, model: Any, name: str) -> None:
        """Create an export template for a model."""
        template = ExportTemplate.objects.create(name=name, template_code="{{ queryset.count() }} rows")
        template.object_types.add(self.object_type(model))

    def test_export_import_filtered_restricted(self) -> None:
        """The export holds the rows that match the filters of the list and that the user may view."""
        cases: tuple[tuple[Any, str, dict[str, Any], str, set[str]], ...] = (
            (TimingDomain, "name", {"profile": "g8275-2"}, "Two", {"One", "Two"}),
            (ClockNode, "device", {"role": "t-bc"}, "BC 1", {"GM 1", "BC 1", "TSC 1"}),
            (TimingPort, "device", {"device": "GM 1"}, "GM 1", {"GM 1", "BC 1", "TSC 1"}),
            (TimingSource, "device", {"device": "TSC 1"}, "TSC 1", {"BC 1", "TSC 1"}),
        )
        self.admin.config.set("csv_delimiter", "semicolon", commit=True)
        for model, column, filters, found, everything in cases:
            with self.subTest(model=model.__name__):
                self.client.force_login(self.admin)
                response = self.export(model, "import", **filters)
                self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
                self.assertEqual([row[column] for row in read_csv(response)], [found])
                self.assertEqual(list(read_csv(response)[0]), import_columns(model))
                self.assertEqual({row[column] for row in read_csv(self.export(model, "import"))}, everything)
                user = self.make_user(f"reader of {model.__name__}")
                path = {"name": "name", "device": "device__name"}[column]
                path = path if model in (TimingDomain, ClockNode) else f"clock__{path}"
                self.grant(user, f"netbox_timing.view_{model._meta.model_name}", {path: found})
                self.client.force_login(user)
                self.assertEqual({row[column] for row in read_csv(self.export(model, "import"))}, {found})

    def test_link_on_list(self) -> None:
        """Every list page has a link to its export for import, which keeps the filters of the page."""
        for model in MODELS:
            with self.subTest(model=model.__name__):
                response = self.client.get(self.page(model, "list"), {"q": "One"})
                self.assertRegex(
                    response.content.decode(), r'href="[^"]*\?(q=One&amp;export=import|export=import&amp;q=One)"'
                )

    def test_plain_and_table_unchanged(self) -> None:
        """The exports of NetBox write all columns, or those of the shown table, under their headings."""
        for model in MODELS:
            with self.subTest(model=model.__name__):
                table = getattr(tables, f"{model.__name__}Table")
                headings = {name: column.header for name, column in table(model.objects.none()).columns.items()}
                plain = list(read_csv(self.export(model, ""))[0])
                self.assertEqual(sorted(plain), sorted(v for k, v in headings.items() if k not in ("pk", "actions")))
                shown = list(read_csv(self.export(model, "table"))[0])
                default = [headings[name] for name in table.Meta.default_columns if name not in ("pk", "actions")]
                self.assertEqual(shown, default)

    def test_export_template_still_works(self) -> None:
        """An export template is rendered with the filtered rows."""
        for model, filters, expected in (
            (TimingDomain, {"profile": "g8275-2"}, "1 rows"),
            (ClockNode, {}, "3 rows"),
            (TimingPort, {}, "4 rows"),
            (TimingSource, {}, "2 rows"),
        ):
            with self.subTest(model=model.__name__):
                self.make_template(model, "Count")
                self.assertEqual(self.export(model, "Count", **filters).content.decode(), expected)

    def test_unknown_404(self) -> None:
        """An export nobody has defined answers with status 404."""
        for model in MODELS:
            for name in ("nothing", "Import", "import "):
                with self.subTest(model=model.__name__, name=name):
                    self.assertEqual(self.export(model, name).status_code, 404)

    def test_template_named_import_hidden(self) -> None:
        """An export template named import is not used; the export for import answers instead."""
        for model in MODELS:
            with self.subTest(model=model.__name__):
                self.make_template(model, "import")
                response = self.export(model, "import")
                self.assertNotIn(" rows", response.content.decode())
                self.assertEqual(list(read_csv(response)[0]), import_columns(model))

    def test_menu_leaves_out_a_template_named_import(self) -> None:
        """The menu of every list offers the other templates, and ``import`` only as the export for import."""
        for model in MODELS:
            with self.subTest(model=model.__name__):
                self.make_template(model, "import")
                self.make_template(model, "Count")
                page = self.client.get(self.page(model, "list")).content.decode()
                self.assertEqual(re.findall(r'href="\?export=(import|Count)"', page), ["import", "Count"])
