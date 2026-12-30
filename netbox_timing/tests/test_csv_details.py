"""Details of the export for import: the name of the file and when two values count as the same."""

from typing import Any

from dcim.models import Device, Site
from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from extras.models import CustomFieldChoiceSet
from tenancy.models import Tenant

from netbox_timing.csv_export import _same, export_response
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.tests.csv_files import MODELS, CsvFilesMixin, read_csv
from netbox_timing.tests.test_growth import queries


class SameValueTest(SimpleTestCase):
    """Custom field values are compared as the database compares them."""

    def test_pairs(self) -> None:
        """Numbers are the same with and without decimal places, yes and no are no numbers, and every part counts."""
        pairs: tuple[tuple[Any, Any, bool], ...] = (
            (1, 1.0, True),
            (1, True, False),
            (False, 0, False),
            (True, True, True),
            (None, None, True),
            (None, "", False),
            ("a", "b", False),
            ([], [], True),
            ([1, 2], [1, 2.0], True),
            ([1, 2], [1, 3], False),
            ([1, 2], [2, 1], False),
            ([1, 2], [1], False),
            ([1, 0], [1, False], False),
            ([1], 1, False),
            ({"a": 1, "b": [2]}, {"b": [2], "a": 1.0}, True),
            ({"a": 1, "b": 2}, {"a": 1, "b": 3}, False),
            ({"a": 1, "b": 0}, {"a": 1, "b": False}, False),
            ({"a": 1}, {"a": 1, "b": 2}, False),
            ({"a": 1, "b": 2}, {"a": 1}, False),
            ({"a": 1}, {"b": 1}, False),
            ({}, [], False),
        )
        for stored, read, expected in pairs:
            with self.subTest(stored=stored, read=read):
                self.assertIs(_same(stored, read), expected)


class FileNameTest(TestCase):
    """The file the browser stores."""

    def test_names(self) -> None:
        """The name says what the file holds, without spaces."""
        for model, name in (
            (TimingDomain, "netbox_timing_domains_import.csv"),
            (ClockNode, "netbox_clocks_import.csv"),
            (TimingPort, "netbox_timing_ports_import.csv"),
            (TimingSource, "netbox_timing_sources_import.csv"),
        ):
            with self.subTest(name=name):
                response = export_response(model.objects.none())
                self.assertEqual(response["Content-Disposition"], f'attachment; filename="{name}"')


class ExportTest(CsvFilesMixin, TestCase):
    """The content of the file and the work it takes."""

    def test_value_the_import_does_not_know(self) -> None:
        """A stored value that the import would refuse gives an empty cell."""
        self.make_domain("Metro")
        TimingDomain.objects.update(profile="gone")
        row = read_csv(export_response(TimingDomain.objects.all()))[0]
        self.assertEqual((row["profile"], row["name"], row["transport"]), ("", "Metro", "ethernet"))

    def test_custom_values(self) -> None:
        """A custom value is written as it is stored, or not at all when the import would store it in another way."""
        choices = CustomFieldChoiceSet.objects.create(name="Rings", extra_choices=[["n", "N"]])
        self.make_domain("Metro")
        for kind, value, text, options in (
            ("json", {"é": 1}, '{"é": 1}', {}),
            ("datetime", "2026-03-29T10:15:30Z", "2026-03-29T10:15:30Z", {}),
            ("date", "2026-03-29", "2026-03-29", {}),
            ("date", "20260329", None, {}),
            ("select", "n", "n", {"choice_set": choices}),
            ("select", "gone", None, {"choice_set": choices}),
        ):
            with self.subTest(kind=kind, value=value):
                field = self.make_custom_field("value", kind, TimingDomain, **options)
                TimingDomain.objects.update(custom_field_data={"value": value})
                row = read_csv(export_response(TimingDomain.objects.all()))[0]
                self.assertEqual((row["cf_value"], row["name"]), ("", "") if text is None else (text, "Metro"))
                field.delete()

    def test_own_interface_before_that_of_another_member(self) -> None:
        """The name of the device's own interface is clear, whatever interfaces the chassis has besides."""
        members = [self.make_device(name) for name in ("M1", "M2")]
        self.make_chassis("Stack", *members)
        self.make_interface(members[1], "eth1")
        self.make_port(self.make_clock(self.make_domain(), members[0], "t-bc"), "eth1")
        self.assertEqual(read_csv(export_response(TimingPort.objects.all()))[0]["interface"], "eth1")

    def add_plan(self, number: int) -> None:
        """Create a domain with a tenant, two clocks, their ports and a source, with owners and objects of their own."""
        tenant = Tenant.objects.create(name=f"Tenant {number}", slug=f"tenant-{number}")
        domain = self.make_domain(f"Domain {number}", tenant=tenant, owner=self.make_owner(f"Domain owner {number}"))
        clocks = [
            self.make_clock(domain, f"{name} {number}", role, owner=self.make_owner(f"{name} owner {number}"))
            for name, role in (("GM", "t-gm"), ("BC", "t-bc"))
        ]
        down, up = (self.make_port(clock, f"eth{number}") for clock in clocks)
        self.make_source(up, down)
        for clock in clocks:
            ClockNode.objects.filter(pk=clock.pk).update(custom_field_data={"spare": clock.device_id})

    def test_no_query_for_a_related_row(self) -> None:
        """Rows with domains, devices, interfaces and owners of their own need no more queries than one row."""
        self.make_custom_field("spare", "object", ClockNode, related_object_type=self.object_type(Device))
        self.add_plan(1)
        for model in MODELS:
            # What is read only once in a process does not count.
            self.count_queries(model)
        first = {model: self.count_queries(model) for model in MODELS}
        for number in (2, 3, 4):
            self.add_plan(number)
        for model in MODELS:
            with self.subTest(model=model.__name__):
                self.assertEqual(self.count_queries(model), first[model])

    @staticmethod
    def count_queries(model: Any) -> int:
        """Return the number of queries for the file with all rows of a model."""
        with CaptureQueriesContext(connection) as queries:
            export_response(model.objects.all())
        return len(queries)

    def test_clocks_of_other_domains(self) -> None:
        """Names that several clocks of other domains have are not read for the file of a port."""
        port = self.make_port(self.make_clock(self.make_domain("Metro"), "BC", "t-bc"))

        def rows_read() -> list[int]:
            """Return the number of rows each query for the file found."""
            return [rows for _sql, rows in queries(lambda: export_response(TimingPort.objects.filter(pk=port.pk)))]

        # What is read only once in a process does not count.
        rows_read()
        before = rows_read()
        twins = [
            self.make_device("Twin", site=Site.objects.create(name=f"Place {number}", slug=f"place-{number}"))
            for number in (1, 2)
        ]
        for name in ("One", "Two", "Three"):
            domain = self.make_domain(name)
            for twin in twins:
                self.make_clock(domain, twin, "t-bc")
        self.assertEqual(rows_read(), before)
