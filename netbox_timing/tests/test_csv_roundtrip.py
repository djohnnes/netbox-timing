"""The export for import: a file that the import reads back into the same rows, or refuses."""

import csv
import json
from io import StringIO
from typing import Any

from dcim.models import Device, Site
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from extras.choices import CustomFieldTypeChoices
from extras.models import CustomFieldChoiceSet
from ipam.models import IPAddress
from tenancy.models import Tenant, TenantGroup

from netbox_timing.actions import activate
from netbox_timing.choices import ClockStatusChoices, ProfileChoices, RoleChoices
from netbox_timing.csv_export import export_response, import_columns
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.tests.csv_files import MODELS, CsvFilesMixin, read_csv, write_csv


class RoundTripCases(CsvFilesMixin, TestCase):
    """Export rows, delete them, import the file and compare."""

    @staticmethod
    def exported(model: Any) -> str:
        """Return the export for import of all rows of a model."""
        return export_response(model.objects.all()).content.decode()

    @staticmethod
    def cells(row: Any) -> dict[str, str]:
        """Return the cells of one row by column."""
        (cells,) = read_csv(export_response(type(row).objects.filter(pk=row.pk)))
        return cells

    @staticmethod
    def name(row: Any) -> Any:
        """Return what a row is called by, without the IDs of rows of this plugin."""
        if isinstance(row, TimingDomain):
            return row.name
        if isinstance(row, ClockNode):
            return (row.domain.name, row.device_id)
        if isinstance(row, TimingPort):
            return (row.clock.domain.name, row.clock.device_id, row.interface_id)
        return (row.clock.domain.name, row.clock.device_id, row.rank)

    def stored(self, model: Any) -> dict[Any, dict[str, Any]]:
        """Return every planned value of all rows of a model by the names of the rows."""
        left_out = {"id", "created", "last_updated"}
        result = {}
        for row in model.objects.all():
            values = {}
            for field in model._meta.concrete_fields:
                if field.name not in left_out:
                    value = getattr(row, field.name)
                    values[field.name] = self.name(value) if isinstance(value, MODELS) else value
            # A custom field a row has no entry for has no value, like one that is stored as empty.
            values["custom_field_data"] = {k: v for k, v in row.custom_field_data.items() if v is not None}
            result[self.name(row)] = {**values, "tags": sorted(tag.slug for tag in row.tags.all())}
        self.assertEqual(len(result), model.objects.count())
        return result

    @staticmethod
    def delete(*models: Any) -> None:
        """Delete all rows of models; clocks are set back to planned first, so that no rule keeps them."""
        ClockNode.objects.update(status=ClockStatusChoices.PLANNED)
        for model in models:
            model.objects.all().delete()

    def assert_round_trip(self, model: Any, *deleted_first: Any) -> None:
        """Assert that all rows of a model are the same after export, deletion and import."""
        before, text = self.stored(model), self.exported(model)
        self.assertGreater(len(before), 1)
        self.delete(*deleted_first, model)
        self.assertFalse(model.objects.exists())
        self.assertEqual(self.import_text(model, text), [])
        self.assertEqual(self.stored(model), before)

    def assert_columns_equal_import(self, model: Any) -> None:
        """Assert that the header is that of the import, with a custom field and without the ID, in commas."""
        self.make_custom_field("note", "text", model)
        self.make_custom_field("hidden_note", "text", model, ui_editable="hidden")
        response = export_response(model.objects.all())
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        self.assertRegex(response["Content-Disposition"], r'^attachment; filename="netbox_\w+_import\.csv"$')
        header = next(csv.reader(StringIO(response.content.decode())))
        self.client.force_login(self.admin)
        page = self.client.get(self.page(model, "bulk_import"))
        accepted = set(page.context["fields"]) - {"id", "changelog_message"}
        self.assertEqual(len(header), len(set(header)))
        self.assertEqual(set(header), accepted)
        self.assertIn("cf_note", header)
        self.assertNotIn("cf_hidden_note", header)

    def assert_cells_empty_and_refused(self, row: Any, *empty: str, named: str) -> None:
        """Assert that exactly these cells lose their value, and that the import refuses the row for one of them.

        ``named`` is the column in the message of the import. The row stays in the file.
        """
        cells = self.cells(row)
        for column in empty:
            self.assertEqual(cells[column], "", column)
        rows = read_csv(export_response(type(row).objects.all()))
        self.assertEqual(len(rows), type(row).objects.count())
        self.assertIn(cells, rows)
        errors = self.import_rows(type(row), cells)
        self.assertTrue(any(error.startswith(f"Record 1 {named}: ") for error in errors), errors)

    def make_twin(self, device: Device) -> Device:
        """Create a second device with the name of a device, at another site."""
        site = Site.objects.get_or_create(name="Site 2", slug="site-2")[0]
        return self.make_device(device.name, site=site)

    def keep(self, row: Any) -> None:
        """Give a row two tags, an owner when it can have one, and a value in every type of custom field."""
        values = self.make_custom_fields(type(row))
        if isinstance(row, TimingDomain | ClockNode):
            row.owner = self.make_owner()
        row.custom_field_data = values
        self.store(row)
        row.tags.set(self.make_tags())

    def assert_constant_queries(self, model: Any, more: Any) -> None:
        """Assert that the export needs no further query for further rows, which ``more`` creates."""
        # The first export fills caches such as the one of the content types.
        self.exported(model)
        with CaptureQueriesContext(
            connection,
        ) as few:
            self.exported(model)
        more()
        with CaptureQueriesContext(connection) as many:
            self.exported(model)
        self.assertEqual(len(many), len(few), [query["sql"] for query in many])


class TimingDomainRoundTripTest(RoundTripCases):
    """Domains."""

    def make_rows(self) -> TimingDomain:
        """Create a domain with every field and one for each other profile."""
        tenant = Tenant.objects.create(name="Rail, North", slug="rail")
        full = self.make_domain(
            "Metro; ring",
            tenant=tenant,
            domain_number=30,
            network_limit_ns=600,
            dynamic_allowance_ns=100,
            synce_option="option-2",
            description='A "quoted" text',
            comments="# Heading\r\n\r\nOne, two\r\nthree",
        )
        self.make_domain_per_profile()
        return full

    def test_columns_equal_import(self) -> None:
        """The columns are those of the import."""
        self.make_domain()
        self.assert_columns_equal_import(TimingDomain)

    def test_round_trip(self) -> None:
        """Every planned field of every domain is the same after the import."""
        self.make_rows()
        self.assert_round_trip(TimingDomain)

    def test_unnameable_cells_empty_and_refused(self) -> None:
        """A tenant whose name another tenant has gives an empty cell and an empty name."""
        groups = [TenantGroup.objects.create(name=name, slug=name.lower()) for name in ("A", "B")]
        tenants = [
            Tenant.objects.create(name="Rail", slug=f"rail-{number}", group=group)
            for number, group in enumerate(groups)
        ]
        self.make_domain("Clear")
        domain = self.make_domain("Metro", tenant=tenants[0])
        self.assert_cells_empty_and_refused(domain, "tenant", "name", named="name")
        self.assertEqual(self.cells(TimingDomain.objects.get(name="Clear"))["name"], "Clear")

    def test_tags_custom_fields_owner_kept(self) -> None:
        """Tags, the owner and custom fields of every type are the same after the import."""
        self.make_domain("Bare")
        self.keep(self.make_domain("Full"))
        self.assert_round_trip(TimingDomain)

    def test_unclear_named_object_refused(self) -> None:
        """An owner whose name the import would read differently empties its cell and the name."""
        domain = self.make_domain("Metro", owner=self.make_owner(" Blank first"))
        self.assert_cells_empty_and_refused(domain, "owner", "name", named="name")

    def test_no_query_per_row(self) -> None:
        """More domains need no more queries."""
        self.make_rows()
        self.assert_constant_queries(
            TimingDomain,
            lambda: [
                self.make_domain(f"More {n}", tenant=Tenant.objects.create(name=f"T{n}", slug=f"t{n}"))
                for n in range(4)
            ],
        )


class ClockNodeRoundTripTest(RoundTripCases):
    """Clocks."""

    def test_columns_equal_import(self) -> None:
        """The columns are those of the import."""
        self.make_clock(self.make_domain(), "Clock", RoleChoices.T_BC)
        self.assert_columns_equal_import(ClockNode)

    def test_round_trip(self) -> None:
        """Every planned field of every clock is the same after the import."""
        domain = self.make_domain("Metro, ring")
        self.make_clock(
            domain,
            "Router; 1",
            RoleChoices.T_BC,
            primary_reference="prtc-b",
            status=ClockStatusChoices.ACTIVE,
            clock_class=165,
            priority2=0,
            local_priority=7,
            performance_class="D",
            holdover_spec="24 h, class A",
            description="Edge",
            comments="One\r\nTwo",
        )
        self.make_clock(domain, "GM", RoleChoices.T_GM, primary_reference="eprtc")
        self.make_clock(domain, "Quiet", RoleChoices.T_TC)
        ieee = self.make_domain("IEEE", ProfileChoices.IEEE1588_E2E)
        self.make_clock(ieee, "Slave", RoleChoices.ORDINARY, slave_only=True, clock_accuracy=0)
        self.make_clock(ieee, Device.objects.get(name="GM"), RoleChoices.GRANDMASTER, offset_scaled_log_variance=1)
        self.assert_round_trip(ClockNode)

    def test_unnameable_cells_empty_and_refused(self) -> None:
        """A device without a name, and one whose name another device has, give an empty device cell."""
        domain = self.make_domain()
        unnamed = self.make_clock(domain, self.make_device(None), RoleChoices.T_BC)
        twin = self.make_clock(domain, "Twin", RoleChoices.T_BC)
        self.assertEqual(self.cells(twin)["device"], "Twin")
        self.make_twin(twin.device)
        for clock in (unnamed, twin):
            self.assert_cells_empty_and_refused(clock, "device", named="device")
            self.assertEqual(self.cells(clock)["domain"], "Domain")

    def test_tags_custom_fields_owner_kept(self) -> None:
        """Tags, the owner and custom fields of every type are the same after the import."""
        domain = self.make_domain()
        self.make_clock(domain, "Bare", RoleChoices.T_BC)
        self.keep(self.make_clock(domain, "Full", RoleChoices.T_BC))
        self.assert_round_trip(ClockNode)

    def test_unclear_named_object_refused(self) -> None:
        """An owner whose name the import would read differently empties its cell and the device."""
        clock = self.make_clock(self.make_domain(), "Clock", RoleChoices.T_BC, owner=self.make_owner("Blank last "))
        self.assert_cells_empty_and_refused(clock, "owner", "device", named="device")

    def test_status_written_as_stored(self) -> None:
        """The status cell holds the stored value of each of the three states."""
        domain = self.make_domain()
        for status in ClockStatusChoices.values():
            clock = self.make_clock(domain, status, RoleChoices.T_BC, primary_reference="prtc-a", status=status)
            self.assertEqual(self.cells(clock)["status"], status)

    def test_active_follower_refused_unedited(self) -> None:
        """An active clock without a reference is refused in an empty plan, and imported once it is planned."""
        plan = self.make_chain(self.make_domain(), active=True)
        rows = read_csv(export_response(ClockNode.objects.filter(pk__in=[clock.pk for clock in plan.clocks])))
        self.delete(TimingSource, TimingPort, ClockNode)
        by_device = {row["device"]: row for row in rows}
        self.assertEqual({row["status"] for row in rows}, {"active"})
        self.assert_imported(ClockNode, by_device["GM"])
        errors = self.import_rows(ClockNode, by_device["BC1"])
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0].startswith("Record 1 "), errors)
        self.assertEqual(ClockNode.objects.count(), 1)
        self.assert_imported(ClockNode, {**by_device["BC1"], "status": "planned"})

    def test_no_query_per_row(self) -> None:
        """More clocks need no more queries."""
        domain = self.make_domain()
        self.make_clock(domain, "First", RoleChoices.T_BC)
        self.assert_constant_queries(
            ClockNode, lambda: [self.make_clock(domain, f"More {n}", RoleChoices.T_BC) for n in range(4)]
        )


class TimingPortRoundTripTest(RoundTripCases):
    """Ports."""

    def test_columns_equal_import(self) -> None:
        """The columns are those of the import."""
        self.make_port(self.make_clock(self.make_domain(), "Clock", RoleChoices.T_BC))
        self.assert_columns_equal_import(TimingPort)

    def test_round_trip(self) -> None:
        """Every planned field of every port is the same, also on another member of the virtual chassis."""
        devices = [self.make_device(name) for name in ("Member 1", "Member 2")]
        self.make_chassis("Stack", *devices)
        clock = self.make_clock(self.make_domain("One", synce_option="option-1"), devices[0], RoleChoices.T_BC)
        self.make_port(
            clock,
            "Ethernet1/1, left",
            master_only=True,
            local_priority=1,
            multicast_address="01-80-C2-00-00-0E",
            delay_asymmetry_ns=-25,
            synce_enabled=True,
            synce_ql_out="ssu-b",
            synce_ql_in_expected="prc",
        )
        self.make_port(clock, self.make_interface(devices[1], "Ethernet2/1"))
        for number, (transport, address) in enumerate((("udp-ipv4", "10.0.0.1/32"), ("udp-ipv6", "2001:db8::1/64"))):
            domain = self.make_domain(f"UDP {number}", ProfileChoices.G8275_2, transport=transport)
            packet = self.make_clock(domain, devices[1], RoleChoices.T_BC_P)
            interface = self.make_interface(devices[1], "Loopback0", "virtual")
            self.make_port(packet, interface, ip_address=self.make_address(interface, address), log_announce_interval=0)
        p2p = self.make_domain("P2P", ProfileChoices.IEEE1588_P2P)
        self.make_port(self.make_clock(p2p, "Switch", RoleChoices.BOUNDARY), log_min_pdelay_req_interval=-128)
        self.assert_round_trip(TimingPort)

    def test_unnameable_cells_empty_and_refused(self) -> None:
        """An interface the import would not find, and an unclear device, give an empty cell."""
        devices = [self.make_device(name) for name in ("Member 1", "Member 2", "Member 3")]
        self.make_chassis("Stack", *devices)
        clock = self.make_clock(self.make_domain(), devices[0], RoleChoices.T_BC)
        several = self.make_port(clock, self.make_interface(devices[1], "eth1"))
        covered = self.make_port(clock, self.make_interface(devices[1], "eth2"))
        for port in (several, covered):
            self.assertEqual(self.cells(port)["interface"], port.interface.name)
        self.make_interface(devices[2], "eth1")
        self.make_interface(devices[0], "eth2")
        for port in (several, covered):
            self.assert_cells_empty_and_refused(port, "interface", named="interface")
            self.assertEqual(self.cells(port)["device"], "Member 1")
        unnamed = self.make_clock(clock.domain, self.make_device(None), RoleChoices.T_BC)
        self.assert_cells_empty_and_refused(self.make_port(unnamed), "device", named="device")

    def test_device_name_is_judged_within_the_domain(self) -> None:
        """A name two devices have is written while only one of them has a clock in the domain."""
        clock = self.make_clock(self.make_domain(), "Twin", RoleChoices.T_BC)
        port = self.make_port(clock)
        twin = self.make_twin(clock.device)
        self.make_clock(self.make_domain("Other"), twin, RoleChoices.T_BC)
        self.assertEqual(self.cells(port)["device"], "Twin")
        self.make_clock(clock.domain, twin, RoleChoices.T_BC)
        self.assert_cells_empty_and_refused(port, "device", named="device")

    def test_tags_custom_fields_owner_kept(self) -> None:
        """Tags and custom fields of every type are the same after the import; a port has no owner."""
        clock = self.make_clock(self.make_domain(), "Clock", RoleChoices.T_BC)
        self.make_port(clock, "bare")
        self.keep(self.make_port(clock, "full"))
        self.assertNotIn("owner", import_columns(TimingPort))
        self.assert_round_trip(TimingPort)

    def test_unclear_named_object_refused(self) -> None:
        """An address that another IP address has as well empties its cell and the device."""
        clock = self.make_clock(self.make_domain("UDP", ProfileChoices.G8275_2), "Clock", RoleChoices.T_BC_P)
        interface = self.make_interface(clock.device, "eth1")
        port = self.make_port(clock, interface, ip_address=self.make_address(interface, "10.0.0.1/32"))
        IPAddress.objects.create(address="10.0.0.1/24")
        self.assertEqual((self.cells(port)["ip_address"], self.cells(port)["device"]), ("10.0.0.1/32", "Clock"))
        IPAddress.objects.create(address="10.0.0.1/32")
        self.assert_cells_empty_and_refused(port, "ip_address", "device", named="device")

    def test_no_query_per_row(self) -> None:
        """More ports on more clocks and chassis need no more queries."""
        domain = self.make_domain("UDP", ProfileChoices.G8275_2)

        def add(number: int) -> None:
            """Create a chassis with a clock and a port on its other member."""
            devices = [self.make_device(f"Member {number}.{member}") for member in (1, 2)]
            self.make_chassis(f"Stack {number}", *devices)
            interface = self.make_interface(devices[1], "eth1")
            clock = self.make_clock(domain, devices[0], RoleChoices.T_BC_P)
            self.make_port(clock, interface, ip_address=self.make_address(interface, f"10.0.0.{number}/32"))

        add(1)

        def add_more() -> None:
            """Create four more of them."""
            for number in range(2, 6):
                add(number)

        self.assert_constant_queries(TimingPort, add_more)


class TimingSourceRoundTripTest(RoundTripCases):
    """Sources."""

    def test_columns_equal_import(self) -> None:
        """The columns are those of the import."""
        self.make_chain(self.make_domain())
        self.assert_columns_equal_import(TimingSource)

    def test_round_trip(self) -> None:
        """Every planned field of every source is the same after the import."""
        self.make_ring(self.make_domain("Ring"))
        self.make_chain(self.make_domain("Chain"), names=("G", "H", "I", "J"), link_time_error_ns=0)
        self.assert_round_trip(TimingSource)

    def test_unnameable_cells_empty_and_refused(self) -> None:
        """A receiving or upstream interface the import would not find gives an empty cell."""
        plan = self.make_chain(self.make_domain())
        members = [self.make_device(name) for name in ("Member 1", "Member 2", "Member 3")]
        self.make_chassis("Stack", *members)
        clock = self.make_clock(plan.domain, members[0], RoleChoices.T_BC)
        port = self.make_port(clock, self.make_interface(members[1], "eth1"))
        receiving = self.make_source(port, self.make_port(plan.clocks[1], "more"))
        sending = self.make_source(self.make_port(plan.clocks[2], "more"), port, rank=2)
        self.assertEqual(self.cells(receiving)["interface"], "eth1")
        self.make_interface(members[2], "eth1")
        self.assert_cells_empty_and_refused(receiving, "interface", named="interface")
        self.assert_cells_empty_and_refused(sending, "upstream_interface", named="upstream_interface")
        self.assertEqual(self.cells(sending)["upstream_device"], "Member 1")

    def test_tags_custom_fields_owner_kept(self) -> None:
        """Tags and custom fields of every type are the same after the import; a source has no owner."""
        self.keep(self.make_chain(self.make_domain()).sources[2, 1])
        self.assertNotIn("owner", import_columns(TimingSource))
        self.assert_round_trip(TimingSource)

    def test_unclear_device_refused(self) -> None:
        """A device name that several clocks of the domain have gives an empty cell in the rows that need it."""
        plan = self.make_chain(self.make_domain())
        self.make_clock(plan.domain, self.make_twin(plan.clocks[1].device), RoleChoices.T_BC)
        self.assert_cells_empty_and_refused(plan.sources[2, 1], "device", named="device")
        self.assert_cells_empty_and_refused(plan.sources[3, 1], "upstream_device", named="upstream_device")
        self.assertEqual(self.cells(plan.sources[4, 1])["upstream_device"], "BC2")
        self.assertEqual(self.cells(plan.sources[3, 1])["device"], "BC2")

    def test_no_query_per_row(self) -> None:
        """More sources need no more queries."""
        self.make_chain(self.make_domain())
        self.assert_constant_queries(
            TimingSource, lambda: self.make_ring(self.make_domain("Ring"), names=("G", "H", "I", "J"))
        )


class CustomFieldRoundTripTest(RoundTripCases):
    """Custom field values the import would not read back exactly."""

    def assert_unclear_values_refused(self, row: Any, refusing: str) -> None:
        """Assert that every unclear value empties its cell and the refusing cell, and that a clear one does not."""
        model = type(row)
        device_type = {"related_object_type": self.object_type(Device)}
        self.make_custom_field("note", "text", model)
        self.make_custom_field("target", "object", model, **device_type)
        self.make_custom_field("targets", "multiobject", model, **device_type)
        self.make_custom_field("fixed", "text", model, ui_editable="no", default="Usual")
        twin = self.make_device("Same name")
        self.make_twin(twin)
        clear = {"note": "Text", "target": twin.pk, "targets": [twin.pk], "fixed": "Usual"}
        gone = max(Device.objects.values_list("pk", flat=True)) + 1000
        model.objects.filter(pk=row.pk).update(custom_field_data=clear)
        row.refresh_from_db()
        cells = self.cells(row)
        written = [cells[name] for name in ("cf_note", "cf_target", "cf_targets")]
        self.assertEqual(written, ["Text", str(twin.pk), str(twin.pk)])
        self.assertNotEqual(cells[refusing], "")
        for name, value in (("note", " Text"), ("target", gone), ("targets", [twin.pk, gone])):
            with self.subTest(name=name):
                model.objects.filter(pk=row.pk).update(custom_field_data={**clear, name: value})
                row.refresh_from_db()
                self.assert_cells_empty_and_refused(row, f"cf_{name}", refusing, named=refusing)
        with self.subTest(name="fixed"):
            model.objects.filter(pk=row.pk).update(custom_field_data={**clear, "fixed": "Special"})
            row.refresh_from_db()
            self.assert_cells_empty_and_refused(row, refusing, named=refusing)

    def test_unclear_custom_value_refused_dom(self) -> None:
        """A domain with an unclear value has an empty name cell."""
        self.assert_unclear_values_refused(self.make_domain(), "name")

    def test_unclear_custom_value_refused_clk(self) -> None:
        """A clock with an unclear value has an empty device cell."""
        self.assert_unclear_values_refused(self.make_clock(self.make_domain(), "Clock", RoleChoices.T_BC), "device")

    def test_unclear_custom_value_refused_prt(self) -> None:
        """A port with an unclear value has an empty device cell."""
        clock = self.make_clock(self.make_domain(), "Clock", RoleChoices.T_BC)
        self.assert_unclear_values_refused(self.make_port(clock), "device")

    def test_unclear_custom_value_refused_src(self) -> None:
        """A source with an unclear value has an empty device cell."""
        self.assert_unclear_values_refused(self.make_chain(self.make_domain()).sources[2, 1], "device")


class CustomFieldValueTest(RoundTripCases):
    """Every type of custom field with ordinary, empty and odd values, in all four models."""

    def values(self) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
        """Return the values the import reads back and those it would change.

        Each entry has a type, a stored value and options of the custom field. An entry of the first
        list can have a fourth part: the same value in the writing in which the import stores it.
        """
        choices = {
            "choice_set": CustomFieldChoiceSet.objects.create(name="Rings", extra_choices=[["n", "N"], ["s", "S"]])
        }
        devices = {"related_object_type": self.object_type(Device)}
        # NetBox lists devices by name, so the second one comes first.
        last, first = self.make_device("Z target").pk, self.make_device("A target").pk
        gone = last + 100000
        moment = "2026-03-29T10:15:30"
        json_values: tuple[Any, ...] = ({}, [], 0, 1.0, False, "Text", "1", "null", " x ", None)
        kept: list[tuple[Any, ...]] = [
            *(("text", value, {}) for value in ("Text", "0", "null", "[]", '=1+1, "a"; b\tc', None)),
            ("text", None, {"default": "Usual"}),
            *(("longtext", value, {}) for value in ("One\n\nTwo", "One\r\nTwo", None)),
            ("longtext", None, {"default": "Usual"}),
            *(("integer", value, {}) for value in (0, -7, 10**12, None)),
            ("integer", None, {"default": 5}),
            *(("decimal", value, {}) for value in (12.5, -0.0001, None)),
            ("decimal", 100, {}, 100.0),
            ("decimal", 0, {}, 0.0),
            ("decimal", None, {"default": 5}),
            *(("boolean", value, {}) for value in (True, False, None)),
            ("boolean", None, {"default": True}),
            *(("date", value, {}) for value in ("2026-03-29", None)),
            ("date", None, {"default": "2026-01-01"}),
            *(("datetime", value, {}) for value in (f"{moment}+00:00", f"{moment}.250000+02:00", None)),
            ("datetime", f"{moment}Z", {}, f"{moment}+00:00"),
            ("datetime", None, {"default": f"{moment}+00:00"}),
            *(("url", value, {}) for value in ("https://timing.example/a?b=1,2#c", None)),
            ("url", None, {"default": "https://timing.example/"}),
            *(("json", value, {}) for value in json_values),
            ("json", {"a": [0, False, None, "", {}, []], "é": 1.5}, {}),
            ("json", None, {"default": {"a": 1}}),
            *(("select", value, choices) for value in ("s", None)),
            ("select", None, {**choices, "default": "n"}),
            *(("multiselect", value, choices) for value in (["n"], ["s", "n"], None)),
            ("multiselect", None, {**choices, "default": ["n"]}),
            *(("object", value, devices) for value in (last, None)),
            ("object", None, {**devices, "default": first}),
            *(("multiobject", value, devices) for value in ([last], [first, last], None)),
            ("multiobject", None, {**devices, "default": [first]}),
            # A field without a cell gets its default.
            ("text", "Usual", {"default": "Usual", "ui_editable": "no"}),
            ("json", {}, {"default": {}, "ui_editable": "hidden"}),
            ("integer", None, {"ui_editable": "hidden"}),
        ]
        changed: list[tuple[Any, ...]] = [
            *(("text", value, {}) for value in ("", " ", " Text", "Text\n")),
            ("text", "", {"default": "Usual"}),
            *(("longtext", value, {}) for value in ("", "\n", "Text\n")),
            ("integer", "", {}),
            *(("decimal", value, {}) for value in ("", "12.5", 0.00001)),
            *(("boolean", value, {}) for value in ("", 0, 1)),
            *(("date", value, {}) for value in ("", "20260329")),
            *(("datetime", value, {}) for value in ("", moment)),
            *(("url", value, {}) for value in ("", "timing.example")),
            ("json", "", {}),
            *(("select", value, choices) for value in ("", "gone")),
            *(("multiselect", value, choices) for value in ("", [], ["n", "gone"])),
            *(("object", value, devices) for value in ("", gone)),
            *(("multiobject", value, devices) for value in ("", [], [gone], [last, first], [last, last])),
            ("text", "", {"ui_editable": "no"}),
            ("text", None, {"default": "Usual", "ui_editable": "no"}),
            ("multiselect", [], {**choices, "ui_editable": "hidden"}),
            ("boolean", 0, {"default": False, "ui_editable": "hidden"}),
        ]
        types = set(CustomFieldTypeChoices.values())
        self.assertEqual({entry[0] for entry in kept}, types)
        self.assertEqual({entry[0] for entry in changed}, types)
        return kept, changed

    def assert_values_kept_or_refused(self, row: Any, refusing: str) -> None:
        """Assert that a row comes back with exactly its custom field values, or is refused by the import."""
        model = type(row)
        rows = model.objects.filter(pk=row.pk)
        kept, changed = self.values()
        clear: dict[str, Any] = {}
        expected: dict[str, Any] = {}
        for number, (field_type, value, options, *written) in enumerate(kept):
            name = f"kept_{number}"
            self.make_custom_field(name, field_type, model, **options)
            clear[name], expected[name] = value, written[0] if written else value
        for number, (field_type, _value, options) in enumerate(changed):
            self.make_custom_field(f"changed_{number}", field_type, model, **options)
            clear[f"changed_{number}"] = expected[f"changed_{number}"] = options.get("default")
        for number, (field_type, value, options) in enumerate(changed):
            with self.subTest(type=field_type, value=value, options=options):
                rows.update(custom_field_data={**clear, f"changed_{number}": value})
                cells = self.cells(rows.get())
                self.assertEqual(cells.get(f"cf_changed_{number}", ""), "")
                self.assertEqual(cells[refusing], "")
                errors = self.import_rows(model, cells)
                self.assertTrue(any(error.startswith(f"Record 1 {refusing}: ") for error in errors), errors)
        # The changed values are null or the default now, and the row has a cell for each of them.
        rows.update(custom_field_data=clear)
        cells = self.cells(rows.get())
        self.assertNotEqual(cells[refusing], "")
        self.delete(model)
        self.assert_imported(model, cells)
        stored = model.objects.get().custom_field_data
        for name, value in expected.items():
            with self.subTest(name=name):
                # As text, because Python takes 1, 1.0 and True as equal.
                self.assertEqual(json.dumps(stored.get(name)), json.dumps(value))

    def test_custom_values_dom(self) -> None:
        """Domains."""
        self.assert_values_kept_or_refused(self.make_domain(), "name")

    def test_custom_values_clk(self) -> None:
        """Clocks."""
        self.assert_values_kept_or_refused(self.make_clock(self.make_domain(), "Clock", RoleChoices.T_BC), "device")

    def test_custom_values_prt(self) -> None:
        """Ports."""
        clock = self.make_clock(self.make_domain(), "Clock", RoleChoices.T_BC)
        self.assert_values_kept_or_refused(self.make_port(clock), "device")

    def test_custom_values_src(self) -> None:
        """Sources."""
        source = self.make_chain(self.make_domain()).sources[2, 1]
        TimingSource.objects.exclude(pk=source.pk).delete()
        self.assert_values_kept_or_refused(source, "device")

    def test_empty_values_stored_through_rest(self) -> None:
        """An empty text or list that REST has stored is not lost without a message."""
        choices = CustomFieldChoiceSet.objects.create(name="Rings", extra_choices=[["n", "N"]])
        fields: dict[str, dict[str, Any]] = {"text": {}, "json": {}, "multiselect": {"choice_set": choices}}
        for name, options in fields.items():
            self.make_custom_field(name, name, TimingDomain, **options)
        given: dict[str, Any] = {"text": "", "json": "", "multiselect": []}
        self.client.force_login(self.admin)
        for name, value in given.items():
            with self.subTest(name=name):
                domain = {"name": name, "profile": "g8275-1", "domain_number": 24, "transport": "ethernet"}
                answer = self.client.post(
                    "/api/plugins/timing/domains/",
                    {**domain, "delay_mechanism": "e2e", "custom_fields": {name: value}},
                    content_type="application/json",
                )
                self.assertEqual(answer.status_code, 201, answer.content)
                row = TimingDomain.objects.get(name=name)
                self.assertEqual(row.custom_field_data[name], value)
                self.assert_cells_empty_and_refused(row, "name", f"cf_{name}", named="name")

    def test_empty_text_in_nullable_column(self) -> None:
        """An empty text in a column of the plugin that is otherwise null is not turned into null."""
        domain = self.make_domain()
        TimingDomain.objects.update(synce_option="")
        domain.refresh_from_db()
        self.assert_cells_empty_and_refused(domain, "name", "synce_option", named="name")


class WholePlanTest(RoundTripCases):
    """Export and import of a whole plan."""

    def import_plan(self) -> dict[Any, dict[Any, dict[str, Any]]]:
        """Export a plan, delete it, import it as the documentation says and return what was stored before."""
        self.keep(self.make_domain("Metro", network_limit_ns=1100, dynamic_allowance_ns=200, synce_option="option-1"))
        self.make_ring(TimingDomain.objects.get(name="Metro"), active=True)
        self.make_clock(TimingDomain.objects.get(name="Metro"), "Lonely", RoleChoices.T_BC)
        packet = self.make_domain("Packet", ProfileChoices.G8265_1)
        self.make_chain(
            packet,
            names=("PM", "PS"),
            roles=(RoleChoices.PACKET_MASTER, RoleChoices.PACKET_SLAVE),
            performance_class=None,
        )
        before = {model: self.stored(model) for model in MODELS}
        files = {model: self.exported(model) for model in MODELS}
        rows = list(csv.DictReader(StringIO(files[ClockNode], newline="")))
        active = [(row["domain"], row["device"]) for row in rows if row["status"] == "active"]
        self.assertEqual(len(active), 4)
        for row in rows:
            if row["status"] == "active" and not row["primary_reference"]:
                row["status"] = "planned"
        self.delete(*reversed(MODELS))
        files[ClockNode] = write_csv(rows)
        for model in MODELS:
            self.assertEqual(self.import_text(model, files[model]), [])
        for domain in TimingDomain.objects.all():
            devices = [device for name, device in active if name == domain.name]
            clocks = ClockNode.objects.filter(domain=domain, device__name__in=devices, status="planned")
            if ids := list(clocks.values_list("pk", flat=True)):
                activate(domain, self.admin, ids)
        return before

    def test_import_order_then_activate(self) -> None:
        """Domains, clocks, ports and sources are imported in this order; activated, the plan is as before."""
        before = self.import_plan()
        for model in MODELS:
            with self.subTest(model=model.__name__):
                self.assertEqual(self.stored(model), before[model])

    def test_planned_clock_without_source_stays_planned(self) -> None:
        """Only the clocks that were active are active again."""
        self.import_plan()
        states = dict(ClockNode.objects.values_list("device__name", "status"))
        planned = {name for name, status in states.items() if status == ClockStatusChoices.PLANNED}
        self.assertEqual(planned, {"Lonely", "PM", "PS"})
        self.assertEqual({states[name] for name in ("GM", "A", "B", "C")}, {ClockStatusChoices.ACTIVE})
