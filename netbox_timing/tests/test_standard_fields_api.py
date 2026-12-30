"""The filters and the custom field data that every model has from NetBox, on the list page and over the APIs."""

import json
import re
from datetime import UTC, datetime
from typing import Any

from core.models import ObjectChange, ObjectType
from django.urls import reverse
from extras.choices import CustomFieldTypeChoices
from extras.models import CustomField

from netbox_timing.tests.pages import PageTestCase
from netbox_timing.tests.test_standard_fields import (
    ClockRows,
    DomainRows,
    PortRows,
    SourceRows,
    StandardPages,
)


class StandardFilterTests(StandardPages):
    """One test for each filter that every filter set has, and one for the custom fields over GraphQL."""

    def assert_finds(self, name: str, value: Any, *expected: Any) -> None:
        """Assert that a filter leaves exactly these rows on the list page and in the answer of the REST API."""
        wanted = [row.pk for row in expected]
        with self.subTest(filter=name, value=value):
            page = self.client.get(self.url("list"), {name: value})
            self.assertCountEqual([row.record.pk for row in page.context["table"].rows], wanted)
            url = reverse(f"plugins-api:netbox_timing-api:{self.model._meta.model_name}-list")
            answer = self.client.get(url, {name: value}).json()
            self.assertCountEqual([row["id"] for row in answer["results"]], wanted)

    def assert_finds_times(self, name: str) -> None:
        """Assert that a filter for a time finds the rows with exactly this time, and with a lookup the later ones."""
        times = [datetime(2026, 3, day, 10, 15, 30, tzinfo=UTC) for day in (1, 2, 3)]
        for row, time in zip(self.rows, times, strict=True):
            # An update of the queryset stores the time as it is given.
            self.model.objects.filter(pk=row.pk).update(**{name: time})
        first, second, third = self.rows
        self.assert_finds(name, times[1].isoformat(), second)
        self.assert_finds(name, [times[0].isoformat(), times[2].isoformat()], first, third)
        self.assert_finds(name, datetime(2026, 3, 4, tzinfo=UTC).isoformat())
        self.assert_finds(f"{name}__gte", times[1].isoformat(), second, third)

    def test_filter_created(self) -> None:
        """The time at which a row was created finds this row."""
        self.assert_finds_times("created")

    def test_filter_last_updated(self) -> None:
        """The time at which a row was last changed finds this row."""
        self.assert_finds_times("last_updated")

    def test_filter_id(self) -> None:
        """One or more IDs find these rows, and an unknown one finds none."""
        first, second, third = self.rows
        self.assert_finds("id", second.pk, second)
        self.assert_finds("id", [first.pk, third.pk], first, third)
        self.assert_finds("id", third.pk + 1000)

    def write_in_two_requests(self) -> tuple[Any, Any, Any, Any, Any]:
        """Change the first row and create a new one with one import, and change the second row with another request.

        Returns the IDs of both requests, the changed row and the new row of the import, and the second row.
        """
        first, second, _third = self.rows
        setattr(first, *self.changed)
        self.import_lines({"id": first.pk, **self.line(first)}, {"id": "", **self.line(self.new)})
        new = self.model.objects.exclude(pk__in=[row.pk for row in self.rows]).get()
        self.edit(second, **dict([self.changed]))
        records = ObjectChange.objects.filter(changed_object_type=ObjectType.objects.get_for_model(self.model))
        imported, edited = (records.get(changed_object_id=row.pk).request_id for row in (new, second))
        self.assertNotEqual(imported, edited)
        return imported, edited, first, new, second

    def test_filter_created_by_request(self) -> None:
        """The ID of a request finds the rows it created, and not those it changed."""
        imported, edited, _changed, new, _second = self.write_in_two_requests()
        self.assert_finds("created_by_request", imported, new)
        self.assert_finds("created_by_request", edited)

    def test_filter_updated_by_request(self) -> None:
        """The ID of a request finds the rows it changed, and not those it created."""
        imported, edited, changed, _new, second = self.write_in_two_requests()
        self.assert_finds("updated_by_request", imported, changed)
        self.assert_finds("updated_by_request", edited, second)

    def test_filter_modified_by_request(self) -> None:
        """The ID of a request finds the rows it created and those it changed."""
        imported, edited, changed, new, second = self.write_in_two_requests()
        self.assert_finds("modified_by_request", imported, changed, new)
        self.assert_finds("modified_by_request", edited, second)

    def test_graphql_custom_field_data(self) -> None:
        """GraphQL returns the stored values of the custom fields, for one row and in the list."""
        types = {"note": CustomFieldTypeChoices.TYPE_TEXT, "height": CustomFieldTypeChoices.TYPE_INTEGER}
        for field, kind in types.items():
            CustomField.objects.create(name=field, type=kind).object_types.set(
                [ObjectType.objects.get_for_model(self.model)]
            )
        first, second, third = self.rows
        stored = {
            first.pk: {"note": "Rack 4", "height": 7},
            second.pk: {"note": "Rack 9", "height": None},
            third.pk: {"note": None, "height": None},
        }
        for row in self.rows:
            row.custom_field_data = stored[row.pk]
            self.store(row)
        # The query for TimingDomain is timing_domain.
        name = re.sub(r"(?<!^)(?=[A-Z])", "_", self.model.__name__).lower()
        fields = "id custom_field_data custom_fields"
        query = f"{{ {name}_list {{ {fields} }} {name}(id: {first.pk}) {{ {fields} }} }}"
        answer = self.client.post(
            reverse("graphql"), json.dumps({"query": query}), content_type="application/json"
        ).json()
        self.assertNotIn("errors", answer)
        for field in ("custom_field_data", "custom_fields"):
            with self.subTest(field=field):
                self.assertEqual({int(row["id"]): row[field] for row in answer["data"][f"{name}_list"]}, stored)
                self.assertEqual(answer["data"][name][field], stored[first.pk])


class TimingDomainStandardFilterTest(StandardFilterTests, DomainRows, PageTestCase):
    """The standard filters of the list of domains."""


class ClockNodeStandardFilterTest(StandardFilterTests, ClockRows, PageTestCase):
    """The standard filters of the list of clocks."""


class TimingPortStandardFilterTest(StandardFilterTests, PortRows, PageTestCase):
    """The standard filters of the list of ports."""


class TimingSourceStandardFilterTest(StandardFilterTests, SourceRows, PageTestCase):
    """The standard filters of the list of sources."""
