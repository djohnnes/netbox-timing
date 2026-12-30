"""A bulk update over REST answers an entry it cannot store as an update of that row alone does."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from core.models import Job
from django.db import transaction
from django.db.models import Model
from django.test import TestCase
from django.urls import reverse
from users.models import User

from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.tests.base import TimingObjectsMixin
from netbox_timing.tests.connections import Request, jobs_at_once

HUGE = 10**30

# Values for a field that names another row; none of them can be read as one.
ODD_ROWS: tuple[Any, ...] = (
    "abc",
    "",
    "1.5",
    True,
    0,
    -1,
    HUGE,
    str(HUGE),
    [],
    [1],
    {},
    {"nope": 1},
    {"name": "none"},
    {"id": HUGE},
    None,
)
# Values for the fields that hold no other row.
ODD_VALUES: tuple[Any, ...] = ("abc", "", "x" * 300, 1.5, True, 0, -1, HUGE, [], [1], {}, {"value": "active"}, None)
ROW_FIELDS: dict[type[Model], tuple[str, ...]] = {
    TimingDomain: ("tenant",),
    ClockNode: ("domain", "device"),
    TimingPort: ("clock", "interface", "ip_address"),
    TimingSource: ("clock", "port", "upstream"),
}
VALUE_FIELDS: dict[type[Model], tuple[str, ...]] = {
    TimingDomain: ("name", "profile"),
    ClockNode: ("status", "role"),
    TimingPort: ("master_only", "local_priority"),
    TimingSource: ("rank", "link_time_error_ns"),
}


class OddEntryTest(TimingObjectsMixin, TestCase):
    """What is sent cannot be read; the answer is that of NetBox."""

    def setUp(self) -> None:
        """Create a user and two rows of each model."""
        self.user = User.objects.create_superuser(username="planner")
        plan = self.make_chain(self.make_domain(), ("GM", "B", "C"), ("t-gm", "t-bc", "t-bc"))
        self.rows: dict[type[Model], list[Any]] = {
            TimingDomain: [plan.domain, self.make_domain("Second")],
            ClockNode: plan.clocks[:2],
            TimingPort: list(TimingPort.objects.order_by("pk")[:2]),
            TimingSource: list(plan.sources.values()),
        }

    def send(self, method: str, model: type[Model], body: Any, row: Any = None) -> Request:
        """Send an update of one row, or of several, and return it with its answer."""
        name = f"plugins-api:netbox_timing-api:{model._meta.model_name}"
        url = reverse(f"{name}-detail", args=[row.pk]) if row else reverse(f"{name}-list")
        request = Request(self.user, method, url, body)
        request()
        return request

    def entries(self) -> Iterator[tuple[str, type[Model], str, Any]]:
        """Yield every method, model and field with the odd values; all of them for PATCH, some for PUT."""
        for method in ("patch", "put"):
            for fields, values in ((ROW_FIELDS, ODD_ROWS), (VALUE_FIELDS, ODD_VALUES)):
                for model, names in fields.items():
                    for name in names:
                        for value in values if method == "patch" else values[:: len(values) // 3]:
                            yield method, model, name, value

    def stored(self) -> list[Any]:
        """Return the values of all rows of the plugin, without the time of the last change."""
        return [
            [{**row, "last_updated": None} for row in model._default_manager.order_by("pk").values()]
            for model in self.rows
        ]

    def test_single_and_bulk_agree(self) -> None:
        """The status and the text of the error are those of the update of the row alone, and nothing is stored."""
        refused = 0
        before = self.stored()
        for method, model, name, value in self.entries():
            with self.subTest(method=method, model=model.__name__, field=name, value=value):
                row, other = self.rows[model]
                body = {name: value}
                if method == "put":
                    alone = self.send("get", model, None, row).json()
                    body = {key: self.sent(entry) for key, entry in alone.items() if key in model_fields(model)} | body
                single = self.send(method, model, body, row)
                if single.status == 200:
                    # The value can be read after all, such as no address for a port.
                    self.restore(row)
                    self.assertEqual(self.send(method, model, [{"id": row.pk, **body}]).status, 200)
                    self.restore(row)
                    continue
                refused += 1
                self.assertEqual(single.status, 400, single.body)
                complete = {"id": other.pk}
                if method == "put":
                    alone = self.send("get", model, None, other).json()
                    complete |= {key: self.sent(entry) for key, entry in alone.items() if key in model_fields(model)}
                bulk = self.send(method, model, [complete, {"id": row.pk, **body}])
                self.assertEqual(bulk.status, 400, bulk.body)
                self.assertEqual(bulk.json()["errors"], [{"id": row.pk, "errors": single.json()}])
                self.assertEqual(self.stored(), before)
        self.assertGreater(refused, 150)

    @staticmethod
    def sent(value: Any) -> Any:
        """Return a value of an answer as a request writes it."""
        if isinstance(value, dict):
            return value["id"] if "id" in value else value["value"]
        return value

    @staticmethod
    def restore(row: Any) -> None:
        """Store the row as it was before."""
        values = {field.attname: getattr(row, field.attname) for field in row._meta.concrete_fields}
        type(row).objects.filter(pk=row.pk).update(**values)

    def test_entries_that_name_no_row(self) -> None:
        """An entry that is no object, has no usable ID or names a row twice is refused as NetBox does."""
        for model, (row, other) in self.rows.items():
            bodies = [
                [None],
                ["text"],
                [1],
                [[]],
                [{}],
                [{"description": "x"}],
                [{"id": None}],
                [{"id": "abc"}],
                [{"id": HUGE}],
                [{"id": [row.pk]}],
                [{"id": 0}],
                [{"id": row.pk}, {}],
                [{"id": row.pk}, {"id": 2**62}],
                [{"id": row.pk}, {"id": row.pk}],
                [{"id": row.pk}, {"id": str(row.pk)}, {"id": other.pk}],
                "text",
                {"id": row.pk},
            ]
            for method in ("patch", "put"):
                for body in bodies:
                    with self.subTest(method=method, model=model.__name__, body=body):
                        request = self.send(method, model, body)
                        self.assertEqual(request.status, 400, request.body)

    def test_ids_in_other_notations(self) -> None:
        """An ID that NetBox reads as a number names the row, and the answer keeps the order of the request."""
        for model, (row, other) in self.rows.items():
            for first, second in ((row.pk, other.pk), (str(other.pk), f"{row.pk}.0"), (float(row.pk), str(other.pk))):
                with self.subTest(model=model.__name__, ids=(first, second)):
                    request = self.send("patch", model, [{"id": first}, {"id": second}])
                    self.assertEqual(request.status, 200, request.body)
                    self.assertEqual([entry["id"] for entry in request.json()], [int(float(first)), int(float(second))])


class ParameterTest(TimingObjectsMixin, TestCase):
    """What a request wants to see in the answer changes neither the status nor the order of the rows."""

    # Each with the key that tells the rows of the answer apart.
    PARAMETERS = (
        ("", "id"),
        ("omit=id", "display"),
        ("omit=id,url", "display"),
        ("omit=display", "id"),
        ("fields=display", "display"),
        ("fields=id", "id"),
        ("fields=url,display", "display"),
        ("fields=nope", ""),
        ("brief=true", "id"),
        ("brief=true&omit=id", "display"),
        ("ordering=-id", "id"),
        ("limit=1", "id"),
    )

    def setUp(self) -> None:
        """Create a user and three rows of each model."""
        self.user = User.objects.create_superuser(username="planner")
        plan = self.make_chain(self.make_domain(), ("GM", "C", "B", "A"), ("t-gm", "t-bc", "t-bc", "t-bc"))
        domains = [plan.domain, self.make_domain("Second"), self.make_domain("Another")]
        self.rows: dict[type[Model], list[Any]] = {
            TimingDomain: domains,
            ClockNode: [plan.clocks[2], plan.clocks[0], plan.clocks[3], plan.clocks[1]],
            TimingPort: list(TimingPort.objects.order_by("-pk")[1:4]),
            TimingSource: [plan.sources[3, 1], plan.sources[2, 1], plan.sources[4, 1]],
        }
        self.changes: dict[type[Model], dict[str, Any]] = {
            TimingDomain: {"description": "Later"},
            ClockNode: {"status": "active"},
            TimingPort: {"local_priority": 7},
            TimingSource: {"link_time_error_ns": 7},
        }

    def body(self, method: str, model: type[Model], values: dict[str, Any]) -> list[dict[str, Any]]:
        """Return the entries that give all rows of a model these values."""
        entries = []
        for row in self.rows[model]:
            before = {}
            if method == "put":
                request = Request(self.user, "get", reverse(f"{self.name(model)}-detail", args=[row.pk]))
                request()
                before = {
                    key: OddEntryTest.sent(value) for key, value in request.json().items() if key in model_fields(model)
                }
            entries.append({"id": row.pk, **before, **values})
        return entries

    @staticmethod
    def name(model: type[Model]) -> str:
        """Return the first part of the names of the model's REST addresses."""
        return f"plugins-api:netbox_timing-api:{model._meta.model_name}"

    def send(self, method: str, model: type[Model], body: Any, parameters: str) -> tuple[int, Any]:
        """Send a bulk update and return the status and the data; those of the job when it runs in the background."""
        request = Request(self.user, method, f"{reverse(f'{self.name(model)}-list')}?{parameters}", body)
        with jobs_at_once():
            request()
        if "background=true" not in parameters:
            return request.status, request.json()
        self.assertEqual(request.status, 202, request.body)
        self.assertEqual(list(request.json()), ["job"])
        job = Job.objects.get(pk=request.json()["job"]["id"])
        self.assertIsNotNone(job.data, job.error)
        return job.data["status_code"], job.data["data"]

    def cases(self) -> list[tuple[str, type[Model], str, str]]:
        """Return every method, model and parameter, with and without a job in the background, and the key to read."""
        return [
            (method, model, parameters, key)
            for method in ("patch", "put")
            for model in self.rows
            for shown, key in self.PARAMETERS
            for parameters in (shown, f"{shown}&background=true")
        ]

    @contextmanager
    def case(self, method: str, model: type[Model], parameters: str) -> Iterator[None]:
        """Judge one case for itself and undo what it stores."""
        with self.subTest(method=method, model=model.__name__, parameters=parameters):
            point = transaction.savepoint()
            try:
                yield
            finally:
                transaction.savepoint_rollback(point)

    def test_rows(self) -> None:
        """The answer has status 200 and the rows in the order of the request, and all of them are stored."""
        for method, model, parameters, key in self.cases():
            with self.case(method, model, parameters):
                values = self.changes[model]
                status, data = self.send(method, model, self.body(method, model, values), parameters)
                self.assertEqual(status, 200, data)
                rows = self.rows[model]
                self.assertEqual(len(data), len(rows))
                if key:
                    expected = [row.pk if key == "id" else str(row) for row in rows]
                    self.assertEqual([entry[key] for entry in data], expected)
                stored = model._default_manager.filter(pk__in=[row.pk for row in rows]).values(*values)
                # A field the serializer leaves out is not written either, as in NetBox.
                written = "fields=" not in parameters
                self.assertEqual([entry == values for entry in stored], [written] * len(rows))

    def test_errors(self) -> None:
        """The answer has status 400 and the errors in the order of the request."""
        odd = {TimingDomain: "profile", ClockNode: "status", TimingPort: "local_priority", TimingSource: "rank"}
        for method, model, parameters, _key in self.cases():
            if "fields=" in parameters:
                continue
            with self.case(method, model, parameters):
                body = self.body(method, model, {odd[model]: "nothing"})
                status, data = self.send(method, model, body, parameters)
                self.assertEqual(status, 400, data)
                self.assertEqual([entry["id"] for entry in data["errors"]], [row.pk for row in self.rows[model]])

    def test_empty_list(self) -> None:
        """A list without entries is answered with an empty list."""
        for method, model, parameters, _key in self.cases():
            with self.case(method, model, parameters):
                self.assertEqual(self.send(method, model, [], parameters), (200, []))

    def test_unknown_row(self) -> None:
        """A row that does not exist is reported alone, whatever the answer shows."""
        for method, model, parameters, _key in self.cases():
            with self.case(method, model, parameters):
                body = [*self.body(method, model, {}), {"id": 2**62}]
                status, data = self.send(method, model, body, parameters)
                self.assertEqual((status, [entry["id"] for entry in data["errors"]]), (400, [2**62]))

    def test_order_of_storing_in_the_background(self) -> None:
        """A job turns a chain on and off again, though the names sort the clocks the wrong way round once."""
        for names in (("A1", "B1", "C1"), ("Z2", "Y2", "X2")):
            plan = self.make_chain(self.make_domain(names[0]), names, ("t-gm", "t-bc", "t-bc"))
            for status in ("active", "planned"):
                with self.subTest(names=names, status=status):
                    body = [{"id": clock.pk, "status": status} for clock in plan.clocks]
                    answer, data = self.send("patch", ClockNode, body, "background=true")
                    self.assertEqual(answer, 200, data)
                    self.assertEqual([entry["id"] for entry in data], [clock.pk for clock in plan.clocks])
                    self.assertFalse(plan.domain.clocks.exclude(status=status).exists())


def model_fields(model: type[Model]) -> set[str]:
    """Return the fields of a model that a PUT sends."""
    skipped = {"id", "created", "last_updated", "tags", "custom_field_data", "owner"}
    return {field.name for field in model._meta.concrete_fields} - skipped
