"""The REST API: every field, every way to write, and the fixed keys of the actions' answers."""

from typing import Any, ClassVar

from core.models import ObjectChange, ObjectType
from django.db import connection
from django.db.models import Model
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from drf_spectacular.drainage import GENERATOR_STATS
from drf_spectacular.generators import SchemaGenerator
from extras.models import CustomField, Tag
from tenancy.models import Tenant
from users.models import Owner

from netbox_timing.choices import (
    ClockStatusChoices,
    MulticastAddressChoices,
    ProfileChoices,
    QualityLevelChoices,
    RoleChoices,
    SynceOptionChoices,
)
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.tests.rest import MODELS, ActionCase, RestCase

HOST = "http://testserver"
API = f"{HOST}/api/plugins/timing"


class ModelAPICase(RestCase):
    """A plan with a value in every field, and what the tests of the four models share.

    ``Core`` works with G.8275.1: ``BC`` has two sources from ``GM``. ``Partial`` works with G.8275.2:
    ``PB`` has one from ``PM``. A subclass names its model, the full answer for one row, and the filters.
    """

    model: ClassVar[type[Model]]
    brief: ClassVar[set[str]]

    @classmethod
    def setUpTestData(cls) -> None:
        """Create the plan."""
        super().setUpTestData()
        cls.tenant = Tenant.objects.create(name="Operator", slug="operator")
        cls.owner = Owner.objects.create(name="Transport team")
        cls.tag = Tag.objects.create(name="Lab", slug="lab")
        note = CustomField.objects.create(name="note", type="text")
        note.object_types.set([ObjectType.objects.get_for_model(model) for model in MODELS])
        texts: dict[str, Any] = {"owner": cls.owner, "custom_field_data": {"note": "hello"}}

        cls.core = cls.make_domain(
            "Core",
            tenant=cls.tenant,
            network_limit_ns=1100,
            dynamic_allowance_ns=200,
            synce_option=SynceOptionChoices.OPTION_1,
            description="Mobile core",
            comments="Two rooms",
            **texts,
        )
        cls.partial = cls.make_domain("Partial", ProfileChoices.G8275_2)
        cls.peer = cls.make_domain("Peer", ProfileChoices.IEEE1588_P2P, domain_number=7)
        cls.gm = cls.make_clock(
            cls.core,
            "GM",
            RoleChoices.T_GM,
            status=ClockStatusChoices.ACTIVE,
            primary_reference="prtc-a",
            clock_class=6,
            clock_accuracy=0x21,
            offset_scaled_log_variance=0x4E5D,
            priority1=128,
            priority2=10,
            local_priority=20,
            holdover_spec="1.5 µs for 4 h",
            description="Rooftop antenna",
            comments="Room 1",
            **texts,
        )
        cls.bc = cls.make_clock(cls.core, "BC", RoleChoices.T_BC, performance_class="B")
        cls.pm = cls.make_clock(cls.partial, "PM", RoleChoices.T_GM, primary_reference="gnss")
        cls.pb = cls.make_clock(cls.partial, "PB", RoleChoices.T_BC_P, performance_class="A")
        cls.oc = cls.make_clock(cls.peer, "OC", RoleChoices.ORDINARY, slave_only=True)
        cls.gm1 = cls.make_port(
            cls.gm,
            "eth1",
            master_only=True,
            local_priority=30,
            multicast_address=MulticastAddressChoices.FORWARDABLE,
            delay_asymmetry_ns=-15,
            synce_enabled=True,
            synce_ql_out=QualityLevelChoices.PRTC,
            synce_ql_in_expected=QualityLevelChoices.DNU,
            custom_field_data={"note": "hello"},
        )
        cls.gm2 = cls.make_port(cls.gm, "eth2", master_only=True)
        cls.bc1 = cls.make_port(cls.bc, "eth1")
        cls.bc2 = cls.make_port(cls.bc, "eth2")
        interface = cls.make_interface(cls.pm.device, "eth7")
        cls.address = cls.make_address(interface, "192.0.2.1/24")
        cls.pm7 = cls.make_port(cls.pm, interface, ip_address=cls.address)
        cls.pb1 = cls.make_port(cls.pb, "eth1", log_sync_interval=-7)
        cls.first = cls.make_source(cls.bc1, cls.gm1, link_time_error_ns=10, custom_field_data={"note": "hello"})
        cls.second = cls.make_source(cls.bc2, cls.gm2, rank=2)
        cls.other = cls.make_source(cls.pb1, cls.pm7)
        for row in (cls.core, cls.gm, cls.gm1, cls.first):
            row.tags.add(cls.tag)

    # --- What the answers hold ---

    @staticmethod
    def named(path: str, row: Any, **fields: Any) -> dict[str, Any]:
        """Return the nested form of a row: ID, address and display text with the given further fields."""
        return {"id": row.pk, "url": f"{HOST}/api/{path}/{row.pk}/", "display": str(row), **fields}

    @classmethod
    def nested(cls, row: Any) -> dict[str, Any]:
        """Return the nested form of a row of the plugin or of a device or interface."""
        if isinstance(row, TimingDomain):
            return cls.named("plugins/timing/domains", row, name=row.name, description=row.description)
        if isinstance(row, ClockNode):
            device = cls.named("dcim/devices", row.device, name=row.device.name, description="")
            return cls.named(
                "plugins/timing/clocks",
                row,
                device=device,
                domain=cls.nested(row.domain),
                description=row.description,
            )
        device = cls.named("dcim/devices", row.interface.device, name=row.interface.device.name, description="")
        interface = cls.named(
            "dcim/interfaces",
            row.interface,
            device=device,
            name=row.interface.name,
            description="",
            cable=None,
            _occupied=False,
        )
        return cls.named("plugins/timing/ports", row, clock=cls.nested(row.clock), interface=interface)

    def full(self) -> tuple[Any, dict[str, Any]]:
        """Return the row that has a value in every field, and its fields as the API has to give them."""
        raise NotImplementedError

    def filters(self) -> dict[str, list[Any]]:
        """Return query strings and the rows they have to find."""
        raise NotImplementedError

    def new(self, number: int) -> dict[str, Any]:
        """Return the fields of a new valid row; two numbers give two rows that can exist together."""
        raise NotImplementedError

    # --- Helpers of the tests ---

    @property
    def url(self) -> str:
        """Return the path of the list of the model."""
        return self.list_url(self.model)

    def assert_holds(self, answer: dict[str, Any], values: dict[str, Any]) -> None:
        """Assert that an answer holds the written values: a choice by its value, a related row by its ID."""
        for key, value in values.items():
            found = answer[key]
            if isinstance(found, dict) and key != "custom_fields":
                found = found["value"] if "value" in found else found["id"]
            elif key == "tags":
                found = [{"slug": tag["slug"]} for tag in found]
            self.assertEqual(found, value, key)

    def found(self, query: str) -> list[int]:
        """Return the IDs a filtered list holds."""
        answer = self.ok("get", f"{self.url}?{query}")
        self.assertEqual(answer["count"], len(answer["results"]))
        return [row["id"] for row in answer["results"]]

    def check_list(self) -> None:
        """Assert that the list holds every row of the model once, in the full form, in the model's order."""
        answer = self.ok("get", self.url)
        self.assertEqual(answer["count"], self.model.objects.count())
        rows = list(self.model.objects.all())
        self.assertEqual([row["id"] for row in answer["results"]], [row.pk for row in rows])
        self.assertEqual([row["display"] for row in answer["results"]], [str(row) for row in rows])
        row, _values = self.full()
        self.assertEqual(
            next(found for found in answer["results"] if found["id"] == row.pk), self.ok("get", self.detail_url(row))
        )

    def check_get(self) -> None:
        """Assert that one row has exactly the expected fields with the expected values."""
        row, values = self.full()
        answer = self.ok("get", self.detail_url(row))
        path = f"{self.url.removeprefix('/api')}{row.pk}/"
        expected = {
            "id": row.pk,
            "url": f"{HOST}/api{path}",
            "display_url": f"{HOST}{path}",
            "display": str(row),
            "custom_fields": {"note": "hello"},
            **values,
        }
        self.assertEqual([tag["slug"] for tag in answer.pop("tags")], ["lab"])
        self.assertIsNotNone(answer.pop("created"))
        self.assertIsNotNone(answer.pop("last_updated"))
        self.assertEqual(answer, expected)

    def check_create(self) -> dict[str, Any]:
        """Assert that a row is created with every given value and logged once, and return the answer."""
        data = {**self.new(1), "tags": [{"slug": "lab"}], "custom_fields": {"note": "new"}}
        before = set(self.model.objects.values_list("pk", flat=True))
        answer = self.ok("post", self.url, data, 201)
        self.assert_holds(answer, data)
        after = set(self.model.objects.values_list("pk", flat=True))
        self.assertEqual(after - before, {answer["id"]})
        self.assert_holds(self.ok("get", f"{self.url}{answer['id']}/"), data)
        change = ObjectChange.objects.get(changed_object_type__model=self.model._meta.model_name)
        self.assertEqual((change.action, change.changed_object_id), ("create", answer["id"]))
        return answer

    def check_update(self, row: Any, data: dict[str, Any]) -> None:
        """Assert that a PATCH changes the given fields alone, and logs the state before."""
        before = self.ok("get", self.detail_url(row))
        answer = self.ok("patch", self.detail_url(row), data)
        self.assert_holds(answer, data)
        ignored = {*data, "last_updated", "display"}
        self.assertEqual(
            {key: value for key, value in answer.items() if key not in ignored},
            {key: value for key, value in before.items() if key not in ignored},
        )
        change = ObjectChange.objects.get(changed_object_type__model=self.model._meta.model_name)
        self.assertEqual((change.action, change.changed_object_id), ("update", row.pk))
        for key, value in data.items():
            self.assertEqual(change.postchange_data[key], value)
            self.assertNotEqual(change.prechange_data[key], value)

    def check_delete(self, row: Any) -> None:
        """Assert that one row is deleted, and no other of the model."""
        others = self.model.objects.exclude(pk=row.pk).count()
        self.ok("delete", self.detail_url(row), status=204)
        self.assertFalse(self.model.objects.filter(pk=row.pk).exists())
        self.assertEqual(self.model.objects.count(), others)
        self.ok("get", self.detail_url(row), status=404)

    def check_bulk(self, change: dict[str, Any], wrong: dict[str, Any]) -> None:
        """Assert that two rows are created, changed and deleted together, and that one wrong row stops all."""
        before = self.rows()
        self.ok("post", self.url, [self.new(1), {**self.new(2), **wrong}], 400)
        self.assertEqual(self.rows(), before)
        created = self.ok("post", self.url, [self.new(1), self.new(2)], 201)
        for number, answer in enumerate(created, start=1):
            self.assert_holds(answer, self.new(number))
        ids = [answer["id"] for answer in created]
        for answer in self.ok("patch", self.url, [{"id": pk, **change} for pk in ids]):
            self.assert_holds(answer, change)
        before = self.rows()
        self.ok("patch", self.url, [{"id": ids[0], **self.new(1)}, {"id": ids[1], **wrong}], 400)
        self.assertEqual(self.rows(), before)
        for number, answer in enumerate(
            self.ok("put", self.url, [{"id": pk, **self.new(n)} for n, pk in enumerate(ids, start=1)]), start=1
        ):
            self.assert_holds(answer, self.new(number))
        self.ok("delete", self.url, [{"id": pk} for pk in ids], 204)
        self.assertFalse(self.model.objects.filter(pk__in=ids).exists())

    def check_brief(self) -> None:
        """Assert that the brief form of the list and of a row has the brief fields alone."""
        row, _values = self.full()
        full = self.ok("get", self.detail_url(row))
        expected = {key: full[key] for key in self.brief}
        self.assertEqual(self.ok("get", f"{self.detail_url(row)}?brief=true"), expected)
        results = self.ok("get", f"{self.url}?brief=true")["results"]
        self.assertEqual({frozenset(found) for found in results}, {frozenset(self.brief)})
        self.assertIn(expected, results)

    def check_permissions(self, row: Any, change: dict[str, Any]) -> None:
        """Assert that each request needs the permission of its own kind and is refused with the three others."""
        name = self.model._meta.model_name
        detail = self.detail_url(row)
        related = [
            f"{field.related_model._meta.app_label}.view_{field.related_model._meta.model_name}"
            for field in self.model._meta.fields
            if field.related_model
        ]
        calls: dict[str, list[tuple[str, str, Any, int]]] = {
            "view": [("get", self.url, None, 200), ("get", detail, None, 200)],
            "add": [("post", self.url, self.new(1), 201)],
            "change": [
                ("patch", detail, change, 200),
                ("patch", self.url, [{"id": row.pk, **change}], 200),
            ],
            "delete": [("delete", detail, None, 204)],
        }
        for kind, requests in calls.items():
            user = self.make_user(f"all but {kind}", *related)
            for other in calls:
                if other != kind:
                    self.grant(user, f"netbox_timing.{other}_{name}")
            self.client.force_login(user)
            for method, url, data, _status in requests:
                with self.subTest(without=kind, method=method, url=url):
                    before = self.rows()
                    self.ok(method, url, data, 403)
                    self.assertEqual(self.rows(), before)
        for kind, requests in calls.items():
            user = self.make_user(f"only {kind}", *related, f"netbox_timing.{kind}_{name}")
            self.client.force_login(user)
            for method, url, data, status in requests:
                with self.subTest(only=kind, method=method, url=url):
                    self.ok(method, url, data, status)
        self.client.logout()
        self.assertIn(self.call("get", self.url).status_code, (401, 403))

    def check_filters(self) -> None:
        """Assert which rows each filter finds, and that none of them finds all rows."""
        every = self.model.objects.count()
        for query, rows in self.filters().items():
            with self.subTest(query=query):
                self.assertCountEqual(self.found(query), [row.pk for row in rows])
                self.assertLess(len(rows), every)

    def check_query_count(self) -> None:
        """Assert that the list takes the same number of queries for more rows, also with unnamed devices."""
        counts = []
        for round_ in range(3):
            for query in ("", "?brief=true"):
                with CaptureQueriesContext(connection) as queries:
                    self.ok("get", f"{self.url}{query}")
                counts.append((query, len(queries)))
            for number in (1, 2):
                clock = self.make_clock(
                    self.make_domain(f"More {round_} {number}"), self.make_device(None), RoleChoices.T_BC
                )
                port = self.make_port(clock)
                upper = self.make_port(
                    self.make_clock(clock.domain, self.make_device(None), RoleChoices.T_BC), master_only=True
                )
                self.make_source(port, upper)
        self.assertEqual(counts[2:4], counts[4:6])


class TimingDomainAPITest(ModelAPICase):
    """The REST API of the timing domain."""

    model = TimingDomain
    brief = {"id", "url", "display", "name", "description"}

    def full(self) -> tuple[Any, dict[str, Any]]:
        """Return Core with all its fields."""
        return self.core, {
            "name": "Core",
            "tenant": self.named("tenancy/tenants", self.tenant, name="Operator", slug="operator", description=""),
            "profile": {"value": "g8275-1", "label": "G.8275.1"},
            "domain_number": 24,
            "transport": {"value": "ethernet", "label": "Ethernet"},
            "delay_mechanism": {"value": "e2e", "label": "E2E"},
            "network_limit_ns": 1100,
            "dynamic_allowance_ns": 200,
            "synce_option": {"value": "option-1", "label": "Option 1"},
            "description": "Mobile core",
            "comments": "Two rooms",
            "owner": self.named("users/owners", self.owner, name="Transport team", description=""),
        }

    def new(self, number: int) -> dict[str, Any]:
        """Return the fields of a new domain."""
        return {
            "name": f"New {number}",
            "tenant": self.tenant.pk,
            "profile": "g8275-1",
            "domain_number": 24 + number,
            "transport": "ethernet",
            "delay_mechanism": "e2e",
            "network_limit_ns": 1000,
            "dynamic_allowance_ns": 100,
            "synce_option": "option-2",
            "description": "New domain",
            "comments": "None yet",
            "owner": self.owner.pk,
        }

    def filters(self) -> dict[str, list[Any]]:
        """Return filters for domains, each with the rows it has to find."""
        return {
            "profile=g8275-2": [self.partial],
            "profile=g8275-2&profile=g8275-1": [self.partial, self.core],
            "transport=udp-ipv4": [self.partial],
            "delay_mechanism=p2p": [self.peer],
            "synce_option=option-1": [self.core],
            "domain_number=7": [self.peer],
            f"tenant_id={self.tenant.pk}": [self.core],
            "tenant=operator": [self.core],
            f"owner_id={self.owner.pk}": [self.core],
            "tag=lab": [self.core],
            "q=mobile": [self.core],
            "q=two rooms": [self.core],
            "name=Peer": [self.peer],
        }

    def test_list(self) -> None:
        """The list holds every domain in the full form."""
        self.check_list()

    def test_get(self) -> None:
        """One domain has every field of the model."""
        self.check_get()

    def test_create(self) -> None:
        """A domain is created with a value in every field."""
        self.check_create()

    def test_create_requires_number(self) -> None:
        """A domain without a number is refused, also under a profile that has a default number."""
        for profile in ("g8275-1", "ieee1588-e2e"):
            data = {**self.new(1), "profile": profile, "network_limit_ns": None, "dynamic_allowance_ns": None}
            del data["domain_number"]
            before = self.rows()
            answer = self.ok("post", self.url, data, 400)
            self.assertEqual(answer, {"domain_number": ["This field is required."]})
            answer = self.ok("post", self.url, {**data, "domain_number": None}, 400)
            self.assertEqual(answer, {"domain_number": ["This field may not be null."]})
            self.assertEqual(self.rows(), before)
        self.assertEqual(self.ok("post", self.url, {**data, "domain_number": 0}, 201)["domain_number"], 0)

    def test_update(self) -> None:
        """A PATCH changes the given fields alone; the name stays unique."""
        self.check_update(self.core, {"name": "Centre", "network_limit_ns": 600, "dynamic_allowance_ns": 60})
        before = self.rows()
        answer = self.ok("patch", self.detail_url(self.core), {"name": "Peer"}, 400)
        self.assertEqual(list(answer), ["name"])
        self.assertEqual(self.rows(), before)

    def test_delete(self) -> None:
        """A domain without clocks is deleted."""
        self.check_delete(self.make_domain("Empty"))

    def test_bulk(self) -> None:
        """Domains are created, changed and deleted together."""
        self.check_bulk({"description": "Changed", "synce_option": None}, {"network_limit_ns": 0})

    def test_brief(self) -> None:
        """The brief form names the domain."""
        self.check_brief()

    def test_list_filters(self) -> None:
        """Each filter finds its domains."""
        self.check_filters()

    def test_permissions_required(self) -> None:
        """Each request needs its own permission."""
        self.check_permissions(self.make_domain("Empty"), {"description": "Changed"})

    def test_query_count(self) -> None:
        """More domains take no more queries."""
        self.check_query_count()


class ClockNodeAPITest(ModelAPICase):
    """The REST API of the clock."""

    model = ClockNode
    brief = {"id", "url", "display", "device", "domain", "description"}

    def full(self) -> tuple[Any, dict[str, Any]]:
        """Return GM with all its fields."""
        return self.gm, {
            "device": self.named("dcim/devices", self.gm.device, name="GM", description=""),
            "domain": self.nested(self.core),
            "status": {"value": "active", "label": "Active"},
            "role": {"value": "t-gm", "label": "T-GM"},
            "slave_only": False,
            "primary_reference": {"value": "prtc-a", "label": "PRTC-A"},
            "clock_class": 6,
            "clock_accuracy": 0x21,
            "offset_scaled_log_variance": 0x4E5D,
            "priority1": 128,
            "priority2": 10,
            "local_priority": 20,
            "performance_class": None,
            "holdover_spec": "1.5 µs for 4 h",
            "description": "Rooftop antenna",
            "comments": "Room 1",
            "owner": self.named("users/owners", self.owner, name="Transport team", description=""),
        }

    def new(self, number: int) -> dict[str, Any]:
        """Return the fields of a new clock on a device of its own."""
        device = type(self.gm.device).objects.filter(name=f"New {number}").first() or self.make_device(f"New {number}")
        return {
            "device": device.pk,
            "domain": self.core.pk,
            "status": "planned",
            "role": "t-bc",
            "slave_only": False,
            "primary_reference": "other",
            "clock_class": 248,
            "clock_accuracy": 254,
            "offset_scaled_log_variance": 65535,
            "priority1": 128,
            "priority2": 100,
            "local_priority": 50 + number,
            "performance_class": "C",
            "holdover_spec": "4 h",
            "description": "New clock",
            "comments": "Not built",
            "owner": self.owner.pk,
        }

    def filters(self) -> dict[str, list[Any]]:
        """Return filters for clocks, each with the rows it has to find."""
        return {
            "status=active": [self.gm],
            "role=t-bc&role=t-bc-p": [self.bc, self.pb],
            "slave_only=true": [self.oc],
            "slave_only=false": [self.gm, self.bc, self.pm, self.pb],
            "primary_reference=gnss": [self.pm],
            "performance_class=A": [self.pb],
            f"device_id={self.gm.device_id}": [self.gm],
            "device=PB": [self.pb],
            f"domain_id={self.partial.pk}": [self.pm, self.pb],
            "domain=Partial": [self.pm, self.pb],
            f"owner_id={self.owner.pk}": [self.gm],
            "tag=lab": [self.gm],
            "q=rooftop": [self.gm],
            "q=pb": [self.pb],
        }

    def test_list(self) -> None:
        """The list holds every clock in the full form."""
        self.check_list()

    def test_get(self) -> None:
        """One clock has every field of the model."""
        self.check_get()

    def test_create(self) -> None:
        """A clock is created with a value in every field; without a status it is planned."""
        self.check_create()
        data = {"device": self.make_device("Plain").pk, "domain": self.core.pk, "role": "t-bc"}
        answer = self.ok("post", self.url, data, 201)
        self.assert_holds(answer, {**data, "status": "planned", "slave_only": False, "primary_reference": None})

    def test_update(self) -> None:
        """A PATCH changes the given fields alone; a value the profile does not allow is refused."""
        self.check_update(self.gm, {"priority2": 11, "holdover_spec": "2 h", "comments": "Room 2"})
        before = self.rows()
        answer = self.ok("patch", self.detail_url(self.gm), {"clock_class": 13}, 400)
        self.assertEqual(list(answer), ["clock_class"])
        self.assertEqual(self.rows(), before)

    def test_optional_choices_emptied(self) -> None:
        """An empty text and null both clear an optional choice, on creation and change, and null is stored."""
        choices: dict[Any, dict[str, str]] = {
            self.partial: {"synce_option": "option-1"},
            self.oc: {"primary_reference": "gnss", "performance_class": "A"},
            self.gm1: {
                "multicast_address": "01-80-C2-00-00-0E",
                "synce_ql_out": "eprtc",
                "synce_ql_in_expected": "eprtc",
            },
        }
        for row, fields in choices.items():
            optional = {field.name for field in row._meta.concrete_fields if field.null and field.choices}
            self.assertEqual(set(fields), optional)
            for name, filled in fields.items():
                for empty in ("", None):
                    with self.subTest(name=name, empty=empty):
                        type(row).objects.filter(pk=row.pk).update(**{name: filled})
                        answer = self.ok("patch", self.detail_url(row), {name: empty})
                        self.assertIsNone(answer[name])
                        self.assertIsNone(type(row).objects.values_list(name, flat=True).get(pk=row.pk))
        data = {**self.new(1), "primary_reference": "", "performance_class": ""}
        created = ClockNode.objects.get(pk=self.ok("post", self.url, data, 201)["id"])
        self.assertIsNone(created.primary_reference)
        self.assertIsNone(created.performance_class)
        for name in ("status", "role"):
            answer = self.ok("patch", self.detail_url(self.oc), {name: ""}, 400)
            self.assertEqual(answer, {name: ["This field may not be blank."]})

    def test_delete(self) -> None:
        """A clock that is no upstream is deleted with its ports and sources."""
        self.check_delete(self.bc)
        self.assertEqual(set(TimingPort.objects.all()), {self.gm1, self.gm2, self.pm7, self.pb1})
        self.assertEqual(list(TimingSource.objects.all()), [self.other])

    def test_bulk(self) -> None:
        """Clocks are created, changed and deleted together."""
        self.check_bulk({"description": "Changed", "performance_class": "D"}, {"clock_class": 13})

    def test_brief(self) -> None:
        """The brief form names the clock, its device and its domain."""
        self.check_brief()

    def test_list_filters(self) -> None:
        """Each filter finds its clocks."""
        self.check_filters()

    def test_permissions_required(self) -> None:
        """Each request needs its own permission."""
        self.check_permissions(self.oc, {"description": "Changed"})

    def test_hex_text_refused(self) -> None:
        """Accuracy and variance are numbers; a hexadecimal text is refused on creation and change."""
        for field, text in (("clock_accuracy", "0x21"), ("offset_scaled_log_variance", "0x4E5D")):
            with self.subTest(field=field):
                before = self.rows()
                refusal = {field: ["A valid integer is required."]}
                self.assertEqual(self.ok("patch", self.detail_url(self.gm), {field: text}, 400), refusal)
                self.assertEqual(
                    self.ok("post", self.url, {**self.new_on_existing_device(), field: text}, 400), refusal
                )
                self.assertEqual(self.rows(), before)

    def new_on_existing_device(self) -> dict[str, Any]:
        """Return the fields of a new clock on a device that has none in Core."""
        return {**self.new(1), "device": self.pb.device_id}

    def test_accuracy_and_variance_are_integers(self) -> None:
        """Accuracy and variance are given as numbers, in the list as well."""
        answer = self.ok("patch", self.detail_url(self.gm), {"clock_accuracy": 32, "offset_scaled_log_variance": 20061})
        listed = next(row for row in self.ok("get", self.url)["results"] if row["id"] == self.gm.pk)
        for found in (answer, listed):
            for field, value in (("clock_accuracy", 32), ("offset_scaled_log_variance", 20061)):
                self.assertIs(type(found[field]), int)
                self.assertEqual(found[field], value)

    def test_query_count(self) -> None:
        """More clocks take no more queries, also when their devices have no name."""
        self.check_query_count()


class TimingPortAPITest(ModelAPICase):
    """The REST API of the timing port."""

    model = TimingPort
    brief = {"id", "url", "display", "clock", "interface"}

    def full(self) -> tuple[Any, dict[str, Any]]:
        """Return the first port of GM with all its fields."""
        return self.gm1, {
            "clock": self.nested(self.gm),
            "interface": self.nested(self.gm1)["interface"],
            "master_only": True,
            "local_priority": 30,
            "ip_address": None,
            "multicast_address": {"value": "01-1B-19-00-00-00", "label": "01-1B-19-00-00-00"},
            "log_announce_interval": -3,
            "log_sync_interval": -4,
            "log_min_delay_req_interval": -4,
            "log_min_pdelay_req_interval": None,
            "delay_asymmetry_ns": -15,
            "synce_enabled": True,
            "synce_ql_out": {"value": "prtc", "label": "PRTC"},
            "synce_ql_in_expected": {"value": "dnu", "label": "DNU"},
        }

    def new(self, number: int) -> dict[str, Any]:
        """Return the fields of a new port of BC."""
        return {
            "clock": self.bc.pk,
            "interface": self.make_interface(self.bc.device, f"new{number}").pk,
            "master_only": False,
            "local_priority": 40 + number,
            "ip_address": None,
            "multicast_address": "01-80-C2-00-00-0E",
            "log_announce_interval": -3,
            "log_sync_interval": -4,
            "log_min_delay_req_interval": -4,
            "log_min_pdelay_req_interval": None,
            "delay_asymmetry_ns": 12,
            "synce_enabled": True,
            "synce_ql_out": "prc",
            "synce_ql_in_expected": "ssu-a",
        }

    def filters(self) -> dict[str, list[Any]]:
        """Return filters for ports, each with the rows it has to find."""
        return {
            "master_only=true": [self.gm1, self.gm2, self.pm7],
            "synce_enabled=true": [self.gm1],
            "multicast_address=01-1B-19-00-00-00": [self.gm1],
            "synce_ql_out=prtc": [self.gm1],
            "synce_ql_in_expected=dnu": [self.gm1],
            f"clock_id={self.bc.pk}": [self.bc1, self.bc2],
            f"interface_id={self.bc2.interface_id}": [self.bc2],
            f"ip_address_id={self.address.pk}": [self.pm7],
            f"device_id={self.gm.device_id}": [self.gm1, self.gm2],
            "device=PB": [self.pb1],
            f"domain_id={self.partial.pk}": [self.pm7, self.pb1],
            "domain=Partial": [self.pm7, self.pb1],
            "tag=lab": [self.gm1],
            "q=eth7": [self.pm7],
        }

    def test_list(self) -> None:
        """The list holds every port in the full form."""
        self.check_list()

    def test_get(self) -> None:
        """One port has every field of the model; an address is given in its nested form."""
        self.check_get()
        answer = self.ok("get", self.detail_url(self.pm7))["ip_address"]
        self.assertEqual((answer["id"], answer["address"]), (self.address.pk, "192.0.2.1/24"))

    def test_create(self) -> None:
        """A port is created with a value in every field; a missing master_only is refused."""
        self.check_create()
        data = self.new(2)
        del data["master_only"]
        before = self.rows()
        self.assertEqual(self.ok("post", self.url, data, 400), {"master_only": ["This field is required."]})
        self.assertEqual(self.rows(), before)

    def test_update(self) -> None:
        """A PATCH changes the given fields alone; an interval the profile does not allow is refused."""
        self.check_update(self.gm1, {"local_priority": 31, "delay_asymmetry_ns": 7, "synce_ql_out": "eprtc"})
        before = self.rows()
        answer = self.ok("patch", self.detail_url(self.gm1), {"log_sync_interval": 0}, 400)
        self.assertEqual(list(answer), ["log_sync_interval"])
        self.assertEqual(self.rows(), before)

    def test_update_to_null_master_only_refused(self) -> None:
        """The value of master_only cannot be taken away, by PATCH or by PUT."""
        before = self.rows()
        refusal = {"master_only": ["This field may not be null."]}
        self.assertEqual(self.ok("patch", self.detail_url(self.bc1), {"master_only": None}, 400), refusal)
        data = {"clock": self.bc.pk, "interface": self.bc1.interface_id, "master_only": None}
        self.assertEqual(self.ok("put", self.detail_url(self.bc1), data, 400), refusal)
        self.assertEqual(self.rows(), before)
        self.ok("put", self.detail_url(self.bc1), {**data, "master_only": False})

    def test_delete(self) -> None:
        """A port is deleted with the sources it receives."""
        self.check_delete(self.bc2)
        self.assertEqual(set(TimingSource.objects.all()), {self.first, self.other})

    def test_bulk(self) -> None:
        """Ports are created, changed and deleted together."""
        self.check_bulk({"delay_asymmetry_ns": 3, "local_priority": 9}, {"log_sync_interval": 0})

    def test_brief(self) -> None:
        """The brief form names the port, its clock and its interface."""
        self.check_brief()

    def test_list_filters(self) -> None:
        """Each filter finds its ports."""
        self.check_filters()

    def test_permissions_required(self) -> None:
        """Each request needs its own permission."""
        self.check_permissions(self.bc2, {"delay_asymmetry_ns": 3})

    def test_query_count(self) -> None:
        """More ports take no more queries, also when their devices have no name."""
        self.check_query_count()


class TimingSourceAPITest(ModelAPICase):
    """The REST API of the timing source."""

    model = TimingSource
    brief = {"id", "url", "display", "clock", "rank"}

    def full(self) -> tuple[Any, dict[str, Any]]:
        """Return the first source of BC with all its fields."""
        return self.first, {
            "clock": self.nested(self.bc),
            "rank": 1,
            "port": self.nested(self.bc1),
            "upstream": self.nested(self.gm1),
            "link_time_error_ns": 10,
        }

    def new(self, number: int) -> dict[str, Any]:
        """Return the fields of a new source of BC."""
        return {
            "clock": self.bc.pk,
            "rank": 10 + number,
            "port": self.bc1.pk,
            "upstream": self.gm2.pk,
            "link_time_error_ns": 4,
        }

    def filters(self) -> dict[str, list[Any]]:
        """Return filters for sources, each with the rows it has to find."""
        return {
            f"clock_id={self.bc.pk}": [self.first, self.second],
            "rank=2": [self.second],
            f"port_id={self.bc2.pk}": [self.second],
            f"upstream_id={self.pm7.pk}": [self.other],
            f"device_id={self.pb.device_id}": [self.other],
            "device=BC": [self.first, self.second],
            f"domain_id={self.partial.pk}": [self.other],
            "domain=Core": [self.first, self.second],
            "tag=lab": [self.first],
            "q=pb": [self.other],
        }

    def test_list(self) -> None:
        """The list holds every source in the full form."""
        self.check_list()

    def test_get(self) -> None:
        """One source has every field of the model."""
        self.check_get()

    def test_create(self) -> None:
        """A source is created with a value in every field; a rank in use is refused."""
        self.check_create()
        before = self.rows()
        answer = self.ok("post", self.url, {**self.new(2), "rank": 1}, 400)
        self.assertEqual(answer, {"rank": ["Another source of the clock already has rank 1."]})
        self.assertEqual(self.rows(), before)

    def test_update(self) -> None:
        """A PATCH changes the given fields alone; a rank in use is refused."""
        self.check_update(self.second, {"rank": 5, "link_time_error_ns": 0})
        before = self.rows()
        self.ok("patch", self.detail_url(self.second), {"rank": 1}, 400)
        self.assertEqual(self.rows(), before)

    def test_delete(self) -> None:
        """A source is deleted, and its ports stay."""
        self.check_delete(self.second)
        self.assertEqual(TimingPort.objects.count(), 6)

    def test_bulk(self) -> None:
        """Sources are created, changed and deleted together."""
        self.check_bulk({"link_time_error_ns": 8}, {"port": self.gm1.pk})

    def test_brief(self) -> None:
        """The brief form names the source, its clock and its rank."""
        self.check_brief()

    def test_list_filters(self) -> None:
        """Each filter finds its sources."""
        self.check_filters()

    def test_permissions_required(self) -> None:
        """Each request needs its own permission."""
        self.check_permissions(self.second, {"link_time_error_ns": 3})

    def test_query_count(self) -> None:
        """More sources take no more queries, also when their devices have no name."""
        self.check_query_count()


class ActionAnswerTest(ActionCase):
    """How an action answers when it succeeds, when it is refused and when a permission is missing."""

    def test_success_shape(self) -> None:
        """Every action answers with JSON and status 200 and names rows by ID and display text."""
        self.make_source(self.make_port(self.free, "up"), self.make_port(self.gm, "free"))
        answers: dict[str, tuple[Any, Model, str, Any]] = {
            "activate": (None, self.domain, "activated", self.free),
            "failure": ({"clock": self.gm.pk}, self.domain, "clock", self.gm),
            "drift": ([], self.domain, "no_entries", self.one),
            "make-primary": (None, self.fallback, "changed", None),
        }
        for action, (data, start, key, row) in answers.items():
            with self.subTest(action=action):
                response = self.start(action, data, start)
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(response["Content-Type"], "application/json")
                found = response.json()[key]
                found = found[0] if isinstance(found, list) else found
                if row is None:
                    row = TimingSource.objects.get(pk=self.fallback.pk)
                self.assertEqual({name: found[name] for name in ("id", "display")}, self.row(row))

    def test_refusal_shape(self) -> None:
        """Every action that is refused answers with status 400, a sentence and the list of failures."""
        self.fallback.delete()
        loop = self.make_source(self.make_port(self.one, "alt"), self.make_port(self.two, "back"), rank=2)
        refused: dict[str, tuple[Any, Model, list[Model]]] = {
            "activate": (None, self.domain, [self.free]),
            "failure": ({"clock": self.free.pk}, self.domain, []),
            "drift": ({"device": "GM"}, self.domain, []),
            "make-primary": (None, loop, [loop]),
        }
        for action, (data, start, rows) in refused.items():
            with self.subTest(action=action):
                before = self.rows()
                response = self.start(action, data, start)
                self.assertEqual(response.status_code, 400, response.content)
                answer = response.json()
                self.assertEqual(set(answer), {"detail", "failures"})
                self.assertGreater(len(answer["detail"]), 10)
                self.assertEqual(
                    [(row["id"], row["display"]) for row in answer["failures"]], [(row.pk, str(row)) for row in rows]
                )
                for failure in answer["failures"]:
                    self.assertGreater(len(failure["reason"]), 10)
                self.assertEqual(self.rows(), before)

    def test_unreadable_body_refused(self) -> None:
        """A body that is not JSON is refused in the same form."""
        for action in ("activate", "failure", "drift"):
            with self.subTest(action=action):
                response = self.start(action, "{")
                self.assertEqual(response.status_code, 400, response.content)
                self.assertEqual(response.json()["failures"], [])
                self.assertIn("JSON parse error", response.json()["detail"])

    def test_permission_refusal_status(self) -> None:
        """A missing permission gives 403, and a row that cannot be viewed 404; neither is a 400."""
        starts = {"activate": self.domain, "failure": self.domain, "drift": self.domain, "make-primary": self.fallback}
        before = self.rows()
        self.client.force_login(self.limited)
        for action, row in starts.items():
            response = self.start(action, None, row)
            self.assertEqual((action, response.status_code), (action, 403), response.content)
        self.ok("get", self.detail_url(self.domain, "tree"), status=403)
        for model in ("timingdomain", "timingsource"):
            self.grant(self.limited, f"netbox_timing.view_{model}", {"pk": 0})
        for model in ("clocknode", "timingsource"):
            self.grant(self.limited, f"netbox_timing.change_{model}")
        self.client.force_login(self.limited)
        for action, row in starts.items():
            response = self.start(action, None, row)
            self.assertEqual((action, response.status_code), (action, 404), response.content)
        self.ok("get", self.detail_url(self.domain, "tree"), status=404)
        self.client.force_login(self.admin)
        for action, row in starts.items():
            missing = self.detail_url(row, action).replace(f"/{row.pk}/", "/987654321/")
            self.assertEqual(self.call("post", missing).status_code, 404)
        self.assertEqual(self.rows(), before)

    def test_actions_are_post_only(self) -> None:
        """The four actions answer to POST alone, and the tree to GET alone; their paths are fixed."""
        paths = {
            f"/api/plugins/timing/domains/{self.domain.pk}/activate/": "post",
            f"/api/plugins/timing/domains/{self.domain.pk}/failure/": "post",
            f"/api/plugins/timing/domains/{self.domain.pk}/drift/": "post",
            f"/api/plugins/timing/sources/{self.fallback.pk}/make-primary/": "post",
            f"/api/plugins/timing/domains/{self.domain.pk}/tree/": "get",
        }
        before = self.rows()
        for path, allowed in paths.items():
            for method in {"get", "post", "put", "patch", "delete"} - {allowed}:
                with self.subTest(path=path, method=method):
                    self.ok(method, path, status=405)
        self.assertEqual(self.rows(), before)
        for path, allowed in paths.items():
            self.assertNotIn(self.call(allowed, path).status_code, (404, 405), path)


class ActionShapeTest(ActionCase):
    """The answers have exactly these keys, because programs read them by name."""

    def test_refusal_keys(self) -> None:
        """A refusal has a sentence and its failures; without a row at fault the list is empty."""
        self.assertEqual(
            self.start("activate").json(),
            {
                "detail": "No clock has been activated, because one of the chosen clocks cannot be activated.",
                "failures": [
                    self.row(self.free, reason="An active clock needs a primary reference or a rank 1 source.")
                ],
            },
        )
        answer = self.start("activate", {"clocks": []}).json()
        self.assertEqual(answer, {"detail": "No clock has been chosen.", "failures": []})

    def test_activate_keys(self) -> None:
        """Activate lists the activated clocks."""
        self.make_source(self.make_port(self.free, "up"), self.make_port(self.gm, "free"))
        self.assertEqual(self.start("activate").json(), {"activated": [self.row(self.free)]})

    def test_make_primary_keys(self) -> None:
        """Make primary lists the changed sources with their new rank."""
        answer = self.start("make-primary", row=self.fallback).json()
        rows = TimingSource.objects.filter(clock=self.two).order_by("rank")
        self.assertEqual([row.pk for row in rows], [self.fallback.pk, self.plan.sources[3, 1].pk])
        self.assertEqual(answer, {"changed": [self.row(row, rank=row.rank) for row in rows]})

    def test_tree_keys(self) -> None:
        """The tree nests the clocks with status and budget, and lists the warnings with the rows they name."""
        answer = self.ok("get", self.detail_url(self.domain, "tree"))
        self.assertEqual(set(answer), {"domain", "tree", "warnings", "hidden_rows"})
        self.assertEqual(answer["domain"], self.row(self.domain))
        self.assertIs(answer["hidden_rows"], False)

        def budget(sum_ns: int) -> dict[str, Any]:
            """Return the budget of a judged clock for an allowed sum of 160 ns."""
            left = 160 - sum_ns
            return {
                "state": "within" if left >= 0 else "over",
                "sum_ns": sum_ns,
                "remaining_ns": left,
                "over_by_ns": None if left >= 0 else -left,
                "missing_links": 0,
                "reasons": [],
            }

        def node(clock: ClockNode, budget: dict[str, Any], *children: Any) -> dict[str, Any]:
            """Return the node of a clock."""
            return self.row(clock, status=clock.status, budget=budget, upstream_hidden=False, children=list(children))

        chain = node(
            self.gm, budget(100), node(self.one, budget(130), node(self.two, budget(160), node(self.last, budget(190))))
        )
        self.assertCountEqual([row["display"] for row in answer["tree"]], [str(self.gm), str(self.free)])
        for found in answer["tree"]:
            if found["id"] == self.gm.pk:
                self.assertEqual(found, chain)
            else:
                self.assertEqual(found["status"], "planned")
                self.assertEqual(found["children"], [])
                self.assertEqual(found["budget"]["state"], "not_judged")
                self.assertIsNone(found["budget"]["sum_ns"])
                self.assertIsNone(found["budget"]["remaining_ns"])
                self.assertIsNone(found["budget"]["over_by_ns"])
                self.assertGreater(len(found["budget"]["reasons"]), 0)
        for warning in answer["warnings"]:
            self.assertEqual(set(warning), {"code", "message", "objects"})
            for row in warning["objects"]:
                self.assertEqual(set(row), {"id", "display"})
        (over,) = (warning for warning in answer["warnings"] if warning["code"] == "budget-exceeded")
        self.assertEqual(over["objects"], [self.row(self.last)])
        self.domain.network_limit_ns = self.domain.dynamic_allowance_ns = None
        self.store(self.domain)
        self.assertEqual(
            {row["budget"] for row in self.ok("get", self.detail_url(self.domain, "tree"))["tree"]}, {None}
        )

    def test_failure_keys(self) -> None:
        """The failure question names the failed clock and lists the others in three groups."""
        response = self.start("failure", {"clock": self.one.pk})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            response.json(),
            {
                "clock": self.row(self.one),
                "primary": [self.row(self.gm, free_running=False), self.row(self.last, free_running=False)],
                "fallback": [self.row(self.two, free_running=False, rank=2)],
                "holdover": [],
                "hidden_rows": False,
            },
        )
        holdover = self.start("failure", {"clock": self.two.pk}).json()["holdover"]
        self.assertEqual(holdover, [self.row(self.last, free_running=False)])

    def test_drift_keys(self) -> None:
        """The drift check lists clocks and entries in its groups and counts the ignored entries."""
        self.make_port(self.free, "up")
        unknown = {"device": "Nobody", "interface": "eth1", "domain_number": 24, "state": "master"}
        planned = {"device": "Free", "interface": "up", "domain_number": 24, "state": "passive"}
        data = [
            self.entry(self.one, self.plan.sources[2, 1].upstream),
            self.entry(self.two, self.fallback.upstream, "alt"),
            self.entry(self.last, self.fallback.upstream),
            unknown,
            planned,
            {**unknown, "domain_number": 25},
        ]
        response = self.start("drift", data)
        self.assertEqual(response.status_code, 200, response.content)
        answer = response.json()
        (not_judged,) = answer.pop("not_judged")
        self.assertGreater(len(not_judged.pop("reason")), 5)
        self.assertEqual(not_judged, {"entry": planned, "clock": self.row(self.free)})
        self.assertEqual(
            answer,
            {
                "primary": [self.row(self.one)],
                "fallback": [self.row(self.two, rank=2)],
                "not_in_plan": [self.row(self.last)],
                "no_slave_port": [],
                "no_entries": [],
                "unknown_entries": [unknown],
                "ignored": 1,
                "hidden_rows": False,
            },
        )
        answer = self.start("drift", [{**data[0], "device": "BC1", "interface": "down", "state": "master"}])
        self.assertEqual(answer.status_code, 400, answer.content)

    def test_rest_takes_stored_values(self) -> None:
        """A choice is written with its stored value; the name that is shown is refused."""
        domain = {"name": "New", "domain_number": 24}
        stored = {"profile": "g8275-1", "transport": "ethernet", "delay_mechanism": "e2e", "synce_option": "option-1"}
        shown = {"profile": "G.8275.1", "transport": "Ethernet", "delay_mechanism": "E2E", "synce_option": "Option 1"}
        clock = {"device": self.make_device("New").pk, "domain": self.domain.pk}
        clock_stored = {"role": "t-bc", "status": "planned", "primary_reference": "prtc-b", "performance_class": "B"}
        clock_shown = {"role": "T-BC", "status": "Planned", "primary_reference": "PRTC-B"}
        for model, fixed, values, names in (
            (TimingDomain, domain, stored, shown),
            (ClockNode, clock, clock_stored, clock_shown),
        ):
            url = self.list_url(model)
            before = self.rows()
            for field, name in names.items():
                with self.subTest(field=field):
                    answer = self.ok("post", url, {**fixed, **values, field: name}, 400)
                    self.assertEqual(list(answer), [field])
            self.assertEqual(self.rows(), before)
            answer = self.ok("post", url, {**fixed, **values}, 201)
            self.assertEqual({field: answer[field]["value"] for field in values}, values)
            for field, name in names.items():
                self.assertEqual(answer[field]["label"], name)


class PluginSchema(SchemaGenerator):
    """The OpenAPI schema of the plugin's endpoints alone."""

    def _get_paths_and_endpoints(self) -> list[Any]:
        """Leave out what does not belong to the plugin."""
        return [found for found in super()._get_paths_and_endpoints() if found[0].startswith("/api/plugins/timing/")]


class SchemaTest(RestCase):
    """The OpenAPI schema describes the endpoints of the plugin."""

    def test_built_without_a_warning(self) -> None:
        """No endpoint causes a warning or an error, and every action has its request and its answers."""
        GENERATOR_STATS.reset()
        with GENERATOR_STATS.silence():
            schema = PluginSchema().get_schema(request=None, public=True)
        self.assertEqual(dict(GENERATOR_STATS._warn_cache), {})
        self.assertEqual(dict(GENERATOR_STATS._error_cache), {})
        GENERATOR_STATS.reset()

        def used(content: dict[str, Any]) -> str:
            """Return the name of the component that a request or an answer consists of."""
            found = content["content"]["application/json"]["schema"]
            return str(found.get("items", found)["$ref"]).rsplit("/", 1)[-1]

        expected = {
            "domains/{id}/activate/": ("TimingActivationRequest", "TimingActivated"),
            "domains/{id}/failure/": ("TimingFailureQuestionRequest", "TimingFailure"),
            "domains/{id}/drift/": ("TimingPortStateRequest", "TimingDrift"),
            "sources/{id}/make-primary/": (None, "TimingChangedRanks"),
        }
        for path, (body, answer) in expected.items():
            with self.subTest(path=path):
                operation = schema["paths"][f"/api/plugins/timing/{path}"]["post"]
                self.assertEqual(used(operation["requestBody"]) if "requestBody" in operation else None, body)
                self.assertEqual(used(operation["responses"]["200"]), answer)
                self.assertEqual(used(operation["responses"]["400"]), "TimingRefusal")
        tree = schema["paths"]["/api/plugins/timing/domains/{id}/tree/"]["get"]
        self.assertEqual(used(tree["responses"]["200"]), "TimingTree")
        children = schema["components"]["schemas"]["TimingTreeNode"]["properties"]["children"]
        self.assertEqual(children["items"], {"$ref": "#/components/schemas/TimingTreeNode"})


class TreeActionTest(ActionCase):
    """The tree action gives what the page shows."""

    def test_same_as_page(self) -> None:
        """Every clock, budget figure and warning of the action stands on the page, in the same order."""
        answer = self.ok("get", self.detail_url(self.domain, "tree"))
        url = reverse("plugins:netbox_timing:timingdomain_tree", args=[self.domain.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        page = response.content.decode()

        def flat(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
            """Return the nodes from top to bottom."""
            return [found for node in nodes for found in (node, *flat(node["children"]))]

        nodes = flat(answer["tree"])
        self.assertCountEqual([node["id"] for node in nodes], ClockNode.objects.values_list("pk", flat=True))
        at = -1
        for node in nodes:
            link = page.find(f'href="/plugins/timing/clocks/{node["id"]}/"', at + 1)
            self.assertGreater(link, at, node["display"])
            at = link
            if node["budget"]["sum_ns"] is not None:
                self.assertIn(str(node["budget"]["sum_ns"]), page[link:])
        self.assertGreater(len(answer["warnings"]), 0)
        for warning in answer["warnings"]:
            self.assertIn(f"({self.domain})", warning["message"])
            # The page is about one domain and does not repeat it at every clock.
            self.assertContains(response, warning["message"].replace(f" ({self.domain})", ""))

    def test_permission(self) -> None:
        """The tree needs the view permission for the domain, and then lists the clocks the user may view."""
        url = self.detail_url(self.domain, "tree")
        for permission in ("add", "change", "delete"):
            self.grant(self.limited, f"netbox_timing.{permission}_timingdomain")
        self.client.force_login(self.limited)
        self.ok("get", url, status=403)
        self.grant(self.limited, "netbox_timing.view_timingdomain")
        self.client.force_login(self.limited)
        answer = self.ok("get", url)
        self.assertEqual((answer["tree"], answer["warnings"], answer["hidden_rows"]), ([], [], True))


class UnknownIdTest(RestCase):
    """A path with an ID that no row has, or with a text that is no ID."""

    ACTIONS = (
        ("get", "domains", "tree/"),
        ("post", "domains", "activate/"),
        ("post", "domains", "failure/"),
        ("post", "domains", "drift/"),
        ("post", "sources", "make-primary/"),
    )

    def test_not_found(self) -> None:
        """Every action and every way to one row answers with 404 and changes nothing."""
        self.make_chain(self.make_domain())
        before = self.rows()
        ways = [
            (method, model, "")
            for model in ("domains", "clocks", "ports", "sources")
            for method in ("get", "patch", "put", "delete")
        ]
        for method, model, action in (*self.ACTIONS, *ways):
            for text in ("abc", "1.5", "-1", "0", "9" * 30, "%00", "%C2%B2"):
                with self.subTest(method=method, model=model, action=action, text=text):
                    url = f"/api/plugins/timing/{model}/{text}/{action}"
                    response = self.call(method, url, None if method == "get" else {})
                    self.assertEqual(response.status_code, 404)
        self.assertEqual(self.rows(), before)

    def test_pages(self) -> None:
        """A page opened with a text in place of an ID in its address shows the form or list all the same."""
        domain = self.make_domain()
        clock = self.make_clock(domain, "BC", "t-bc")
        port = self.make_port(clock)
        rows = {"timingdomain": domain, "clocknode": clock, "timingport": port, "timingsource": None}
        names = ("domain", "clock", "device", "interface", "ip_address", "port", "upstream", "tenant", "owner")
        for text in ("abc", "9" * 30, "-1", "²"):
            for model, row in rows.items():
                urls = [reverse(f"plugins:netbox_timing:{model}_add")]
                urls += [self.page_url(row, "edit")] if row else []
                query = dict.fromkeys(names, text)
                for url in urls:
                    with self.subTest(url=url, text=text):
                        self.assertEqual(self.client.get(url, query).status_code, 200)
                with self.subTest(list=model, text=text):
                    url = reverse(f"plugins:netbox_timing:{model}_list")
                    query = {f"{name}_id": text for name in names} | {"id": text}
                    self.assertEqual(self.client.get(url, query).status_code, 200)
            for page in ("failure", "activate"):
                with self.subTest(page=page, text=text):
                    response = self.client.post(self.page_url(domain, page), {"clock": text, "clocks": [text]})
                    self.assertEqual(response.status_code, 200)
