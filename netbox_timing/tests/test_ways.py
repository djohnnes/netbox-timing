"""Every rule through every way in: validation, pages, CSV import, REST API and deletion.

A rule is described once, by the requests it refuses and the nearest ones it accepts. Each way in
sends the same requests to the real page or address. A refused request has to be answered with the
message of the rule and of nothing else, and leaves every row as it is; the accepted one is stored.
"""

import json
import re
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from queue import Queue
from threading import Thread
from time import monotonic, sleep
from typing import Any

from core.models import ObjectChange
from django.contrib.messages import get_messages
from django.db import connection, transaction
from django.db.models import Model
from django.test import Client, TestCase, TransactionTestCase
from tenancy.models import Tenant
from users.models import User
from utilities.views import get_action_url

from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.profiles import CLOCK_ATTRIBUTES, INTERVAL_FIELDS
from netbox_timing.tests.base import TimingObjectsMixin
from netbox_timing.tests.client import RequestsMixin, refusals
from netbox_timing.tests.connections import CommittedRowsMixin

type Values = dict[str, Any]
type Errors = dict[str, list[str]]
# Writes values to a row, or to a new row of a model, and returns the messages of a refusal by field.
type Writer = Callable[[Any, Values], Errors]

MODELS = (TimingDomain, ClockNode, TimingPort, TimingSource)

# The key under which NetBox reports an error that belongs to no field.
ROW = "__all__"

# The fields the bulk edit pages offer, as far as a rule is about them.
BULK_EDIT_FIELDS: dict[type[Model], set[str]] = {
    TimingDomain: {
        "profile",
        "transport",
        "delay_mechanism",
        "domain_number",
        "network_limit_ns",
        "dynamic_allowance_ns",
        "synce_option",
    },
    ClockNode: {"status", "role", "slave_only", "primary_reference", "performance_class", *CLOCK_ATTRIBUTES},
    TimingPort: {
        "master_only",
        "local_priority",
        "multicast_address",
        "synce_enabled",
        "synce_ql_out",
        "synce_ql_in_expected",
        *INTERVAL_FIELDS,
    },
    TimingSource: {"rank", "link_time_error_ns"},
}

LOOP = "This source would close a loop: the rank 1 sources of the upstream clock lead back to the clock itself."


@dataclass(frozen=True)
class New:
    """A new row that is refused.

    Attributes:
        model: the model of the row.
        values: a complete and valid row.
        bad: what makes the row refused.
        errors: the messages of the refusal by field.
        good: what is changed instead in the row that is accepted.
        csv: False when a CSV file cannot say this, because it names ports and interfaces by their clock.

    """

    model: type[Model]
    values: Values
    bad: Values
    errors: Errors
    good: Values = field(default_factory=dict)
    csv: bool = True


@dataclass(frozen=True)
class Change:
    """A change of a stored row that is refused.

    Attributes:
        row: the stored row.
        bad: the refused change.
        errors: the messages of the refusal by field.
        good: the accepted change; without it, the refused change is accepted for the other row.
        other: the row that takes the accepted change; without it, the same row.
        csv: False when a CSV file cannot say this, because it names ports and interfaces by their clock.

    """

    row: Any
    bad: Values
    errors: Errors
    good: Values | None = None
    other: Any = None
    csv: bool = True

    @property
    def in_bulk_edit(self) -> bool:
        """Return True when the bulk edit page offers every field of both changes."""
        return {*self.bad, *(self.good or {})} <= BULK_EDIT_FIELDS[type(self.row)]


class WaysMixin(RequestsMixin, TimingObjectsMixin):
    """The ways in, and what a refused and an accepted request have to leave behind."""

    # The body of the last REST answer.
    answer: Any = None

    @classmethod
    def make_rows(cls) -> None:
        """Create the rows the requests of a rule start from."""

    def new_rows(self) -> Iterable[New]:
        """Return the new rows the rule refuses."""
        return ()

    def changes(self) -> Iterable[Change]:
        """Return the changes of stored rows the rule refuses."""
        return ()

    # --- What is stored ---

    @staticmethod
    def rows() -> list[Any]:
        """Return the values of every row of the plugin and the number of change log entries."""
        return [list(model.objects.order_by("pk").values()) for model in MODELS] + [ObjectChange.objects.count()]

    @contextmanager
    def undone(self) -> Iterator[None]:
        """Take back what is written in the block, after the database has checked it as at a commit."""
        with transaction.atomic():
            yield
            with connection.cursor() as cursor:
                cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
                cursor.execute("SET CONSTRAINTS ALL DEFERRED")
            transaction.set_rollback(True)

    def assert_stored(self, row: Any, values: Values) -> None:
        """Assert that a row is stored with these values."""
        stored = type(row).objects.get(pk=row.pk)
        self.assertEqual({name: getattr(stored, name) for name in values}, values)  # type: ignore[attr-defined]

    # --- The ways in ---

    def write_model(self, target: Any, values: Values) -> Errors:
        """Validate a row as a whole and store it when it is accepted."""
        row = target() if isinstance(target, type) else type(target).objects.get(pk=target.pk)
        for name, value in values.items():
            setattr(row, name, value)
        errors = refusals(row)
        if not errors:
            row.save()
        return errors

    @staticmethod
    def form_data(row: Any) -> dict[str, Any]:
        """Return a row as a browser sends its form: every field, an empty one as an empty text."""
        data = {}
        for model_field in row._meta.fields:
            if not model_field.editable or model_field.name in ("id", "created", "last_updated", "custom_field_data"):
                continue
            value = getattr(row, model_field.attname)
            data[model_field.name] = "" if value is None else str(value)
        return data

    def write_form(self, target: Any, values: Values) -> Errors:
        """Submit the add form with a complete row, or the edit form with the stored row and the changes."""
        new = isinstance(target, type)
        row = target() if new else type(target).objects.get(pk=target.pk)
        for name, value in values.items():
            setattr(row, name, value)
        model = type(row)
        url = self.page_url(model, "add") if new else self.page_url(model, "edit", row.pk)
        return self.submit_form(url, self.form_data(row))

    def submit_form(self, url: str, data: dict[str, Any]) -> Errors:
        """Send a form and return its errors; an accepted form leads on to another page."""
        response = self.client.post(url, data)
        if response.status_code == 302:
            return {}
        self.assertEqual(response.status_code, 200)  # type: ignore[attr-defined]
        errors = {name: list(messages) for name, messages in response.context["form"].errors.items()}
        self.assertTrue(errors, "The form was shown again without an error.")  # type: ignore[attr-defined]
        return errors

    def write_bulk_edit(self, target: Any, values: Values) -> Errors:
        """Change one row on the bulk edit page."""
        return self.bulk_edit([target], values)

    def bulk_edit(self, rows: list[Any], values: Values) -> Errors:
        """Change several rows on the bulk edit page; an empty value is asked for by "set null"."""
        data: dict[str, Any] = {"pk": [row.pk for row in rows], "_apply": "1"}
        data["_nullify"] = [name for name, value in values.items() if value is None]
        data |= {name: str(value) for name, value in values.items() if value is not None}
        return self.submit_form(self.page_url(type(rows[0]), "bulk_edit"), data)

    @staticmethod
    def csv_cells(values: Values) -> dict[str, str]:
        """Return the columns and cells of a CSV file that say what the values say."""
        cells: dict[str, str] = {}
        for name, value in values.items():
            if name == "clock":
                cells |= {"domain": value.domain.name, "device": value.device.name}
            elif name == "port":
                cells["interface"] = value.interface.name
            elif name == "upstream":
                cells |= {"upstream_device": value.clock.device.name, "upstream_interface": value.interface.name}
            elif name in ("device", "domain", "interface"):
                cells[name] = value.name
            elif isinstance(value, bool):
                cells[name] = str(value).lower()
            else:
                cells[name] = "" if value is None else str(value)
        return cells

    def write_csv(self, target: Any, values: Values) -> Errors:
        """Import one line: a new row, or an update by ID whose only other columns are those of the changes."""
        cells = self.csv_cells(values)
        if isinstance(target, type):
            return self.import_cells(target, cells)
        return self.import_cells(type(target), {"id": str(target.pk), **cells})

    def import_cells(self, model: type[Model], *lines: dict[str, str]) -> Errors:
        """Import lines with the same columns and return the messages without the record and the column."""
        found = self.import_csv(model, ",".join(lines[0]), *(",".join(line.values()) for line in lines))
        messages = []
        for message in found:
            # An error at a field that is no column has the name of the field after an empty column.
            match = re.fullmatch(r"Record \d+ (?:\w+|: \w+|): (.*)", message, re.DOTALL)
            self.assertIsNotNone(match, message)  # type: ignore[attr-defined]
            messages += [match[1]] if match else []
        return {ROW: messages} if messages else {}

    def write_rest(self, target: Any, values: Values) -> Errors:
        """Create a row, or change one by PATCH, through the REST API."""
        data = {name: value.pk if isinstance(value, Model) else value for name, value in values.items()}
        if isinstance(target, type):
            return self.rest_errors(self.rest("post", target, data), 201)
        return self.rest_errors(self.rest("patch", type(target), data, target.pk), 200)

    def replace_rest(self, target: Any, values: Values) -> Errors:
        """Replace a row by PUT: the stored values of all its fields together with the changes."""
        row = type(target).objects.get(pk=target.pk)
        data: Values = {}
        for model_field in row._meta.fields:
            if model_field.editable and model_field.name not in ("id", "created", "last_updated", "custom_field_data"):
                data[model_field.name] = getattr(row, model_field.attname)
        data |= {name: value.pk if isinstance(value, Model) else value for name, value in values.items()}
        return self.rest_errors(self.rest("put", type(target), data, target.pk), 200)

    def rest_errors(self, response: Any, accepted: int) -> Errors:
        """Keep the answer and return the errors of a refusal; any status but 400 has to be the accepted one."""
        self.answer = response.json()
        if response.status_code == 400:
            return self.answer
        self.assertEqual(response.status_code, accepted, response.content)  # type: ignore[attr-defined]
        return {}

    # --- One rule through one way ---

    def check_new(self, write: Writer, cases: Iterable[New] | None = None) -> None:
        """Send every refused new row and the nearest accepted one through a way in."""
        for case in self.new_rows() if cases is None else cases:
            with self.subTest(new=case.model.__name__, bad=case.bad):  # type: ignore[attr-defined]
                self.assert_refused_by(write, case.model, {**case.values, **case.bad}, case.errors)
                values = {**case.values, **case.good}
                with self.undone():
                    count = case.model._base_manager.count()
                    self.assertEqual(write(case.model, values), {})  # type: ignore[attr-defined]
                    self.assertEqual(case.model._base_manager.count(), count + 1)  # type: ignore[attr-defined]
                    self.assert_stored(case.model._base_manager.latest("pk"), values)

    def check_changes(self, write: Writer, cases: Iterable[Change] | None = None) -> None:
        """Send every refused change and the nearest accepted one through a way in."""
        for case in self.changes() if cases is None else cases:
            with self.subTest(row=str(case.row), bad=case.bad):  # type: ignore[attr-defined]
                self.assert_refused_by(write, case.row, case.bad, case.errors)
                values = case.bad if case.good is None else case.good
                target = case.other or case.row
                with self.undone():
                    self.assertEqual(write(target, values), {})  # type: ignore[attr-defined]
                    self.assert_stored(target, values)

    def assert_refused_by(self, write: Writer, target: Any, values: Values, errors: Errors) -> None:
        """Assert that a way in refuses values with these messages and no others, and changes nothing."""
        before = self.rows()
        found = write(target, values)
        if write in (self.write_csv, self.write_bulk_edit):
            # These pages show the messages of a row together, not at their fields.
            errors = {ROW: [message for messages in errors.values() for message in messages]}
            found = {name: sorted(messages) for name, messages in found.items()}
            errors[ROW].sort()
        self.assertEqual(found, errors)  # type: ignore[attr-defined]
        self.assertEqual(self.rows(), before)  # type: ignore[attr-defined]

    def check_model(self) -> None:
        """Judge the new rows and the changes by validation alone."""
        self.check_new(self.write_model)
        self.check_changes(self.write_model)

    def check_form(self) -> None:
        """Send the new rows through the add form and the changes through the edit form."""
        self.check_new(self.write_form)
        self.check_changes(self.write_form)

    def check_bulk_edit(self) -> None:
        """Send the changes of the fields the bulk edit page offers through that page."""
        cases = [case for case in self.changes() if case.in_bulk_edit]
        self.assertTrue(cases)  # type: ignore[attr-defined]
        self.check_changes(self.write_bulk_edit, cases)

    def check_csv(self) -> None:
        """Import the new rows, and the changes as updates by ID."""
        new_rows = [case for case in self.new_rows() if case.csv]
        changes = [case for case in self.changes() if case.csv]
        self.assertTrue(new_rows or changes)  # type: ignore[attr-defined]
        self.check_new(self.write_csv, new_rows)
        self.check_changes(self.write_csv, changes)

    def check_rest_create(self) -> None:
        """Send the new rows by POST."""
        self.assertTrue(self.new_rows())  # type: ignore[attr-defined]
        self.check_new(self.write_rest)

    def check_rest_update(self) -> None:
        """Send the changes by PATCH, and by PUT together with the other fields of the row."""
        self.assertTrue(self.changes())  # type: ignore[attr-defined]
        self.check_changes(self.write_rest)
        self.check_changes(self.replace_rest)

    # --- Deletion ---

    def delete_on_page(self, user: User, *rows: Any) -> tuple[int, str]:
        """Confirm the deletion of a row on its page; return the status and the messages to the user."""
        return self.confirm_deletion(user, get_action_url(rows[0], "delete", kwargs={"pk": rows[0].pk}), {})

    def delete_on_bulk_page(self, user: User, *rows: Any) -> tuple[int, str]:
        """Confirm the deletion of rows on the bulk delete page; return the status and the messages."""
        url = get_action_url(type(rows[0]), "bulk_delete")
        return self.confirm_deletion(user, url, {"pk": [row.pk for row in rows], "_confirm": True})

    def confirm_deletion(self, user: User, url: str, data: dict[str, Any]) -> tuple[int, str]:
        """Send a confirmed deletion in a session of its own, so that no earlier message is left in it."""
        self.client.logout()
        self.client.force_login(user)
        response = self.client.post(url, {"confirm": True, **data})
        return response.status_code, " ".join(str(message) for message in get_messages(response.wsgi_request))

    def delete_by_rest(self, user: User, *rows: Any) -> tuple[int, str]:
        """Delete a row through the REST API; return the status and the body."""
        self.client.force_login(user)
        response = self.client.delete(get_action_url(rows[0], "detail", rest_api=True, kwargs={"pk": rows[0].pk}))
        return response.status_code, response.content.decode()

    def delete_by_bulk_rest(self, user: User, *rows: Any) -> tuple[int, str]:
        """Delete rows of one model through the REST API; return the status and the body."""
        self.client.force_login(user)
        response = self.client.delete(
            get_action_url(type(rows[0]), "list", rest_api=True),
            [{"id": row.pk} for row in rows],
            content_type="application/json",
        )
        return response.status_code, response.content.decode()


class WaysTest(WaysMixin, TestCase):
    """Let a superuser send the requests, starting from the same rows in every test of a rule."""

    user: User

    @classmethod
    def setUpTestData(cls) -> None:
        """Create the rows of the rule."""
        cls.make_rows()

    def setUp(self) -> None:
        """Log a superuser in."""
        self.user = self.login_admin()


class Rule1Test(WaysTest):
    """The values of a domain match its profile and are frozen while clocks or quality levels rest on them."""

    @classmethod
    def make_rows(cls) -> None:
        """Create domains with and without clocks and quality levels."""
        cls.metro = cls.make_domain("Metro")
        cls.make_clock(cls.metro, "Metro clock", "t-bc")
        cls.used = cls.make_domain("Used", "ieee1588-ha", synce_option="option-1")
        cls.unused = cls.make_domain("Unused", "ieee1588-ha", synce_option="option-1")
        port = cls.make_port(cls.make_clock(cls.used, "Used clock", "boundary"))
        port.synce_enabled, port.synce_ql_out = True, "prc"
        cls.store(port)

    # The refused values of a G.8275.1 domain, their messages and the nearest accepted values.
    G8275_1_VALUES: tuple[tuple[Values, Errors, Values], ...] = (
        (
            {"domain_number": 23},
            {"domain_number": ["The profile G.8275.1 allows the domain numbers 24 to 43."]},
            {"domain_number": 24},
        ),
        (
            {"domain_number": 44},
            {"domain_number": ["The profile G.8275.1 allows the domain numbers 24 to 43."]},
            {"domain_number": 43},
        ),
        (
            {"transport": "udp-ipv4"},
            {"transport": ["The profile G.8275.1 allows only this transport: Ethernet."]},
            {"transport": "ethernet"},
        ),
        (
            {"delay_mechanism": "p2p"},
            {"delay_mechanism": ["The profile G.8275.1 allows only this delay mechanism: E2E."]},
            {"delay_mechanism": "e2e"},
        ),
        (
            {"network_limit_ns": 1100},
            {"dynamic_allowance_ns": ["The network limit and the dynamic allowance are set together."]},
            {"network_limit_ns": 1100, "dynamic_allowance_ns": 200},
        ),
        (
            {"dynamic_allowance_ns": 200},
            {"network_limit_ns": ["The network limit and the dynamic allowance are set together."]},
            {"network_limit_ns": 201, "dynamic_allowance_ns": 200},
        ),
        (
            {"network_limit_ns": 1100, "dynamic_allowance_ns": 1100},
            {"dynamic_allowance_ns": ["The dynamic allowance has to be smaller than the network limit."]},
            {"network_limit_ns": 1100, "dynamic_allowance_ns": 1099},
        ),
    )
    NO_BUDGET = ["The profile IEEE 1588 high accuracy has no time-error budget, so this field has to be empty."]

    def new_rows(self) -> list[New]:
        """Return domains whose values their profile does not allow."""
        metro = {"name": "New", **self.domain_fields()}
        free = {"name": "New", **self.domain_fields("ieee1588-ha")}
        limits = {"network_limit_ns": 1100, "dynamic_allowance_ns": 200}
        return [
            *(New(TimingDomain, metro, bad, errors, good) for bad, errors, good in self.G8275_1_VALUES),
            New(TimingDomain, free, limits, dict.fromkeys(limits, self.NO_BUDGET), {"synce_option": "option-2"}),
        ]

    def changes(self) -> list[Change]:
        """Return changes the profile does not allow, and changes of what clocks and ports rest on."""
        limits = {"network_limit_ns": 1100, "dynamic_allowance_ns": 200}
        level = {"synce_option": ["The SyncE option cannot change while a port of the domain has a quality level."]}
        frozen = (
            ("profile", "smpte-2059-2", "The profile cannot change while the domain has clocks."),
            ("transport", "udp-ipv6", "The transport cannot change while the domain has clocks."),
            ("delay_mechanism", "p2p", "The delay mechanism cannot change while the domain has clocks."),
        )
        return [
            *(Change(self.metro, bad, errors, good) for bad, errors, good in self.G8275_1_VALUES),
            Change(self.unused, limits, dict.fromkeys(limits, self.NO_BUDGET), good=limits, other=self.metro),
            *(Change(self.used, {name: value}, {name: [text]}, other=self.unused) for name, value, text in frozen),
            Change(self.used, {"synce_option": "option-2"}, level, other=self.unused),
            Change(self.used, {"synce_option": None}, level, other=self.unused),
        ]

    def test_model(self) -> None:
        """Validation refuses such a domain."""
        self.check_model()

    def test_form(self) -> None:
        """The add and edit forms refuse such a domain."""
        self.check_form()

    def test_bulk_edit(self) -> None:
        """The bulk edit page refuses such a change."""
        self.check_bulk_edit()

    def test_csv(self) -> None:
        """The CSV import refuses such a domain."""
        self.check_csv()

    def test_rest_create(self) -> None:
        """A REST create refuses such a domain."""
        self.check_rest_create()

    def test_rest_update(self) -> None:
        """A REST update refuses such a change."""
        self.check_rest_update()


class Rule2Test(WaysTest):
    """The role belongs to the profile, and ports and sources freeze what they rest on."""

    @classmethod
    def make_rows(cls) -> None:
        """Create a clock without ports, one that sends and one that receives, and a slave that could be one."""
        cls.metro = cls.make_domain("Metro")
        cls.lab, cls.second_lab = (cls.make_domain(name, "ieee1588-e2e") for name in ("Lab", "Second lab"))
        cls.free_device = cls.make_device("Free")
        cls.plain = cls.make_clock(cls.lab, "Plain", "boundary")
        cls.upper = cls.make_clock(cls.lab, "Upper", "boundary")
        cls.lower = cls.make_clock(cls.lab, "Lower", "boundary")
        cls.sender, cls.idle = (cls.make_clock(cls.lab, name, "ordinary") for name in ("Sender", "Idle"))
        receiving = cls.make_port(cls.lower)
        cls.make_source(receiving, cls.make_port(cls.upper, master_only=True))
        cls.make_source(receiving, cls.make_port(cls.sender), rank=2)

    def new_rows(self) -> list[New]:
        """Return clocks with a role of another profile."""
        return [
            New(
                ClockNode,
                {"domain": self.metro, "device": self.free_device, "role": "t-bc"},
                {"role": "boundary"},
                {"role": ["The profile G.8275.1 does not have the role Boundary."]},
            ),
            New(
                ClockNode,
                {"domain": self.lab, "device": self.free_device, "role": "boundary"},
                {"role": "t-bc"},
                {"role": ["The profile IEEE 1588 end-to-end does not have the role T-BC."]},
            ),
        ]

    def changes(self) -> list[Change]:
        """Return changes of the role, of slave only and of the frozen domain and device."""
        return [
            Change(
                self.plain,
                {"role": "t-bc"},
                {"role": ["The profile IEEE 1588 end-to-end does not have the role T-BC."]},
                {"role": "ordinary"},
            ),
            Change(
                self.upper,
                {"role": "transparent"},
                {"role": ["No port of such a clock is master only, but a port of this clock is."]},
                {"role": "ordinary"},
            ),
            Change(
                self.lower,
                {"role": "grandmaster"},
                {"role": ["Such a clock has no sources, but this clock has."]},
                {"role": "ordinary"},
            ),
            Change(
                self.sender,
                {"slave_only": True},
                {"slave_only": ["Such a clock is never an upstream, but another clock has this one as a source."]},
                other=self.idle,
            ),
            Change(
                self.upper,
                {"domain": self.second_lab},
                {"domain": ["The domain cannot change while the clock has ports."]},
                other=self.plain,
            ),
            Change(
                self.upper,
                {"device": self.free_device},
                {"device": ["The device cannot change while the clock has ports."]},
                other=self.plain,
            ),
        ]

    def test_model(self) -> None:
        """Validation refuses such a clock."""
        self.check_model()

    def test_form(self) -> None:
        """The add and edit forms refuse such a clock."""
        self.check_form()

    def test_bulk_edit(self) -> None:
        """The bulk edit page refuses such a role and such a change to slave only."""
        self.check_bulk_edit()

    def test_csv(self) -> None:
        """The CSV import refuses such a clock."""
        self.check_csv()

    def test_rest_create(self) -> None:
        """A REST create refuses such a clock."""
        self.check_rest_create()

    def test_rest_update(self) -> None:
        """A REST update refuses such a change."""
        self.check_rest_update()


class Rule3Test(WaysTest):
    """The PTP attributes of a clock have the values its profile and role allow."""

    @classmethod
    def make_rows(cls) -> None:
        """Create one clock of each kind that is changed, and a device for new clocks."""
        cls.metro = cls.make_domain("Metro")
        cls.lab = cls.make_domain("Lab", "ieee1588-e2e")
        cls.device = cls.make_device("New")
        cls.bc = cls.make_clock(cls.metro, "BC", "t-bc")
        cls.tsc = cls.make_clock(cls.metro, "TSC", "t-tsc")
        cls.boundary = cls.make_clock(cls.lab, "Boundary", "boundary")

    def attribute_cases(self) -> list[tuple[ClockNode, Values, Errors, Values]]:
        """Return clocks with refused values, their messages and the nearest accepted values."""
        bc = "Under the profile G.8275.1, the role T-BC allows only: "
        tsc = "Under the profile G.8275.1, the role T-TSC allows only: 255."
        empty = "Under the profile IEEE 1588 end-to-end, this field has to be empty for the role Boundary."
        return [
            (
                self.bc,
                {"clock_class": 134},
                {"clock_class": [f"{bc}135, 140, 150, 160, 165, 248."]},
                {"clock_class": 135},
            ),
            (self.bc, {"priority1": 127}, {"priority1": [f"{bc}128."]}, {"priority1": 128, "priority2": 127}),
            (self.bc, {"clock_accuracy": 0x21}, {"clock_accuracy": [f"{bc}0xFE."]}, {"clock_accuracy": 0xFE}),
            (
                self.tsc,
                {"clock_class": 248, "priority2": 254},
                {"clock_class": [tsc], "priority2": [tsc]},
                {"clock_class": 255, "priority2": 255},
            ),
            (
                self.boundary,
                {"clock_class": 248, "local_priority": 1},
                {"local_priority": [empty]},
                {"clock_class": 248, "local_priority": None},
            ),
        ]

    def new_rows(self) -> list[New]:
        """Return new clocks with refused values."""
        return [
            New(ClockNode, {"domain": row.domain, "device": self.device, "role": row.role}, bad, errors, good)
            for row, bad, errors, good in self.attribute_cases()
        ]

    def changes(self) -> list[Change]:
        """Return changes to refused values."""
        return [Change(row, bad, errors, good) for row, bad, errors, good in self.attribute_cases()]

    def test_model(self) -> None:
        """Validation refuses such a value."""
        self.check_model()

    def test_form(self) -> None:
        """The add and edit forms refuse such a value."""
        self.check_form()

    def test_bulk_edit(self) -> None:
        """The bulk edit page refuses such a value."""
        self.check_bulk_edit()

    def test_csv(self) -> None:
        """The CSV import refuses such a value."""
        self.check_csv()

    def test_rest_create(self) -> None:
        """A REST create refuses such a value."""
        self.check_rest_create()

    def test_rest_update(self) -> None:
        """A REST update refuses such a value."""
        self.check_rest_update()


class Rule4Test(WaysTest):
    """A clock has a performance class only where its role has one."""

    @classmethod
    def make_rows(cls) -> None:
        """Create one clock of each kind that is changed, and a device for new clocks."""
        cls.device = cls.make_device("New")
        cls.tc = cls.make_clock(cls.make_domain("Metro"), "TC", "t-tc")
        cls.partial_bc = cls.make_clock(cls.make_domain("Partial", "g8275-2"), "BC", "t-bc-p")
        cls.gm = cls.make_clock(cls.tc.domain, "GM", "t-gm")

    def class_cases(self) -> list[tuple[ClockNode, str, str, str | None]]:
        """Return clocks with a refused class, its message and the nearest accepted class."""
        return [
            (self.tc, "D", "The role T-TC allows only the performance classes A, B, C.", "C"),
            (self.partial_bc, "C", "The role T-BC-P allows only the performance classes A, B.", "B"),
            (self.gm, "A", "The role T-GM has no performance class.", None),
        ]

    def new_rows(self) -> list[New]:
        """Return new clocks with a refused class."""
        return [
            New(
                ClockNode,
                {"domain": row.domain, "device": self.device, "role": row.role},
                {"performance_class": bad},
                {"performance_class": [text]},
                {"performance_class": good},
            )
            for row, bad, text, good in self.class_cases()
        ]

    def changes(self) -> list[Change]:
        """Return changes to a refused class."""
        return [
            Change(row, {"performance_class": bad}, {"performance_class": [text]}, {"performance_class": good})
            for row, bad, text, good in self.class_cases()
        ]

    def test_model(self) -> None:
        """Validation refuses such a class."""
        self.check_model()

    def test_form(self) -> None:
        """The add and edit forms refuse such a class."""
        self.check_form()

    def test_bulk_edit(self) -> None:
        """The bulk edit page refuses such a class."""
        self.check_bulk_edit()

    def test_csv(self) -> None:
        """The CSV import refuses such a class."""
        self.check_csv()

    def test_rest_create(self) -> None:
        """A REST create refuses such a class."""
        self.check_rest_create()

    def test_rest_update(self) -> None:
        """A REST update refuses such a class."""
        self.check_rest_update()


class Rule5Test(WaysTest):
    """Only some roles have a reference of their own, and a slave-only clock never has one."""

    NO_REFERENCE = {"primary_reference": ["The role T-TSC has no primary reference."]}
    SLAVE_ONLY = {"primary_reference": ["A slave-only clock has no primary reference."]}

    @classmethod
    def make_rows(cls) -> None:
        """Create one clock of each kind that is changed, and a device for new clocks."""
        cls.metro = cls.make_domain("Metro")
        cls.lab = cls.make_domain("Lab", "ieee1588-e2e")
        cls.device = cls.make_device("New")
        cls.tsc = cls.make_clock(cls.metro, "TSC", "t-tsc")
        cls.bc = cls.make_clock(cls.metro, "BC", "t-bc")
        cls.ordinary = cls.make_clock(cls.lab, "Ordinary", "ordinary")

    def new_rows(self) -> list[New]:
        """Return a slave clock and a slave-only clock with a reference."""
        return [
            New(
                ClockNode,
                {"domain": self.metro, "device": self.device, "role": "t-tsc"},
                {"primary_reference": "prtc-a"},
                self.NO_REFERENCE,
                {"role": "t-bc", "primary_reference": "prtc-a"},
            ),
            New(
                ClockNode,
                {"domain": self.lab, "device": self.device, "role": "ordinary"},
                {"slave_only": True, "primary_reference": "gnss"},
                self.SLAVE_ONLY,
                {"slave_only": False, "primary_reference": "gnss"},
            ),
        ]

    def changes(self) -> list[Change]:
        """Return the same references for stored clocks."""
        return [
            Change(self.tsc, {"primary_reference": "prtc-a"}, self.NO_REFERENCE, other=self.bc),
            Change(
                self.ordinary,
                {"slave_only": True, "primary_reference": "gnss"},
                self.SLAVE_ONLY,
                {"slave_only": False, "primary_reference": "gnss"},
            ),
        ]

    def test_model(self) -> None:
        """Validation refuses such a reference."""
        self.check_model()

    def test_form(self) -> None:
        """The add and edit forms refuse such a reference."""
        self.check_form()

    def test_bulk_edit(self) -> None:
        """The bulk edit page refuses such a reference."""
        self.check_bulk_edit()

    def test_csv(self) -> None:
        """The CSV import refuses such a reference."""
        self.check_csv()

    def test_rest_create(self) -> None:
        """A REST create refuses such a reference."""
        self.check_rest_create()

    def test_rest_update(self) -> None:
        """A REST update refuses such a reference."""
        self.check_rest_update()


class Rule6Test(WaysTest):
    """A port stands on an interface of its clock, once per domain, and its master only fits the role."""

    @classmethod
    def make_rows(cls) -> None:
        """Create a chassis of two members with a clock each, a foreign device and clocks of other roles."""
        cls.metro = cls.make_domain("Metro")
        cls.partial = cls.make_domain("Partial", "g8275-2")
        cls.lab = cls.make_domain("Lab", "ieee1588-e2e")
        cls.first = cls.make_clock(cls.metro, "Member 1", "t-bc")
        cls.second = cls.make_clock(cls.metro, "Member 2", "t-bc")
        cls.make_chassis("Chassis", cls.first.device, cls.second.device)
        cls.taken = cls.make_port(cls.first, "shared").interface
        cls.spare = cls.make_interface(cls.first.device, "spare")
        cls.foreign = cls.make_interface(cls.make_device("Foreign"), "foreign")
        cls.port = cls.make_port(cls.second)
        cls.tsc, cls.free_tsc = (cls.make_clock(cls.metro, name, "t-tsc") for name in ("TSC", "Free TSC"))
        cls.tsc_port = cls.make_port(cls.tsc)
        cls.gm = cls.make_clock(cls.partial, "GM", "t-gm")
        cls.gm_port = cls.make_port(cls.gm)
        cls.slave = cls.make_clock(cls.lab, "Slave", "ordinary", slave_only=True)
        cls.slave_port = cls.make_port(cls.slave)
        cls.receiving = cls.make_port(cls.second, "eth3")
        cls.make_source(cls.receiving, cls.make_port(cls.first, "eth4"))

    FOREIGN = {
        "interface": [
            "The interface belongs neither to the device of the clock nor to a member of its virtual chassis."
        ]
    }
    TAKEN = {"interface": ["Another clock of the same domain already has a port on this interface."]}
    TSC = {"master_only": ["A port of a clock with the role T-TSC cannot be master only."]}
    GM = {"master_only": ["A port of a clock with the role T-GM has to be master only under G.8275.2."]}
    SLAVE = {"master_only": ["A port of a slave-only clock cannot be master only."]}

    def new_port(self, clock: ClockNode, master_only: bool = False) -> Values:
        """Return a valid new port on an unused interface of the clock's own device."""
        return {
            "clock": clock,
            "interface": self.make_interface(clock.device, "eth2"),
            "master_only": master_only,
        }

    def new_rows(self) -> list[New]:
        """Return ports on interfaces the clock cannot use, with a wrong master only, and a second T-TSC port."""
        second, spare = self.new_port(self.second), {"interface": self.spare}
        free = self.new_port(self.free_tsc)
        return [
            New(TimingPort, second, {"interface": self.foreign}, self.FOREIGN, spare, csv=False),
            New(TimingPort, second, {"interface": self.taken}, self.TAKEN, spare),
            New(TimingPort, free, {"master_only": True}, self.TSC),
            New(TimingPort, self.new_port(self.gm, True), {"master_only": False}, self.GM),
            New(TimingPort, self.new_port(self.slave), {"master_only": True}, self.SLAVE),
            New(
                TimingPort,
                self.new_port(self.tsc),
                {},
                {"clock": ["A clock with the role T-TSC has one port only."]},
                free,
            ),
        ]

    def changes(self) -> list[Change]:
        """Return changes to such interfaces and to a wrong master only."""
        receives = ["The port cannot be master only while it is the receiving port of a source."]
        yes, no = {"master_only": True}, {"master_only": False}
        return [
            Change(self.port, {"interface": self.foreign}, self.FOREIGN, {"interface": self.spare}, csv=False),
            Change(self.port, {"interface": self.taken}, self.TAKEN, {"interface": self.spare}),
            Change(self.tsc_port, yes, self.TSC, no),
            Change(self.gm_port, no, self.GM, yes),
            Change(self.slave_port, yes, self.SLAVE, no),
            Change(self.receiving, yes, {"master_only": receives}, other=self.port),
        ]

    def test_model(self) -> None:
        """Validation refuses such a port."""
        self.check_model()

    def test_form(self) -> None:
        """The add and edit forms refuse such a port."""
        self.check_form()

    def test_bulk_edit(self) -> None:
        """The bulk edit page refuses a wrong master only."""
        self.check_bulk_edit()

    def test_csv(self) -> None:
        """The CSV import refuses such a port; an interface of a foreign device is not found."""
        self.check_csv()
        errors = {"interface": ["Neither the device nor its virtual chassis has an interface named foreign."]}
        values = {**self.new_port(self.second), "interface": self.foreign}
        self.assert_refused_by(self.write_csv, TimingPort, values, errors)
        self.assert_refused_by(self.write_csv, self.port, {"interface": self.foreign}, errors)

    def test_rest_create(self) -> None:
        """A REST create refuses such a port."""
        self.check_rest_create()

    def test_rest_update(self) -> None:
        """A REST update refuses such a change."""
        self.check_rest_update()


class Rule7Test(WaysTest):
    """The message intervals fit the profile and the delay mechanism."""

    @classmethod
    def make_rows(cls) -> None:
        """Create a port under each profile and delay mechanism the cases are about."""
        cls.port, cls.partial_port, cls.peer_port = (
            cls.make_port(cls.make_clock(cls.make_domain(profile, profile), profile, role))
            for profile, role in (("g8275-1", "t-bc"), ("g8275-2", "t-bc-p"), ("ieee1588-p2p", "boundary"))
        )

    def interval_cases(self) -> list[tuple[TimingPort, Values, Errors, Values]]:
        """Return ports with refused intervals, their messages and the nearest accepted intervals."""
        partial = ["Under G.8275.2 the value has to be from -7 to 0."]
        return [
            (
                self.port,
                {"log_sync_interval": -3},
                {"log_sync_interval": ["Under G.8275.1 the value has to be -4."]},
                {"log_sync_interval": -4},
            ),
            (self.partial_port, {"log_sync_interval": 1}, {"log_sync_interval": partial}, {"log_sync_interval": 0}),
            (self.partial_port, {"log_sync_interval": -8}, {"log_sync_interval": partial}, {"log_sync_interval": -7}),
            (
                self.partial_port,
                {"log_min_pdelay_req_interval": 0},
                {"log_min_pdelay_req_interval": ["This interval is not used with the delay mechanism E2E."]},
                {"log_min_delay_req_interval": 0},
            ),
            (
                self.peer_port,
                {"log_min_delay_req_interval": 0},
                {"log_min_delay_req_interval": ["This interval is not used with the delay mechanism P2P."]},
                {"log_min_pdelay_req_interval": 0},
            ),
        ]

    def new_rows(self) -> list[New]:
        """Return new ports with refused intervals."""
        return [
            New(
                TimingPort,
                {
                    "clock": port.clock,
                    "interface": self.make_interface(port.clock.device, "eth2"),
                    "master_only": False,
                },
                bad,
                errors,
                good,
            )
            for port, bad, errors, good in self.interval_cases()
        ]

    def changes(self) -> list[Change]:
        """Return changes to refused intervals."""
        return [Change(port, bad, errors, good) for port, bad, errors, good in self.interval_cases()]

    def test_model(self) -> None:
        """Validation refuses such an interval."""
        self.check_model()

    def test_form(self) -> None:
        """The add and edit forms refuse such an interval."""
        self.check_form()

    def test_bulk_edit(self) -> None:
        """The bulk edit page refuses such an interval."""
        self.check_bulk_edit()

    def test_csv(self) -> None:
        """The CSV import refuses such an interval."""
        self.check_csv()

    def test_rest_create(self) -> None:
        """A REST create refuses such an interval."""
        self.check_rest_create()

    def test_rest_update(self) -> None:
        """A REST update refuses such an interval."""
        self.check_rest_update()


class Rule8Test(WaysTest):
    """The address of a port is one of its device and fits the transport; quality levels need SyncE and its option."""

    @classmethod
    def make_rows(cls) -> None:
        """Create a port in a domain with a SyncE option and one in a domain without, and addresses."""
        cls.partial = cls.make_domain("Partial", "g8275-2", synce_option="option-2")
        cls.plain = cls.make_domain("Plain", "g8275-2")
        cls.clock = cls.make_clock(cls.partial, "Clock", "t-bc-p")
        cls.plain_clock = cls.make_clock(cls.plain, cls.clock.device, "t-bc-p")
        cls.port, cls.plain_port = cls.make_port(cls.clock), cls.make_port(cls.plain_clock)
        cls.own = cls.make_address(cls.port.interface, "10.0.0.1/32")
        cls.own_v6 = cls.make_address(cls.port.interface, "2001:db8::1/128")
        cls.unassigned = cls.make_address(None, "10.0.0.2/32")
        cls.foreign = cls.make_address(cls.make_interface(cls.make_device("Foreign"), "eth1"), "10.0.0.3/32")

    def port_cases(self) -> list[tuple[TimingPort, Values, Errors, Values]]:
        """Return ports with refused addresses and levels, their messages and the nearest accepted values."""
        elsewhere = [
            "The IP address is assigned neither to an interface of the clock's device "
            "nor to one of a member of its virtual chassis."
        ]
        levels = {"synce_ql_out": "prs", "synce_ql_in_expected": "st2"}
        own = {"ip_address": self.own}
        return [
            (self.port, {"ip_address": self.foreign}, {"ip_address": elsewhere}, own),
            (self.port, {"ip_address": self.unassigned}, {"ip_address": elsewhere}, own),
            (
                self.port,
                {"ip_address": self.own_v6},
                {"ip_address": ["The transport UDP over IPv4 needs an IPv4 address."]},
                own,
            ),
            (
                self.port,
                {"synce_enabled": False, **levels},
                dict.fromkeys(levels, ["A quality level needs SyncE to be enabled on the port."]),
                {"synce_enabled": True, **levels},
            ),
            (
                self.plain_port,
                {"synce_enabled": True, **levels},
                dict.fromkeys(levels, ["A quality level needs a SyncE option on the domain."]),
                {"synce_enabled": True},
            ),
            (
                self.port,
                {"synce_enabled": True, "synce_ql_out": "ssu-a"},
                {"synce_ql_out": ["Option 2, the SyncE option of the domain, does not have this quality level."]},
                {"synce_enabled": True, "synce_ql_out": "tnc"},
            ),
        ]

    def new_rows(self) -> list[New]:
        """Return new ports with refused addresses and levels."""
        interface = self.make_interface(self.clock.device, "eth2")
        return [
            New(
                TimingPort,
                {"clock": port.clock, "interface": interface, "master_only": False},
                bad,
                errors,
                good,
            )
            for port, bad, errors, good in self.port_cases()
        ]

    def changes(self) -> list[Change]:
        """Return changes to refused addresses and levels."""
        return [Change(port, bad, errors, good) for port, bad, errors, good in self.port_cases()]

    def test_model(self) -> None:
        """Validation refuses such an address and such a level."""
        self.check_model()

    def test_form(self) -> None:
        """The add and edit forms refuse such an address and such a level."""
        self.check_form()

    def test_bulk_edit(self) -> None:
        """The bulk edit page refuses such a level."""
        self.check_bulk_edit()

    def test_csv(self) -> None:
        """The CSV import refuses such an address and such a level."""
        self.check_csv()

    def test_rest_create(self) -> None:
        """A REST create refuses such an address and such a level."""
        self.check_rest_create()

    def test_rest_update(self) -> None:
        """A REST update refuses such an address and such a level."""
        self.check_rest_update()


class Rule9Test(WaysTest):
    """A source leads from a port that may send to a port of its own clock that may receive."""

    @classmethod
    def make_rows(cls) -> None:
        """Create clocks of all kinds with their ports, in two domains, and a lab with a slave-only clock."""
        metro, other = cls.make_domain("Metro"), cls.make_domain("Other")
        lab = cls.make_domain("Lab", "ieee1588-e2e")
        gm = cls.make_clock(metro, "GM", "t-gm")
        cls.gm_port, cls.gm_receiving = cls.make_port(gm, "down"), cls.make_port(gm, "up")
        cls.clock = cls.make_clock(metro, "BC", "t-bc")
        cls.up, cls.spare = cls.make_port(cls.clock, "up"), cls.make_port(cls.clock, "spare")
        cls.out = cls.make_port(cls.clock, "out", master_only=True)
        cls.second_up = cls.make_port(cls.make_clock(metro, "BC 2", "t-bc"), "second")
        cls.tsc_port = cls.make_port(cls.make_clock(metro, "TSC", "t-tsc"), "up")
        cls.other_port = cls.make_port(cls.make_clock(other, "Elsewhere", "t-bc"), "down")
        cls.lab_port = cls.make_port(cls.make_clock(lab, "Lab clock", "boundary"), "up")
        cls.lab_sender = cls.make_port(cls.make_clock(lab, "Lab sender", "ordinary"), "down")
        cls.lab_slave = cls.make_port(cls.make_clock(lab, "Lab slave", "ordinary", slave_only=True), "down")
        cls.source = cls.make_source(cls.up, cls.gm_port, rank=5)
        cls.lab_source = cls.make_source(cls.lab_port, cls.lab_sender, rank=5)

    def port_cases(self) -> list[tuple[TimingSource, Values, Errors, Values, bool]]:
        """Return sources with a refused port, the message, the nearest accepted port and if a CSV file can say it."""
        spare, second = {"port": self.spare}, {"upstream": self.second_up}
        return [
            (
                self.source,
                {"port": self.second_up},
                {"port": ["The receiving port has to belong to the clock of the source."]},
                spare,
                False,
            ),
            (
                self.source,
                {"port": self.out},
                {"port": ["A port that is master only cannot receive time."]},
                spare,
                True,
            ),
            (
                self.source,
                {"upstream": self.spare},
                {"upstream": ["The upstream port has to belong to another clock."]},
                second,
                True,
            ),
            (
                self.source,
                {"upstream": self.other_port},
                {"upstream": ["The upstream port has to belong to a clock of the same domain."]},
                second,
                False,
            ),
            (
                self.source,
                {"upstream": self.tsc_port},
                {"upstream": ["A clock with the role T-TSC cannot be an upstream."]},
                second,
                True,
            ),
            (
                self.lab_source,
                {"upstream": self.lab_slave},
                {"upstream": ["A slave-only clock cannot be an upstream."]},
                {"upstream": self.lab_sender},
                True,
            ),
        ]

    def new_rows(self) -> list[New]:
        """Return new sources with a refused port, and one of a clock that has no sources."""
        grandmaster = New(
            TimingSource,
            {"clock": self.clock, "rank": 1, "port": self.up, "upstream": self.second_up},
            {"clock": self.gm_port.clock, "port": self.gm_receiving},
            {"clock": ["A clock with the role T-GM has no sources."]},
        )
        return [
            *(
                New(
                    TimingSource,
                    {"clock": row.clock, "rank": 1, "port": row.port, "upstream": row.upstream},
                    bad,
                    errors,
                    good,
                    csv,
                )
                for row, bad, errors, good, csv in self.port_cases()
            ),
            grandmaster,
        ]

    def changes(self) -> list[Change]:
        """Return changes to a refused port."""
        return [Change(row, bad, errors, good, csv=csv) for row, bad, errors, good, csv in self.port_cases()]

    def test_model(self) -> None:
        """Validation refuses such a source."""
        self.check_model()

    def test_form(self) -> None:
        """The add and edit forms refuse such a source."""
        self.check_form()

    def test_csv(self) -> None:
        """The CSV import refuses such a source; a port of another clock or domain is not found."""
        self.check_csv()
        for bad, text in (
            ({"port": self.second_up}, "The clock has no port on an interface named second."),
            ({"upstream": self.other_port}, "The domain has no clock on a device named Elsewhere."),
        ):
            with self.subTest(bad=bad):
                values = {"clock": self.clock, "rank": 1, "port": self.up, "upstream": self.gm_port, **bad}
                self.assert_refused_by(self.write_csv, TimingSource, values, {ROW: [text]})
                self.assert_refused_by(self.write_csv, self.source, bad, {ROW: [text]})

    def test_rest_create(self) -> None:
        """A REST create refuses such a source."""
        self.check_rest_create()

    def test_rest_update(self) -> None:
        """A REST update refuses such a source."""
        self.check_rest_update()


class Rule10Test(CommittedRowsMixin, WaysMixin, TransactionTestCase):
    """Rank 1 sources never lead back to their start; every request is committed as on a site."""

    @classmethod
    def make_rows(cls) -> None:
        """Create clocks that follow each other at rank 1, and two clocks without a source."""
        domain = cls.make_domain("Metro")
        names = ("One", "Two", "Three", "Left", "Right")
        cls.up, cls.down = {}, {}
        for name in names:
            clock = cls.make_clock(domain, name, "t-bc")
            cls.up[name], cls.down[name] = cls.make_port(clock, "up"), cls.make_port(clock, "down")
        cls.primary = cls.make_source(cls.up["Two"], cls.down["One"])
        cls.make_source(cls.up["Three"], cls.down["Two"])
        cls.fallback = cls.make_source(cls.up["One"], cls.down["Three"], rank=2)

    def setUp(self) -> None:
        """Create the rows and log a superuser in."""
        self.make_rows()
        self.user = self.login_admin()

    def source_from(self, name: str, upstream: str, rank: int = 1) -> Values:
        """Return a source of one clock from another."""
        port = self.up[name]
        return {"clock": port.clock, "rank": rank, "port": port, "upstream": self.down[upstream]}

    def new_rows(self) -> list[New]:
        """Return rank 1 sources that close a loop of two and of three clocks."""
        return [
            New(TimingSource, self.source_from("One", name), {}, {"upstream": [LOOP]}, {"rank": 3})
            for name in ("Two", "Three")
        ]

    def changes(self) -> list[Change]:
        """Return a fallback that is raised to rank 1, and a primary source that is led back."""
        return [
            Change(self.fallback, {"rank": 1}, {"upstream": [LOOP]}, {"rank": 3}),
            Change(
                self.primary,
                {"upstream": self.down["Three"]},
                {"upstream": [LOOP]},
                {"upstream": self.down["Left"]},
            ),
        ]

    def test_model(self) -> None:
        """Validation refuses such a source."""
        self.check_model()

    def test_form(self) -> None:
        """The add and edit forms refuse such a source."""
        self.check_form()

    def test_bulk_edit(self) -> None:
        """The bulk edit page refuses to raise such a source to rank 1."""
        self.check_bulk_edit()

    def test_csv(self) -> None:
        """The CSV import refuses such a source, also when the loop closes within one file."""
        self.check_csv()
        halves = [self.csv_cells(self.source_from(*names)) for names in (("Left", "Right"), ("Right", "Left"))]
        before = self.rows()
        self.assertEqual(self.import_cells(TimingSource, *halves), {ROW: [LOOP]})
        self.assertEqual(self.rows(), before)

    def test_rest_create(self) -> None:
        """A REST create refuses such a source."""
        self.check_rest_create()

    def test_rest_update(self) -> None:
        """A REST update refuses such a source."""
        self.check_rest_update()

    def test_two_saves_at_once(self) -> None:
        """Of two requests that store the halves of a loop at the same time, one is refused with the message."""
        answers: Queue = Queue()

        def post(client: Client, values: Values) -> None:
            """Send one half on a connection of its own and keep the answer or the exception."""
            try:
                data = {name: value.pk if isinstance(value, Model) else value for name, value in values.items()}
                response = client.post(self.rest_url(TimingSource), data, content_type="application/json")
                answers.put((response.status_code, response.json()))
            except Exception as error:
                answers.put((0, repr(error)))
            finally:
                connection.close()

        before = TimingSource.objects.count()
        threads = []
        for names in (("Left", "Right"), ("Right", "Left")):
            client = Client()
            client.force_login(self.user)
            threads.append(Thread(target=post, args=(client, self.source_from(*names)), daemon=True))
        # While the row of the domain is held, both requests come as far as they can: each has found its
        # half valid, because the other one is not stored yet.
        with transaction.atomic():
            list(TimingDomain.objects.select_for_update(no_key=True))
            for thread in threads:
                thread.start()
            self.wait_until_held_up(len(threads))
        outcomes = [answers.get(timeout=60) for _ in threads]
        for thread in threads:
            thread.join(60)
        self.assertCountEqual([status for status, _ in outcomes], [201, 400], outcomes)
        refused = next(body for status, body in outcomes if status == 400)
        self.assertIn(LOOP, str(refused))
        self.assertEqual(TimingSource.objects.count(), before + 1)

    def wait_until_held_up(self, number: int) -> None:
        """Wait until this number of other connections waits for a lock, directly or behind another one."""
        deadline = monotonic() + 60
        waiting = 0
        while monotonic() < deadline:
            with connection.cursor() as cursor:
                # Within a transaction the list of connections is read once only, unless it is cleared.
                cursor.execute("SELECT pg_stat_clear_snapshot()")
                cursor.execute(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND cardinality(pg_blocking_pids(pid)) > 0"
                )
                waiting = cursor.fetchone()[0]
            if waiting == number:
                return
            sleep(0.01)
        self.fail(f"{waiting} of {number} requests wait for the row of the domain.")


class Rule11Test(WaysTest):
    """The clock of a source is fixed, and so are the clock and the interface of a port in use."""

    @classmethod
    def make_rows(cls) -> None:
        """Create a source between two devices, an unused port, and a second clock on the first device."""
        lab, second = (cls.make_domain(name, "ieee1588-e2e") for name in ("Lab", "Second"))
        clock = cls.make_clock(lab, "One", "boundary")
        cls.second_clock = cls.make_clock(second, clock.device, "boundary")
        cls.receiving, cls.unused = cls.make_port(clock, "eth1"), cls.make_port(clock, "eth2")
        cls.sending = cls.make_port(cls.make_clock(lab, "Two", "boundary"), "eth1")
        cls.unused_sender = cls.make_port(cls.sending.clock, "eth2")
        cls.third_port = cls.make_port(cls.make_clock(lab, "Three", "boundary"), "eth1")
        cls.source = cls.make_source(cls.receiving, cls.sending)
        cls.new_interfaces = [cls.make_interface(port.clock.device, "eth9") for port in (cls.receiving, cls.sending)]

    def changes(self) -> list[Change]:
        """Return changes of the clock of a source, and of the clock and the interface of its ports."""
        clock = {"clock": ["The clock cannot change while a source uses the port."]}
        interface = {"interface": ["The interface cannot change while a source uses the port."]}
        own, upper = self.new_interfaces
        return [
            Change(
                self.source,
                {"clock": self.third_port.clock, "port": self.third_port},
                {"clock": ["The clock of a source cannot change."]},
                {"clock": self.source.clock, "port": self.unused},
            ),
            Change(self.receiving, {"clock": self.second_clock}, clock, other=self.unused),
            Change(self.receiving, {"interface": own}, interface, other=self.unused),
            Change(self.sending, {"interface": upper}, interface, other=self.unused_sender),
        ]

    def test_model(self) -> None:
        """Validation refuses such a change."""
        self.check_model()

    def test_form(self) -> None:
        """The edit form refuses such a change."""
        self.check_form()

    def test_csv(self) -> None:
        """An update by CSV import refuses such a change."""
        self.check_csv()

    def test_rest_update(self) -> None:
        """A REST update refuses such a change."""
        self.check_rest_update()


class Rule12Test(WaysTest):
    """A clock is active only with a reference or an active primary upstream and the values it announces."""

    NO_SOURCE = "An active clock needs a primary reference or a rank 1 source."
    UPSTREAM = "The upstream clock of the rank 1 source is not active."
    STAY = "The clock of this source is active and has to stay supplied."
    VALUES = [
        "An active T-GM needs a value for clock class.",
        "An active T-GM needs a value for clock accuracy.",
        "An active T-GM needs a value for offset scaled log variance.",
    ]

    @classmethod
    def make_rows(cls) -> None:
        """Create a planned chain, an active one, a planned clock below the active one and lone clocks."""
        cls.metro = cls.make_domain("Metro")
        cls.device = cls.make_device("New")
        cls.planned = cls.make_chain(cls.metro, ("P1", "P2", "P3"), ("t-gm", "t-bc", "t-tsc"))
        cls.active = cls.make_chain(cls.metro, ("A1", "A2", "A3"), ("t-gm", "t-bc", "t-tsc"), active=True)
        cls.sending = cls.make_port(cls.active.clocks[1], "extra")
        cls.ready = cls.make_clock(cls.metro, "Ready", "t-bc")
        cls.make_source(cls.make_port(cls.ready, "up"), cls.sending)
        cls.referenced = cls.make_clock(cls.metro, "Referenced", "t-bc", primary_reference="prtc-a")
        cls.gnss = cls.make_clock(
            cls.metro,
            "GNSS",
            "t-gm",
            primary_reference="gnss",
            clock_class=6,
            clock_accuracy=0x21,
            offset_scaled_log_variance=0x4E5D,
        )
        cls.activate(cls.referenced, cls.gnss)

    def new_rows(self) -> list[New]:
        """Return new active clocks without a source of time or without the values they need."""
        t_bc = {"domain": self.metro, "device": self.device, "role": "t-bc", "status": "active"}
        t_gm = {**t_bc, "role": "t-gm"}
        attributes = {"clock_class": 6, "clock_accuracy": 0x21, "offset_scaled_log_variance": 0x4E5D}
        reference = {"primary_reference": "prtc-a"}
        return [
            New(ClockNode, t_bc, {}, {ROW: [self.NO_SOURCE]}, {"status": "planned"}),
            New(ClockNode, t_bc, {}, {ROW: [self.NO_SOURCE]}, reference),
            New(
                ClockNode,
                {**t_gm, **attributes},
                {},
                {ROW: ["An active T-GM needs a primary reference."]},
                reference,
            ),
            New(
                ClockNode,
                {**t_gm, "primary_reference": "gnss"},
                {},
                {ROW: self.VALUES},
                {"primary_reference": "gnss", **attributes},
            ),
        ]

    def changes(self) -> list[Change]:
        """Return changes that make a clock active too early or leave an active clock without what it needs."""
        primary, planned_source = self.active.sources[3, 1], self.planned.sources[3, 1]
        return [
            Change(self.planned.clocks[1], {"status": "active"}, {ROW: [self.UPSTREAM]}, other=self.ready),
            Change(
                self.referenced, {"primary_reference": None}, {ROW: [self.NO_SOURCE]}, {"primary_reference": "prtc-b"}
            ),
            Change(self.gnss, {"clock_class": None}, {ROW: [self.VALUES[0]]}, {"clock_class": 7}),
            Change(primary, {"rank": 2}, {ROW: [self.STAY, self.NO_SOURCE]}, other=planned_source),
            Change(
                primary,
                {"upstream": self.planned.sources[3, 1].upstream},
                {ROW: [self.STAY, self.UPSTREAM]},
                {"upstream": self.sending},
            ),
        ]

    def test_model(self) -> None:
        """Validation refuses such an active clock and such a source."""
        self.check_model()

    def test_form(self) -> None:
        """The add and edit forms refuse such an active clock and such a source."""
        self.check_form()

    def test_bulk_edit(self) -> None:
        """The bulk edit page refuses such a status and such a rank."""
        self.check_bulk_edit()

    def test_csv(self) -> None:
        """The CSV import refuses such an active clock and such a source."""
        self.check_csv()

    def test_rest_create(self) -> None:
        """A REST create refuses such an active clock."""
        self.check_rest_create()

    def test_rest_update(self) -> None:
        """A REST update refuses such an active clock and such a source."""
        self.check_rest_update()

    def test_activate_action(self) -> None:
        """Activate refuses a clock without an active upstream with the reason, and takes it with its upstream."""
        gm, clock, _ = self.planned.clocks
        url = f"{self.rest_url(TimingDomain, self.metro.pk)}activate/"
        before = self.rows()
        response = self.client.post(url, {"clocks": [clock.pk]}, content_type="application/json")
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(
            response.json()["failures"], [{"id": clock.pk, "display": "P2 (Metro)", "reason": self.UPSTREAM}]
        )
        self.assertEqual(self.rows(), before)
        response = self.client.post(url, {"clocks": [clock.pk, gm.pk]}, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            {row.device.name: row.status for row in ClockNode.objects.filter(device__name__startswith="P")},
            {"P1": "active", "P2": "active", "P3": "planned"},
        )


class Rule13Test(WaysTest):
    """What supplies an active clock stays active and is not deleted."""

    @classmethod
    def make_rows(cls) -> None:
        """Create an active chain whose second clock has a fallback on a port of its own."""
        cls.metro = cls.make_domain("Metro")
        cls.plan = cls.make_chain(cls.metro, ("GM", "BC", "TSC"), ("t-gm", "t-bc", "t-tsc"), active=True)
        cls.gm, cls.bc, cls.tsc = cls.plan.clocks
        cls.primary = cls.plan.sources[2, 1]
        cls.fallback = cls.make_source(cls.make_port(cls.bc, "spare"), cls.primary.upstream, rank=2)

    def changes(self) -> list[Change]:
        """Return the two statuses an upstream of an active clock cannot take."""
        text = (
            "The clock cannot leave the active status, because it is the rank 1 upstream of 1 active clock "
            "without a primary reference."
        )
        return [
            Change(row, {"status": status}, {ROW: [text]}, other=self.tsc)
            for row, status in ((self.gm, "planned"), (self.bc, "decommissioning"))
        ]

    def test_model(self) -> None:
        """Validation refuses such a status."""
        self.check_model()

    def test_form(self) -> None:
        """The edit form refuses such a status."""
        self.check_form()

    def test_bulk_edit(self) -> None:
        """The bulk edit page refuses such a status."""
        self.check_bulk_edit()

    def test_csv(self) -> None:
        """An update by CSV import refuses such a status."""
        self.check_csv()

    def test_rest_update(self) -> None:
        """A REST update refuses such a status."""
        self.check_rest_update()

    def test_delete(self) -> None:
        """The primary source and its receiving port are kept in all four ways, a fallback and its port are not."""
        text = (
            "The rank 1 source of an active clock without a primary reference cannot be deleted, and neither can "
            "its receiving port. Make another source primary or take the clock out of the active status first."
        )
        for delete, refused, deleted in (
            (self.delete_on_page, 302, 302),
            (self.delete_on_bulk_page, 302, 302),
            (self.delete_by_rest, 400, 204),
            (self.delete_by_bulk_rest, 400, 204),
        ):
            for kept, spare in ((self.primary, self.fallback), (self.primary.port, self.fallback.port)):
                with self.subTest(way=delete.__name__, row=str(kept)):
                    before = self.rows()
                    status, answer = delete(self.user, kept)
                    self.assertEqual(status, refused, answer)
                    self.assertIn(text, answer)
                    self.assertEqual(self.rows(), before)
                    with self.undone():
                        self.assertEqual(delete(self.user, spare)[0], deleted)
                        self.assertFalse(type(spare).objects.filter(pk=spare.pk).exists())
                        self.assertTrue(type(kept).objects.filter(pk=kept.pk).exists())


class DELWAYSTest(WaysTest):
    """What the plan uses cannot be deleted on any page or through the REST API; what it does not use can."""

    @classmethod
    def make_rows(cls) -> None:
        """Create a plan that uses a row of every protected kind, and an unused row of each kind."""
        used, unused = (Tenant.objects.create(name=name, slug=name.lower()) for name in ("Used", "Unused"))
        domain = cls.make_domain("Domain", "g8275-2", tenant=used)
        upper, lower = cls.make_clock(domain, "Upper", "t-gm"), cls.make_clock(domain, "Lower", "t-bc-p")
        sending = cls.make_port(upper)
        sending.ip_address = cls.make_address(sending.interface, "10.0.0.1/32")
        cls.store(sending)
        source = cls.make_source(cls.make_port(lower), sending)
        spare_clock = cls.make_clock(domain, "Spare", "t-bc-p")
        # Each protected row, a row that keeps it, and a row of the same kind that nothing keeps.
        cls.kept = [
            (used, domain, unused),
            (domain, upper, cls.make_domain("Unused")),
            (upper.device, upper, cls.make_device("Unused")),
            (sending.interface, sending, cls.make_interface(upper.device, "unused")),
            (sending.ip_address, sending, cls.make_address(None, "10.0.0.2/32")),
            (sending, source, cls.make_port(upper, "spare")),
            (upper, source, spare_clock),
        ]

    def check_deletion(self, delete: Callable[..., tuple[int, str]], refused: int, deleted: int, bulk: bool) -> None:
        """Delete every protected row in one way, in bulk together with the unused row, and then the unused row alone.

        The refusal has to name the row that keeps the protected one; only the REST bulk deletion counts such rows
        and names the protected one by its ID.
        """
        for row, keeper, unused in self.kept:
            with self.subTest(row=repr(row)):
                before = self.rows()
                status, answer = delete(self.user, *([row, unused] if bulk else [row]))
                self.assertEqual(status, refused, answer)
                self.assertIn("Unable to delete", answer)
                if delete == self.delete_by_bulk_rest:
                    self.assertEqual([error["id"] for error in json.loads(answer)["errors"]], [row.pk])
                    self.assertIn("prevent deletion", answer)
                else:
                    self.assertIn(str(keeper), answer)
                self.assertEqual(self.rows(), before)
                manager = type(row)._base_manager
                self.assertEqual(manager.filter(pk__in=[row.pk, unused.pk]).count(), 2)
                with self.undone():
                    self.assertEqual(delete(self.user, unused)[0], deleted)
                    self.assertEqual(list(manager.filter(pk__in=[row.pk, unused.pk])), [row])

    def test_ui_delete(self) -> None:
        """The delete page of a row keeps it and says what uses it."""
        self.check_deletion(self.delete_on_page, 302, 302, bulk=False)

    def test_bulk_delete(self) -> None:
        """The bulk delete page keeps the whole selection and says what uses it."""
        self.check_deletion(self.delete_on_bulk_page, 302, 302, bulk=True)

    def test_rest_delete(self) -> None:
        """A REST deletion answers with status 409 and what uses the row."""
        self.check_deletion(self.delete_by_rest, 409, 204, bulk=False)

    def test_rest_bulk_delete(self) -> None:
        """A REST bulk deletion answers with status 409 and keeps the whole selection."""
        self.check_deletion(self.delete_by_bulk_rest, 409, 204, bulk=True)


class FillCase(WaysTest):
    """What the tests of filled values share: rows that are given, and the values that have to be stored."""

    model: type[Model]
    fields: tuple[str, ...]

    def fill_cases(self) -> list[tuple[Values, tuple[int | None, ...]]]:
        """Return new rows and the values of the fields that have to be stored for them."""
        return []

    def emptied_rows(self) -> list[tuple[Any, tuple[int | None, ...]]]:
        """Return stored rows with other values, and what has to be stored when all fields are emptied."""
        return []

    def stored_values(self, row: Any) -> tuple[int | None, ...]:
        """Return the values of the fields as they are stored."""
        return type(row).objects.values_list(*self.fields).get(pk=row.pk)

    def check_filled(self, write: Writer, explicit: bool) -> None:
        """Write new rows in one way and compare what is stored.

        With ``explicit`` the empty fields are sent as empty values, otherwise they are not sent.
        """
        for values, expected in self.fill_cases():
            with self.subTest(values=values, explicit=explicit), self.undone():
                empty: Values = dict.fromkeys(self.fields) if explicit else {}
                self.assertEqual(write(self.model, {**empty, **values}), {})
                self.assertEqual(self.stored_values(self.model._base_manager.latest("pk")), expected)
                if write == self.write_rest:
                    self.assertEqual(tuple(self.answer[name] for name in self.fields), expected)

    def check_refilled(self, write: Writer) -> None:
        """Empty all fields of stored rows in one way and compare what is stored."""
        for row, expected in self.emptied_rows():
            with self.subTest(row=str(row)), self.undone():
                self.assertNotEqual(self.stored_values(row), expected)
                self.assertEqual(write(row, dict.fromkeys(self.fields)), {})
                self.assertEqual(self.stored_values(row), expected)
                if write in (self.write_rest, self.replace_rest):
                    self.assertEqual(tuple(self.answer[name] for name in self.fields), expected)

    def check_bulk_refilled(self) -> None:
        """Set all fields of all stored rows to empty in one bulk edit and compare what is stored."""
        cases = self.emptied_rows()
        for row, expected in cases:
            self.assertNotEqual(self.stored_values(row), expected)
        self.assertEqual(self.bulk_edit([row for row, _ in cases], dict.fromkeys(self.fields)), {})
        for row, expected in cases:
            with self.subTest(row=str(row)):
                self.assertEqual(self.stored_values(row), expected)


class FILWAYSTest(FillCase):
    """The empty PTP attributes of a clock are filled alike in every way, and given ones are kept."""

    model = ClockNode
    fields = CLOCK_ATTRIBUTES

    PRTC_B = (6, 0x21, 0x4932, 128, 128, 128)
    T_BC = (248, 0xFE, 0xFFFF, 128, 128, 128)
    T_TSC = (255, 0xFE, 0xFFFF, 128, 255, 128)
    SLAVE = (255, None, None, None, None, None)
    NOTHING = (None,) * 6

    @classmethod
    def make_rows(cls) -> None:
        """Create a domain of each kind, a device for new clocks, and clocks with other values than the table's."""
        cls.metro = cls.make_domain("Metro")
        cls.partial = cls.make_domain("Partial", "g8275-2")
        cls.frequency = cls.make_domain("Frequency", "g8265-1")
        cls.lab = cls.make_domain("Lab", "ieee1588-e2e")
        cls.device = cls.make_device("New")
        cls.gm = cls.make_clock(
            cls.metro, "GM", "t-gm", primary_reference="prtc-b", clock_class=7, clock_accuracy=0x22, priority2=5
        )
        cls.bc = cls.make_clock(cls.metro, "BC", "t-bc", clock_class=165, priority2=0, local_priority=1)
        cls.partial_tsc = cls.make_clock(cls.partial, "TSC", "t-tsc-p", clock_class=248, local_priority=9)
        cls.boundary = cls.make_clock(cls.lab, "Boundary", "boundary", clock_class=248, priority1=1)

    def fill_cases(self) -> list[tuple[Values, tuple[int | None, ...]]]:
        """Return new clocks of the profiles that fill, with and without given values, and of one that does not."""
        t_gm = {"domain": self.metro, "device": self.device, "role": "t-gm"}
        return [
            ({**t_gm, "primary_reference": "prtc-b"}, self.PRTC_B),
            (
                {**t_gm, "primary_reference": "eprtc", "clock_class": 7, "priority2": 0},
                (7, 0x20, 0x448D, 128, 0, 128),
            ),
            ({**t_gm, "role": "t-tsc"}, self.T_TSC),
            ({**t_gm, "role": "t-tc"}, self.NOTHING),
            ({"domain": self.partial, "device": self.device, "role": "t-bc-p"}, self.T_BC),
            ({"domain": self.frequency, "device": self.device, "role": "packet-slave"}, self.SLAVE),
            ({"domain": self.lab, "device": self.device, "role": "boundary"}, self.NOTHING),
        ]

    def emptied_rows(self) -> list[tuple[Any, tuple[int | None, ...]]]:
        """Return the stored clocks and what the table has for them."""
        return [
            (self.gm, self.PRTC_B),
            (self.bc, self.T_BC),
            (self.partial_tsc, self.T_TSC),
            (self.boundary, self.NOTHING),
        ]

    def test_model(self) -> None:
        """A validated and a plain save fill the same values."""
        self.check_filled(self.write_model, explicit=False)
        self.check_refilled(self.write_model)
        for values, expected in self.fill_cases():
            with self.subTest(saved=values), self.undone():
                clock = ClockNode(**values)
                clock.save()
                self.assertEqual(self.stored_values(clock), expected)

    def test_form(self) -> None:
        """The add form fills empty fields and the edit form emptied ones."""
        self.check_filled(self.write_form, explicit=True)
        self.check_refilled(self.write_form)

    def test_bulk_edit(self) -> None:
        """The bulk edit page fills the fields it is asked to empty."""
        self.check_bulk_refilled()

    def test_csv(self) -> None:
        """The CSV import fills missing columns, empty cells and the emptied cells of an update."""
        self.check_filled(self.write_csv, explicit=False)
        self.check_filled(self.write_csv, explicit=True)
        self.check_refilled(self.write_csv)

    def test_rest_create(self) -> None:
        """A REST create fills missing and null values and answers with them."""
        self.check_filled(self.write_rest, explicit=False)
        self.check_filled(self.write_rest, explicit=True)

    def test_rest_update(self) -> None:
        """A REST update to null fills the values again and answers with them."""
        self.check_refilled(self.write_rest)
        self.check_refilled(self.replace_rest)


class PortFillWaysTest(FillCase):
    """The empty local priority and message intervals of a port are filled alike in every way."""

    model = TimingPort
    fields = ("local_priority", *INTERVAL_FIELDS)

    FULL = (128, -3, -4, -4, None)
    PRIORITY = (128, None, None, None, None)
    NOTHING = (None,) * 5

    @classmethod
    def make_rows(cls) -> None:
        """Create a clock with a port under each kind of profile; the ports have other values than the filled ones."""
        given: dict[str, Values] = {
            "g8275-1": {"local_priority": 7},
            "g8275-2": {"local_priority": 7, "log_announce_interval": 0, "log_sync_interval": -7},
            "ieee1588-e2e": {"log_announce_interval": 1, "log_min_delay_req_interval": 2},
        }
        roles = {"g8275-1": "t-bc", "g8275-2": "t-bc-p", "ieee1588-e2e": "boundary"}
        cls.ports = {
            profile: cls.make_port(cls.make_clock(cls.make_domain(profile, profile), profile, role), **given[profile])
            for profile, role in roles.items()
        }
        cls.tc = cls.make_clock(cls.ports["g8275-1"].clock.domain, "TC", "t-tc")

    def fill_cases(self) -> list[tuple[Values, tuple[int | None, ...]]]:
        """Return new ports of each kind of profile, of a T-TC, and one with a given value."""
        full, partial, lab = (port.clock for port in self.ports.values())
        ports = [
            {
                "clock": clock,
                "interface": self.make_interface(clock.device, "eth2"),
                "master_only": False,
            }
            for clock in (full, partial, lab, self.tc)
        ]
        return [
            (ports[0], self.FULL),
            (ports[1], self.PRIORITY),
            (ports[2], self.NOTHING),
            (ports[3], self.FULL),
            ({**ports[0], "local_priority": 1, "log_sync_interval": -4}, (1, -3, -4, -4, None)),
            ({**ports[1], "log_sync_interval": 0}, (128, None, 0, None, None)),
        ]

    def emptied_rows(self) -> list[tuple[Any, tuple[int | None, ...]]]:
        """Return the stored ports and what is filled for them."""
        return list(zip(self.ports.values(), (self.FULL, self.PRIORITY, self.NOTHING), strict=True))

    def test_model(self) -> None:
        """A validated and a plain save fill the same values."""
        self.check_filled(self.write_model, explicit=False)
        self.check_refilled(self.write_model)
        for values, expected in self.fill_cases():
            with self.subTest(saved=values), self.undone():
                port = TimingPort(**values)
                port.save()
                self.assertEqual(self.stored_values(port), expected)

    def test_form(self) -> None:
        """The add form fills empty fields and the edit form emptied ones."""
        self.check_filled(self.write_form, explicit=True)
        self.check_refilled(self.write_form)

    def test_bulk_edit(self) -> None:
        """The bulk edit page fills the fields it is asked to empty."""
        self.check_bulk_refilled()

    def test_csv(self) -> None:
        """The CSV import fills missing columns, empty cells and the emptied cells of an update."""
        self.check_filled(self.write_csv, explicit=False)
        self.check_filled(self.write_csv, explicit=True)
        self.check_refilled(self.write_csv)

    def test_rest_create(self) -> None:
        """A REST create fills missing and null values and answers with them."""
        self.check_filled(self.write_rest, explicit=False)
        self.check_filled(self.write_rest, explicit=True)

    def test_rest_update(self) -> None:
        """A REST update to null fills the values again and answers with them."""
        self.check_refilled(self.write_rest)
        self.check_refilled(self.replace_rest)


class UniqueDeviceDomainTest(WaysTest):
    """A device has at most one clock per domain."""

    ERRORS = {"device": ["The device already has a clock in this domain."]}

    @classmethod
    def make_rows(cls) -> None:
        """Create a device with clocks in two domains, one with a clock in a third, and a free device."""
        cls.metro, cls.other, cls.third = (cls.make_domain(name) for name in ("Metro", "Other", "Third"))
        cls.device, cls.second, cls.free = (cls.make_device(name) for name in ("Device", "Second", "Free"))
        cls.clock = cls.make_clock(cls.metro, cls.device, "t-bc")
        cls.make_clock(cls.other, cls.device, "t-bc")
        cls.second_clock = cls.make_clock(cls.metro, cls.second, "t-bc")

    def new_rows(self) -> list[New]:
        """Return a second clock of the device in the domain."""
        values = {"domain": self.metro, "device": self.free, "role": "t-bc"}
        return [
            New(ClockNode, values, {"device": self.device}, self.ERRORS),
            New(ClockNode, {**values, "device": self.device}, {}, self.ERRORS, {"domain": self.third}),
        ]

    def changes(self) -> list[Change]:
        """Return changes of the device alone and of the domain alone."""
        return [
            Change(self.second_clock, {"device": self.device}, self.ERRORS, {"device": self.free}),
            Change(self.clock, {"domain": self.other}, self.ERRORS, {"domain": self.third}),
        ]

    def test_model(self) -> None:
        """Validation refuses such a clock."""
        self.check_model()

    def test_form(self) -> None:
        """The add and edit forms refuse such a clock."""
        self.check_form()

    def test_csv(self) -> None:
        """The CSV import refuses such a clock, also in an update with only one of the two columns."""
        self.check_csv()

    def test_rest_create(self) -> None:
        """A REST create refuses such a clock."""
        self.check_rest_create()

    def test_rest_update(self) -> None:
        """A REST update refuses such a clock."""
        self.check_rest_update()


class UniqueClockInterfaceTest(WaysTest):
    """A clock has at most one port on an interface."""

    ERRORS = {"interface": ["The clock already has a port on this interface."]}

    @classmethod
    def make_rows(cls) -> None:
        """Create clocks of three domains on one device; two of them have ports on the same interface."""
        device = cls.make_device("Device")
        cls.clock, cls.second, cls.third = (
            cls.make_clock(cls.make_domain(name), device, "t-bc") for name in ("Metro", "Second", "Third")
        )
        cls.port = cls.make_port(cls.clock, "eth1")
        cls.other_port = cls.make_port(cls.clock, "eth2")
        cls.make_port(cls.second, "eth1")
        cls.free = cls.make_interface(device, "eth3")

    def new_rows(self) -> list[New]:
        """Return a second port of the clock on the interface."""
        values = {"clock": self.clock, "interface": self.port.interface, "master_only": False}
        return [
            New(TimingPort, values, {}, self.ERRORS, {"interface": self.free}),
            New(TimingPort, values, {}, self.ERRORS, {"clock": self.third}),
        ]

    def changes(self) -> list[Change]:
        """Return changes of the interface alone and of the clock alone."""
        return [
            Change(self.other_port, {"interface": self.port.interface}, self.ERRORS, {"interface": self.free}),
            Change(self.port, {"clock": self.second}, self.ERRORS, {"clock": self.third}),
        ]

    def test_model(self) -> None:
        """Validation refuses such a port."""
        self.check_model()

    def test_form(self) -> None:
        """The add and edit forms refuse such a port."""
        self.check_form()

    def test_csv(self) -> None:
        """The CSV import refuses such a port, also in an update that names only the clock or the interface."""
        self.check_csv()

    def test_rest_create(self) -> None:
        """A REST create refuses such a port."""
        self.check_rest_create()

    def test_rest_update(self) -> None:
        """A REST update refuses such a port."""
        self.check_rest_update()


class UniqueClockRankTest(WaysTest):
    """No write gives a source a rank another source of its clock has at that moment."""

    @classmethod
    def make_rows(cls) -> None:
        """Create a clock with the ranks 1 and 2, and another clock with rank 1."""
        domain = cls.make_domain("Lab", "ieee1588-e2e")
        cls.sending = cls.make_port(cls.make_clock(domain, "Upper", "boundary"))
        cls.receiving = cls.make_port(cls.make_clock(domain, "Lower", "boundary"))
        cls.first, cls.second = (cls.make_source(cls.receiving, cls.sending, rank=rank) for rank in (1, 2))
        cls.make_source(cls.make_port(cls.make_clock(domain, "Other", "boundary")), cls.sending, rank=3)

    @staticmethod
    def used(rank: int) -> Errors:
        """Return the message for a rank in use."""
        return {"rank": [f"Another source of the clock already has rank {rank}."]}

    def new_rows(self) -> list[New]:
        """Return a third source with a rank in use; rank 3 is used by another clock only."""
        values = {"clock": self.receiving.clock, "rank": 3, "port": self.receiving, "upstream": self.sending}
        return [New(TimingSource, values, {"rank": rank}, self.used(rank)) for rank in (1, 2)]

    def changes(self) -> list[Change]:
        """Return changes of each source to the rank of the other one."""
        return [
            Change(self.first, {"rank": 2}, self.used(2), {"rank": 3}),
            Change(self.second, {"rank": 1}, self.used(1), {"rank": 3}),
        ]

    def test_model(self) -> None:
        """Validation refuses a used rank."""
        self.check_model()

    def test_form(self) -> None:
        """The add and edit forms refuse a used rank."""
        self.check_form()

    def test_bulk_edit(self) -> None:
        """The bulk edit page refuses a used rank, and one free rank for two sources."""
        self.check_bulk_edit()
        before = self.rows()
        errors = self.bulk_edit([self.first, self.second], {"rank": 7})
        self.assertEqual(errors, {ROW: self.used(7)["rank"]})
        self.assertEqual(self.rows(), before)

    def test_csv(self) -> None:
        """The CSV import refuses a used rank, also in an update by ID and rank that exchanges two ranks."""
        self.check_csv()
        before = self.rows()
        lines = [{"id": str(row.pk), "rank": rank} for row, rank in ((self.first, "2"), (self.second, "1"))]
        self.assertEqual(self.import_cells(TimingSource, *lines), {ROW: self.used(2)["rank"]})
        self.assertEqual(self.rows(), before)

    def test_rest_create(self) -> None:
        """A REST create refuses a used rank, and one free rank for two new sources of one request."""
        self.check_rest_create()
        before = self.rows()
        new = {"clock": self.receiving.clock.pk, "rank": 7, "port": self.receiving.pk, "upstream": self.sending.pk}
        response = self.rest("post", TimingSource, [new, new])
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn(self.used(7)["rank"][0], response.content.decode())
        self.assertEqual(self.rows(), before)

    def test_rest_update(self) -> None:
        """PATCH, PUT and a bulk PATCH that exchanges two ranks are refused."""
        self.check_rest_update()
        before = self.rows()
        swap = [{"id": self.first.pk, "rank": 2}, {"id": self.second.pk, "rank": 1}]
        response = self.rest("patch", TimingSource, swap)
        self.assertEqual(response.status_code, 400, response.content)
        for rank in (1, 2):
            self.assertIn(self.used(rank)["rank"][0], response.content.decode())
        self.assertEqual(self.rows(), before)
        free = [{"id": self.first.pk, "rank": 8}, {"id": self.second.pk, "rank": 9}]
        response = self.rest("patch", TimingSource, free)
        self.assertEqual(response.status_code, 200, response.content)
        self.assert_stored(self.first, {"rank": 8})
        self.assert_stored(self.second, {"rank": 9})


class UniqueInterfaceDomainTest(WaysTest):
    """An interface carries at most one port per domain, also when two clocks could use it."""

    ERRORS = {"interface": ["Another clock of the same domain already has a port on this interface."]}

    @classmethod
    def make_rows(cls) -> None:
        """Create a chassis whose members have clocks in one domain, and a clock of another domain on the second."""
        metro = cls.make_domain("Metro")
        cls.first, cls.second = (cls.make_clock(metro, name, "t-bc") for name in ("Member 1", "Member 2"))
        cls.make_chassis("Chassis", cls.first.device, cls.second.device)
        cls.taken = cls.make_port(cls.first, "shared").interface
        cls.free = cls.make_interface(cls.first.device, "free")
        cls.port = cls.make_port(cls.second, "own")
        cls.elsewhere = cls.make_clock(cls.make_domain("Other"), cls.second.device, "t-bc")
        cls.elsewhere_port = cls.make_port(cls.elsewhere, "shared")
        cls.elsewhere_port.interface = cls.taken
        cls.store(cls.elsewhere_port)
        cls.elsewhere_free = cls.make_port(cls.elsewhere, "spare")
        # Left over from the port that was moved; the name has to stand for the first member's interface.
        cls.second.device.interfaces.filter(name="shared").delete()

    def new_rows(self) -> list[New]:
        """Return a port of the second clock on the interface the first one uses."""
        values = {"clock": self.second, "interface": self.free, "master_only": False}
        return [New(TimingPort, values, {"interface": self.taken}, self.ERRORS)]

    def changes(self) -> list[Change]:
        """Return a change of the interface alone, and one of the clock that leads into the domain."""
        return [
            Change(self.port, {"interface": self.taken}, self.ERRORS, {"interface": self.free}),
            Change(self.elsewhere_port, {"clock": self.second}, self.ERRORS, other=self.elsewhere_free),
        ]

    def test_model(self) -> None:
        """Validation refuses such a port."""
        self.check_model()

    def test_form(self) -> None:
        """The add and edit forms refuse such a port."""
        self.check_form()

    def test_csv(self) -> None:
        """The CSV import refuses such a port, also in an update without the columns of the clock."""
        self.check_csv()

    def test_rest_create(self) -> None:
        """A REST create refuses such a port."""
        self.check_rest_create()

    def test_rest_update(self) -> None:
        """A REST update refuses such a port."""
        self.check_rest_update()


class SlaveOnlyRoleTest(WaysTest):
    """Only an ordinary clock can be set to slave only."""

    ERRORS = {"slave_only": ["Only a clock with the role Ordinary can be set to slave only."]}

    @classmethod
    def make_rows(cls) -> None:
        """Create a clock of another role, an ordinary and a slave-only one, and a device for new clocks."""
        cls.lab = cls.make_domain("Lab", "ieee1588-e2e")
        cls.device = cls.make_device("New")
        cls.boundary = cls.make_clock(cls.lab, "Boundary", "boundary")
        cls.ordinary = cls.make_clock(cls.lab, "Ordinary", "ordinary")
        cls.slave = cls.make_clock(cls.lab, "Slave", "ordinary", slave_only=True)

    def new_rows(self) -> list[New]:
        """Return a slave-only boundary clock."""
        values = {"domain": self.lab, "device": self.device, "role": "boundary"}
        slave = {"slave_only": True}
        return [New(ClockNode, values, slave, self.ERRORS, {"role": "ordinary", **slave})]

    def changes(self) -> list[Change]:
        """Return the change to slave only, and the change of a slave-only clock to another role."""
        return [
            Change(self.boundary, {"slave_only": True}, self.ERRORS, other=self.ordinary),
            Change(self.slave, {"role": "boundary"}, self.ERRORS, {"role": "boundary", "slave_only": False}),
        ]

    def test_model(self) -> None:
        """Validation refuses such a clock."""
        self.check_model()

    def test_form(self) -> None:
        """The add and edit forms refuse such a clock."""
        self.check_form()

    def test_bulk_edit(self) -> None:
        """The bulk edit page refuses such a change."""
        self.check_bulk_edit()

    def test_csv(self) -> None:
        """The CSV import refuses such a clock."""
        self.check_csv()

    def test_rest_create(self) -> None:
        """A REST create refuses such a clock."""
        self.check_rest_create()

    def test_rest_update(self) -> None:
        """A REST update refuses such a clock."""
        self.check_rest_update()


class PortProfileCase(WaysTest):
    """What the tests of the fields share that only some profiles know: clocks of three profiles on one device."""

    @classmethod
    def make_rows(cls) -> None:
        """Create a clock with a port under each of the profiles, all on the same interface."""
        device = cls.make_device("Device")
        cls.full, cls.partial, cls.lab = (
            cls.make_port(cls.make_clock(cls.make_domain(profile, profile), device, role))
            for profile, role in (("g8275-1", "t-bc"), ("g8275-2", "t-bc-p"), ("ieee1588-e2e", "boundary"))
        )
        cls.free = cls.make_interface(device, "eth2")

    def new_port(self, refused: TimingPort, accepted: TimingPort, values: Values, errors: Errors) -> New:
        """Return a new port with these values, refused for the one clock and accepted for the other."""
        port = {"clock": refused.clock, "interface": self.free, "master_only": False}
        return New(TimingPort, port, values, errors, {"clock": accepted.clock, **values})


class IpTransportTest(PortProfileCase):
    """A port has an IP address only under a UDP transport."""

    ERRORS = {"ip_address": ["A port has an IP address only with a UDP transport."]}

    @classmethod
    def make_rows(cls) -> None:
        """Assign an address to the interface of the ports."""
        super().make_rows()
        cls.address = cls.make_address(cls.full.interface, "10.0.0.1/32")

    def new_rows(self) -> list[New]:
        """Return a port with an address in an Ethernet domain."""
        return [self.new_port(self.full, self.partial, {"ip_address": self.address}, self.ERRORS)]

    def changes(self) -> list[Change]:
        """Return the same address for a stored port."""
        return [Change(self.full, {"ip_address": self.address}, self.ERRORS, other=self.partial)]

    def test_model(self) -> None:
        """Validation refuses such an address."""
        self.check_model()

    def test_form(self) -> None:
        """The add and edit forms refuse such an address."""
        self.check_form()

    def test_csv(self) -> None:
        """The CSV import refuses such an address."""
        self.check_csv()

    def test_rest_create(self) -> None:
        """A REST create refuses such an address."""
        self.check_rest_create()

    def test_rest_update(self) -> None:
        """A REST update refuses such an address."""
        self.check_rest_update()


class MulticastProfileTest(PortProfileCase):
    """A port has a multicast address only under G.8275.1."""

    ERRORS = {"multicast_address": ["A port has no multicast address under G.8275.2."]}
    VALUES = {"multicast_address": "01-1B-19-00-00-00"}

    def new_rows(self) -> list[New]:
        """Return a port with such an address under G.8275.2."""
        return [self.new_port(self.partial, self.full, self.VALUES, self.ERRORS)]

    def changes(self) -> list[Change]:
        """Return the same address for a stored port."""
        return [Change(self.partial, self.VALUES, self.ERRORS, other=self.full)]

    def test_model(self) -> None:
        """Validation refuses such an address."""
        self.check_model()

    def test_form(self) -> None:
        """The add and edit forms refuse such an address."""
        self.check_form()

    def test_bulk_edit(self) -> None:
        """The bulk edit page refuses such an address."""
        self.check_bulk_edit()

    def test_csv(self) -> None:
        """The CSV import refuses such an address."""
        self.check_csv()

    def test_rest_create(self) -> None:
        """A REST create refuses such an address."""
        self.check_rest_create()

    def test_rest_update(self) -> None:
        """A REST update refuses such an address."""
        self.check_rest_update()


class LocalPriorityProfileTest(PortProfileCase):
    """A port has a local priority only under G.8275.1 and G.8275.2."""

    ERRORS = {"local_priority": ["A port has no local priority under IEEE 1588 end-to-end."]}
    VALUES = {"local_priority": 7}

    def new_rows(self) -> list[New]:
        """Return a port with a priority under another profile, and the two profiles that know it."""
        return [self.new_port(self.lab, accepted, self.VALUES, self.ERRORS) for accepted in (self.full, self.partial)]

    def changes(self) -> list[Change]:
        """Return the same priority for a stored port."""
        return [Change(self.lab, self.VALUES, self.ERRORS, other=accepted) for accepted in (self.full, self.partial)]

    def test_model(self) -> None:
        """Validation refuses such a priority."""
        self.check_model()

    def test_form(self) -> None:
        """The add and edit forms refuse such a priority."""
        self.check_form()

    def test_bulk_edit(self) -> None:
        """The bulk edit page refuses such a priority."""
        self.check_bulk_edit()

    def test_csv(self) -> None:
        """The CSV import refuses such a priority."""
        self.check_csv()

    def test_rest_create(self) -> None:
        """A REST create refuses such a priority."""
        self.check_rest_create()

    def test_rest_update(self) -> None:
        """A REST update refuses such a priority."""
        self.check_rest_update()


class MasterOnlyRequiredTest(WaysTest):
    """A port is master only or not; no way in stores a port without an answer."""

    REQUIRED = {"master_only": ["This field is required."]}

    @classmethod
    def make_rows(cls) -> None:
        """Create a clock whose role allows both values, with one port that is master only."""
        cls.clock = cls.make_clock(cls.make_domain("Metro"), "BC", "t-bc")
        cls.port = cls.make_port(cls.clock, master_only=True)
        cls.values = {"clock": cls.clock, "interface": cls.make_interface(cls.clock.device, "eth2")}

    def check_answers(self, write: Writer) -> None:
        """Assert that a way in stores yes and no for a new port."""
        for answer in (True, False):
            with self.subTest(answer=answer), self.undone():
                self.assertEqual(write(TimingPort, {**self.values, "master_only": answer}), {})
                self.assert_stored(TimingPort.objects.latest("pk"), {**self.values, "master_only": answer})

    def check_changed_answer(self, write: Writer) -> None:
        """Assert that a way in changes the stored yes to no."""
        with self.undone():
            self.assertEqual(write(self.port, {"master_only": False}), {})
            self.assert_stored(self.port, {"master_only": False})

    def test_model(self) -> None:
        """Validation refuses a new and a stored port without an answer."""
        errors = {"master_only": ["“None” value must be either True or False."]}
        self.assert_refused_by(self.write_model, TimingPort, self.values, errors)
        self.assert_refused_by(self.write_model, self.port, {"master_only": None}, errors)
        self.check_answers(self.write_model)
        self.check_changed_answer(self.write_model)

    def test_form(self) -> None:
        """The add and edit forms refuse an empty answer and a missing one."""
        self.assert_refused_by(self.write_form, TimingPort, self.values, self.REQUIRED)
        self.assert_refused_by(self.write_form, self.port, {"master_only": None}, self.REQUIRED)
        before = self.rows()
        for url, row in (
            (self.page_url(TimingPort, "add"), TimingPort(**self.values)),
            (self.page_url(TimingPort, "edit", self.port.pk), self.port),
        ):
            data = self.form_data(row)
            del data["master_only"]
            self.assertEqual(self.submit_form(url, data), self.REQUIRED)
        self.assertEqual(self.rows(), before)
        self.check_answers(self.write_form)
        self.check_changed_answer(self.write_form)

    def test_bulk_edit(self) -> None:
        """The bulk edit page offers yes and no only, and "set null" does not empty the field."""
        url = self.page_url(TimingPort, "bulk_edit")
        form = self.client.post(url, {"pk": [self.port.pk]}).context["form"]
        answers = [value for value, _ in form.fields["master_only"].widget.choices if value not in ("", "1", None)]
        self.assertEqual(len(answers), 2, answers)
        self.assertNotIn("master_only", form.nullable_fields)
        before = self.rows()[2]
        # The same request changes another field, so that it is seen to be carried out.
        data = {"pk": [self.port.pk], "_apply": "1", "_nullify": ["master_only"], "delay_asymmetry_ns": "5"}
        self.assertEqual(self.submit_form(url, data), {})
        self.assert_stored(self.port, {"master_only": True, "delay_asymmetry_ns": 5})
        self.assertEqual(len(self.rows()[2]), len(before))
        self.check_changed_answer(self.write_bulk_edit)

    def test_csv(self) -> None:
        """The CSV import refuses a missing column, an empty cell and an update that empties the cell."""
        self.assert_refused_by(self.write_csv, TimingPort, self.values, self.REQUIRED)
        self.assert_refused_by(self.write_csv, TimingPort, {**self.values, "master_only": None}, self.REQUIRED)
        self.assert_refused_by(self.write_csv, self.port, {"master_only": None}, self.REQUIRED)
        self.check_answers(self.write_csv)
        self.check_changed_answer(self.write_csv)

    def test_rest_create(self) -> None:
        """A REST create refuses a missing value and null."""
        self.assert_refused_by(self.write_rest, TimingPort, self.values, self.REQUIRED)
        null = {"master_only": ["This field may not be null."]}
        self.assert_refused_by(self.write_rest, TimingPort, {**self.values, "master_only": None}, null)
        self.check_answers(self.write_rest)

    def test_rest_update(self) -> None:
        """A REST update refuses null."""
        null = {"master_only": ["This field may not be null."]}
        for write in (self.write_rest, self.replace_rest):
            self.assert_refused_by(write, self.port, {"master_only": None}, null)
            self.check_changed_answer(write)
