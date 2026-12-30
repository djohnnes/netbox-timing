"""The GraphQL API answers with every field, follows relations and never shows a hidden row."""

import json
from typing import Any, ClassVar
from uuid import uuid4

from core.choices import ObjectChangeActionChoices
from core.models import ObjectChange, ObjectType
from django.db import connection
from django.db.models import Model
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from extras.choices import CustomFieldTypeChoices
from extras.models import CustomField, JournalEntry, Tag
from tenancy.models import Tenant
from users.models import Owner, User

from netbox_timing.choices import (
    ClockStatusChoices,
    MulticastAddressChoices,
    PrimaryReferenceChoices,
    ProfileChoices,
    QualityLevelChoices,
    RoleChoices,
    SynceOptionChoices,
)
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.tests.base import TimingObjectsMixin

VIEW_ALL = (
    "netbox_timing.view_timingdomain",
    "netbox_timing.view_clocknode",
    "netbox_timing.view_timingport",
    "netbox_timing.view_timingsource",
    "dcim.view_device",
    "dcim.view_interface",
)


class GraphQLTestBase(TimingObjectsMixin, TestCase):
    """A plan of three domains with a value in every field, and helpers to query it.

    ``Core`` works with G.8275.1: the boundary clock ``BC`` follows ``GM`` on two links. ``Partial``
    works with G.8275.2 and has a port with an address, ``Peer`` with the peer-to-peer profile and has
    a slave-only clock.
    """

    model: ClassVar[type[Model]]
    query_name: ClassVar[str]
    # Fields of the model whose GraphQL name differs from the name of the model field.
    renamed: ClassVar[dict[str, str]] = {"custom_field_data": "custom_fields"}

    @classmethod
    def setUpTestData(cls) -> None:
        """Create the plan and a user who may do everything."""
        cls.admin = User.objects.create_superuser(username="admin")
        cls.tenant = Tenant.objects.create(name="Operator", slug="operator")
        cls.owner = Owner.objects.create(name="Transport team")
        cls.tag = Tag.objects.create(name="Lab", slug="lab")
        note = CustomField.objects.create(name="note", type=CustomFieldTypeChoices.TYPE_TEXT)
        note.object_types.set([cls.object_type(m) for m in (TimingDomain, ClockNode, TimingPort, TimingSource)])

        cls.core = cls.make_domain(
            "Core",
            tenant=cls.tenant,
            network_limit_ns=1100,
            dynamic_allowance_ns=200,
            synce_option=SynceOptionChoices.OPTION_1,
            description="Mobile core",
            comments="Two rooms",
            owner=cls.owner,
            custom_field_data={"note": "core note"},
        )
        cls.partial = cls.make_domain("Partial", ProfileChoices.G8275_2)
        cls.peer = cls.make_domain("Peer", ProfileChoices.IEEE1588_P2P, domain_number=7)

        cls.gm = cls.make_clock(
            cls.core,
            "GM",
            RoleChoices.T_GM,
            status=ClockStatusChoices.ACTIVE,
            primary_reference=PrimaryReferenceChoices.PRTC_A,
            clock_class=6,
            clock_accuracy=0x21,
            offset_scaled_log_variance=0x4E5D,
            priority1=128,
            priority2=10,
            local_priority=20,
            holdover_spec="1.5 µs for 4 h",
            description="Rooftop antenna",
            comments="Room 1",
            owner=cls.owner,
            custom_field_data={"note": "clock note"},
        )
        cls.bc = cls.make_clock(
            cls.core,
            "BC",
            RoleChoices.T_BC,
            clock_class=248,
            clock_accuracy=0xFE,
            offset_scaled_log_variance=0xFFFF,
            priority1=128,
            priority2=128,
            local_priority=128,
            performance_class="B",
        )
        cls.oc = cls.make_clock(cls.peer, "OC", RoleChoices.ORDINARY, slave_only=True, priority1=200)
        cls.gm2 = cls.make_clock(
            cls.partial,
            "GM2",
            RoleChoices.T_GM,
            primary_reference=PrimaryReferenceChoices.GNSS,
            clock_class=7,
            priority1=128,
            priority2=128,
            local_priority=128,
        )

        full = {"log_announce_interval": -3, "log_sync_interval": -4, "log_min_delay_req_interval": -4}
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
            custom_field_data={"note": "port note"},
            **full,
        )
        cls.gm2nd = cls.make_port(cls.gm, "eth2", master_only=True, local_priority=128, **full)
        cls.bc1 = cls.make_port(cls.bc, "eth1", master_only=False, local_priority=128, **full)
        cls.bc2 = cls.make_port(cls.bc, "eth2", master_only=False, local_priority=128, **full)
        interface = cls.make_interface(cls.gm2.device, "eth1")
        cls.address = cls.make_address(interface, "192.0.2.1/24")
        cls.udp = cls.make_port(
            cls.gm2,
            interface,
            local_priority=128,
            ip_address=cls.address,
            log_announce_interval=-1,
            log_sync_interval=-5,
            log_min_delay_req_interval=-6,
        )
        cls.p2p = cls.make_port(
            cls.oc,
            "eth1",
            master_only=False,
            log_announce_interval=1,
            log_sync_interval=0,
            log_min_pdelay_req_interval=-2,
            delay_asymmetry_ns=40,
        )

        cls.first = cls.make_source(
            cls.bc1, cls.gm1, rank=1, link_time_error_ns=10, custom_field_data={"note": "source note"}
        )
        cls.second = cls.make_source(cls.bc2, cls.gm2nd, rank=2)

        for row in (cls.core, cls.gm, cls.gm1, cls.first):
            row.tags.add(cls.tag)
            JournalEntry.objects.create(assigned_object=row, comments=f"Checked {row._meta.model_name}")
            ObjectChange.objects.create(
                changed_object=row,
                action=ObjectChangeActionChoices.ACTION_UPDATE,
                object_repr=str(row),
                user=cls.admin,
                request_id=uuid4(),
            )
        cls.labels = {
            **{(TimingDomain, row.pk): row.name for row in (cls.core, cls.partial, cls.peer)},
            **{(ClockNode, row.pk): row.device.name for row in (cls.gm, cls.bc, cls.oc, cls.gm2)},
            **{
                (TimingPort, row.pk): f"{row.clock.device.name} {row.interface.name}"
                for row in (cls.gm1, cls.gm2nd, cls.bc1, cls.bc2, cls.udp, cls.p2p)
            },
            **{(TimingSource, row.pk): f"rank {row.rank}" for row in (cls.first, cls.second)},
        }

    @staticmethod
    def object_type(model: type[Model]) -> Any:
        """Return NetBox's object type of a model."""
        return ObjectType.objects.get_for_model(model)

    # --- Queries ---

    def ask(self, query: str, user: User | None = None) -> dict[str, Any]:
        """Send a query over HTTP as a user, or as the administrator, and return the whole answer."""
        self.client.force_login(user or self.admin)
        response = self.client.post(reverse("graphql"), json.dumps({"query": query}), content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def data(self, query: str, user: User | None = None) -> Any:
        """Return the answer to a query with one root field; the answer has no errors."""
        answer = self.ask(query, user)
        self.assertNotIn("errors", answer)
        (result,) = answer["data"].values()
        return result

    def single(self, row: Model, fields: str, user: User | None = None) -> Any:
        """Return the given fields of one row of the tested model."""
        return self.data(f"{{ {self.query_name}(id: {row.pk}) {{ {fields} }} }}", user)

    def found(self, filters: str, user: User | None = None) -> list[str]:
        """Return the labels of the rows a filter finds; a row that is found twice is listed twice."""
        rows = self.data(f"{{ {self.query_name}_list(filters: {{{filters}}}) {{ id }} }}", user)
        return sorted(self.labels[self.model, int(row["id"])] for row in rows)

    def assert_finds(self, cases: dict[str, list[str]]) -> None:
        """Assert that each filter finds exactly the rows with the given labels."""
        for filters, expected in cases.items():
            with self.subTest(filters=filters):
                self.assertEqual(self.found(filters), sorted(expected))

    # --- What holds for every model ---

    def names_of(self, type_name: str, kind: str) -> set[str]:
        """Return the names of the fields of a GraphQL type, ``kind`` being fields or inputFields."""
        return {
            field["name"] for field in self.data(f'{{ __type(name: "{type_name}") {{ {kind} {{ name }} }} }}')[kind]
        }

    def assert_all_fields_exist(self) -> None:
        """Assert that the type and the filter have every field of the model and every relation to it."""
        fields = {f.name for f in (*self.model._meta.concrete_fields, *self.model._meta.many_to_many)}
        own_relations = {
            relation.get_accessor_name()
            for relation in self.model._meta.related_objects
            if relation.related_model._meta.app_label == "netbox_timing"
        }
        expected = fields | own_relations
        name = self.model.__name__
        self.assertLessEqual({self.renamed.get(f, f) for f in expected}, self.names_of(f"{name}Type", "fields"))
        self.assertLessEqual(expected | {"journal_entries"}, self.names_of(f"{name}Filter", "inputFields"))

    def common_fields(self, row: Any, note: str, owner: bool = False) -> tuple[str, dict[str, Any]]:
        """Return the fields every model inherits from NetBox, and their expected values for a row."""
        query = (
            "id created last_updated custom_fields display class_type tags { name } journal_entries { comments } "
            "changelog { object_repr }"
        )
        expected = {
            "id": str(row.pk),
            "created": row.created.isoformat(),
            "last_updated": row.last_updated.isoformat(),
            "custom_fields": {"note": note},
            "display": str(row),
            "class_type": self.model.__name__,
            "tags": [{"name": "Lab"}],
            "journal_entries": [{"comments": f"Checked {row._meta.model_name}"}],
            "changelog": [{"object_repr": str(row)}],
        }
        if owner:
            query += " description comments owner { name }"
            expected |= {
                "description": row.description,
                "comments": row.comments,
                "owner": {"name": "Transport team"},
            }
        return query, expected

    def assert_common_filters(self, label: str, others: list[str]) -> None:
        """Assert that the filters every model inherits find the row with this label only."""
        row_id = next(pk for (model, pk), text in self.labels.items() if model is self.model and text == label)
        self.assert_finds(
            {
                f"id: {{exact: {row_id}}}": [label],
                'tags: {slug: {exact: "lab"}}': [label],
                'NOT: {tags: {slug: {exact: "lab"}}}': others,
                'journal_entries: {comments: {starts_with: "Checked"}}': [label],
                'custom_field_data: {path: "note", lookup: {string_lookup: {i_contains: "NOTE"}}}': [label],
                'created: {gt: "2000-01-01T00:00:00+00:00"}': [label, *others],
                'last_updated: {lt: "2000-01-01T00:00:00+00:00"}': [],
            }
        )

    def assert_permissions(self, row: Model, other: Model) -> None:
        """Assert that a row is shown only to a user with the view permission for it."""
        model_name = self.model._meta.model_name
        single = f"{{ {self.query_name}(id: {row.pk}) {{ id }} }}"
        listed = f"{{ {self.query_name}_list {{ id }} }}"

        self.client.logout()
        with self.settings(LOGIN_REQUIRED=True):
            response = self.client.post(
                reverse("graphql"),
                json.dumps({"query": listed}),
                content_type="application/json",
                headers={"accept": "application/json"},
            )
        self.assertEqual(response.status_code, 403)

        # The permissions to add, change and delete do not stand in for the one to view.
        user = self.make_user("none", *(f"netbox_timing.{a}_{model_name}" for a in ("add", "change", "delete")))
        self.assertEqual(self.data(listed, user), [])
        answer = self.ask(single, user)
        self.assertIsNone(answer["data"])
        self.assertIn("does not exist", answer["errors"][0]["message"])

        some = self.make_user("some")
        self.grant(some, f"netbox_timing.view_{model_name}", {"pk": row.pk})
        self.assertEqual(self.data(listed, some), [{"id": str(row.pk)}])
        self.assertEqual(self.data(single, some), {"id": str(row.pk)})
        self.assertIsNone(self.ask(f"{{ {self.query_name}(id: {other.pk}) {{ id }} }}", some)["data"])
        # Neither a filter nor a page of the list leads to the hidden row.
        self.assertEqual(self.found(f"id: {{exact: {other.pk}}}", some), [])
        beyond = f"{{ {self.query_name}_list(pagination: {{offset: 1, limit: 10}}) {{ id }} }}"
        self.assertEqual(self.data(beyond, some), [])

        every = self.make_user("every", f"netbox_timing.view_{model_name}")
        count = self.model._default_manager.count()
        self.assertEqual(len(self.data(listed, every)), count)

    def assert_constant_queries(self, fields: str, few: list[Model]) -> None:
        """Assert that a list of all rows takes as many database queries as a list of a few."""
        ids = ", ".join(str(row.pk) for row in few)
        name = f"{self.query_name}_list"
        self.assertLess(len(few), self.model._default_manager.count())
        user = self.make_user("counter", *VIEW_ALL)
        # The first query fills caches such as the one of the content types.
        self.data(f"{{ {name} {{ {fields} }} }}", user)
        counts = []
        for arguments in (f"(filters: {{id: {{in_list: [{ids}]}}}})", ""):
            with CaptureQueriesContext(
                connection,
            ) as queries:
                rows = self.data(f"{{ {name}{arguments} {{ {fields} }} }}", user)
            counts.append((len(rows), len(queries)))
        self.assertEqual(counts[0][0], len(few))
        self.assertEqual(counts[0][1], counts[1][1], counts)


class TimingDomainGraphQLTest(GraphQLTestBase):
    """The queries ``timing_domain`` and ``timing_domain_list``."""

    model = TimingDomain
    query_name = "timing_domain"

    def test_single(self) -> None:
        """A single domain has every field with its value."""
        self.assert_all_fields_exist()
        common, expected = self.common_fields(self.core, "core note", owner=True)
        fields = (
            "name tenant { name } profile domain_number transport delay_mechanism network_limit_ns "
            "dynamic_allowance_ns synce_option"
        )
        self.assertEqual(
            self.single(self.core, f"{fields} {common}"),
            {
                "name": "Core",
                "tenant": {"name": "Operator"},
                "profile": "g8275-1",
                "domain_number": 24,
                "transport": "ethernet",
                "delay_mechanism": "e2e",
                "network_limit_ns": 1100,
                "dynamic_allowance_ns": 200,
                "synce_option": "option-1",
                **expected,
            },
        )

    def test_list(self) -> None:
        """The list has every domain, with null for what is empty, and can be read in pages."""
        rows = self.data("{ timing_domain_list { name domain_number synce_option tenant { name } owner { name } } }")
        empty = {"synce_option": None, "tenant": None, "owner": None}
        self.assertEqual(
            rows,
            [
                {
                    "name": "Core",
                    "domain_number": 24,
                    "synce_option": "option-1",
                    "tenant": {"name": "Operator"},
                    "owner": {"name": "Transport team"},
                },
                {"name": "Partial", "domain_number": 44, **empty},
                {"name": "Peer", "domain_number": 7, **empty},
            ],
        )
        page = self.data("{ timing_domain_list(pagination: {offset: 1, limit: 1}) { name } }")
        self.assertEqual(page, [{"name": "Partial"}])

    def test_relations(self) -> None:
        """A domain leads to its tenant and its clocks, and these lead back."""
        self.assertEqual(
            self.single(self.core, "tenant { id } clocks { id domain { name } }"),
            {
                "tenant": {"id": str(self.tenant.pk)},
                "clocks": [{"id": str(row.pk), "domain": {"name": "Core"}} for row in (self.bc, self.gm)],
            },
        )

    def test_filters(self) -> None:
        """Every field of a domain can be filtered."""
        self.assert_common_filters("Core", ["Partial", "Peer"])
        self.assert_finds(
            {
                'name: {i_starts_with: "p"}': ["Partial", "Peer"],
                "profile: {exact: PROFILE_G8275_1}": ["Core"],
                "profile: {in_list: [PROFILE_G8275_2, PROFILE_IEEE1588_P2P]}": ["Partial", "Peer"],
                "domain_number: {range_lookup: {start: 7, end: 24}}": ["Core", "Peer"],
                "domain_number: {comparison_lookup: {gt: 24}}": ["Partial"],
                "transport: {exact: TRANSPORT_UDP_IPV4}": ["Partial"],
                "delay_mechanism: {exact: MECHANISM_P2P}": ["Peer"],
                "network_limit_ns: {filter_lookup: {exact: 1100}}": ["Core"],
                "dynamic_allowance_ns: {filter_lookup: {is_null: true}}": ["Partial", "Peer"],
                "synce_option: {exact: OPTION_1}": ["Core"],
                'description: {contains: "core"}': ["Core"],
                'comments: {exact: "Two rooms"}': ["Core"],
                f"tenant_id: {self.tenant.pk}": ["Core"],
                'tenant: {slug: {exact: "operator"}}': ["Core"],
                f"owner_id: {self.owner.pk}": ["Core"],
                'owner: {name: {exact: "Transport team"}}': ["Core"],
                # Two clocks of the domain match, the domain is found once.
                "clocks: {priority1: {filter_lookup: {exact: 128}}}": ["Core", "Partial"],
                "clocks: {slave_only: {exact: true}}": ["Peer"],
                "NOT: {clocks: {role: {exact: ROLE_T_GM}}}": ["Peer"],
                "domain_number: {filter_lookup: {exact: 7}}, OR: {clocks: {role: {exact: ROLE_T_BC}}}": [
                    "Core",
                    "Peer",
                ],
            }
        )

    def test_permissions_required(self) -> None:
        """A domain is shown only to a user who may view it."""
        self.assert_permissions(self.core, self.peer)

    def test_hidden_clocks(self) -> None:
        """Hidden clocks are left out of the list of clocks, and no filter tells anything about them."""
        user = self.make_user("part", "netbox_timing.view_timingdomain")
        self.grant(user, "netbox_timing.view_clocknode", {"role": RoleChoices.T_GM})
        self.assertEqual(self.single(self.core, "clocks { role }", user), {"clocks": [{"role": "t-gm"}]})
        self.assertEqual(self.single(self.core, "tenant { id } owner { id }", user), {"tenant": None, "owner": None})
        aliased = "a: clocks(filters: {role: {exact: ROLE_T_BC}}) { id } b: clocks(pagination: {limit: 5}) { role }"
        self.assertEqual(self.single(self.core, aliased, user), {"a": [], "b": [{"role": "t-gm"}]})
        for filters, expected in {
            "clocks: {role: {exact: ROLE_T_BC}}": [],
            "clocks: {role: {exact: ROLE_T_GM}}": ["Core", "Partial"],
            f"clocks: {{id: {{exact: {self.oc.pk}}}}}": [],
            f"tenant_id: {self.tenant.pk}": [],
            'tenant: {slug: {exact: "operator"}}': [],
            'owner: {name: {exact: "Transport team"}}': [],
            'tags: {slug: {exact: "lab"}}': [],
            'journal_entries: {comments: {contains: "Checked"}}': [],
        }.items():
            with self.subTest(filters=filters):
                self.assertEqual(self.found(filters, user), expected)

    def test_queries_do_not_grow_with_rows(self) -> None:
        """The list with nested clocks takes the same number of queries for one row and for all."""
        self.assert_constant_queries("display name clocks { display ports { display clock { display } } }", [self.core])


class ClockNodeGraphQLTest(GraphQLTestBase):
    """The queries ``clock_node`` and ``clock_node_list``."""

    model = ClockNode
    query_name = "clock_node"

    def test_single(self) -> None:
        """A single clock has every field with its value."""
        self.assert_all_fields_exist()
        common, expected = self.common_fields(self.gm, "clock note", owner=True)
        fields = (
            "device { name } domain { name } status role slave_only primary_reference clock_class clock_accuracy "
            "offset_scaled_log_variance priority1 priority2 local_priority performance_class holdover_spec"
        )
        self.assertEqual(
            self.single(self.gm, f"{fields} {common}"),
            {
                "device": {"name": "GM"},
                "domain": {"name": "Core"},
                "status": "active",
                "role": "t-gm",
                "slave_only": False,
                "primary_reference": "prtc-a",
                "clock_class": 6,
                "clock_accuracy": 0x21,
                "offset_scaled_log_variance": 0x4E5D,
                "priority1": 128,
                "priority2": 10,
                "local_priority": 20,
                "performance_class": None,
                "holdover_spec": "1.5 µs for 4 h",
                **expected,
            },
        )

    def test_list(self) -> None:
        """The list has every clock, by domain and device, with null for what is empty."""
        rows = self.data("{ clock_node_list { display slave_only priority1 clock_class performance_class } }")
        self.assertEqual(
            [tuple(row.values()) for row in rows],
            [
                ("BC (Core)", False, 128, 248, "B"),
                ("GM (Core)", False, 128, 6, None),
                ("GM2 (Partial)", False, 128, 7, None),
                ("OC (Peer)", True, 200, None, None),
            ],
        )

    def test_relations(self) -> None:
        """A clock leads to its device, domain, ports and sources, and these lead back."""
        fields = (
            "device { id } domain { id } ports { id clock { id } } "
            "sources { id clock { id } port { id } upstream { clock { id } } }"
        )
        this = {"id": str(self.bc.pk)}
        self.assertEqual(
            self.single(self.bc, fields),
            {
                "device": {"id": str(self.bc.device_id)},
                "domain": {"id": str(self.core.pk)},
                "ports": [{"id": str(row.pk), "clock": this} for row in (self.bc1, self.bc2)],
                "sources": [
                    {
                        "id": str(source.pk),
                        "clock": this,
                        "port": {"id": str(port.pk)},
                        "upstream": {"clock": {"id": str(self.gm.pk)}},
                    }
                    for source, port in ((self.first, self.bc1), (self.second, self.bc2))
                ],
            },
        )

    def test_filters(self) -> None:
        """Every field of a clock can be filtered."""
        self.assert_common_filters("GM", ["BC", "GM2", "OC"])
        self.assert_finds(
            {
                f"device_id: {self.bc.device_id}": ["BC"],
                'device: {name: {starts_with: "GM"}}': ["GM", "GM2"],
                f"domain_id: {self.core.pk}": ["BC", "GM"],
                "domain: {profile: {exact: PROFILE_G8275_2}}": ["GM2"],
                "status: {exact: STATUS_ACTIVE}": ["GM"],
                "role: {in_list: [ROLE_T_BC, ROLE_ORDINARY]}": ["BC", "OC"],
                "slave_only: {exact: true}": ["OC"],
                "primary_reference: {exact: REFERENCE_GNSS}": ["GM2"],
                "primary_reference: {is_null: true}": ["BC", "OC"],
                "clock_class: {range_lookup: {start: 6, end: 7}}": ["GM", "GM2"],
                "clock_accuracy: {filter_lookup: {exact: 33}}": ["GM"],
                "offset_scaled_log_variance: {comparison_lookup: {gt: 20061}}": ["BC"],
                "priority1: {filter_lookup: {exact: 200}}": ["OC"],
                "priority2: {filter_lookup: {exact: 10}}": ["GM"],
                "local_priority: {comparison_lookup: {lt: 128}}": ["GM"],
                "performance_class: {exact: CLASS_B}": ["BC"],
                'holdover_spec: {contains: "4 h"}': ["GM"],
                'description: {i_contains: "rooftop"}': ["GM"],
                'comments: {exact: "Room 1"}': ["GM"],
                f"owner_id: {self.owner.pk}": ["GM"],
                'owner: {name: {exact: "Transport team"}}': ["GM"],
                'ports: {interface: {name: {exact: "eth2"}}}': ["BC", "GM"],
                "ports: {master_only: {exact: false}}": ["BC", "OC"],
                "sources: {rank: {comparison_lookup: {gte: 1}}}": ["BC"],
                "sources: {upstream: {clock: {status: {exact: STATUS_ACTIVE}}}}": ["BC"],
            }
        )

    def test_permissions_required(self) -> None:
        """A clock is shown only to a user who may view it."""
        self.assert_permissions(self.gm, self.bc)

    def test_accuracy_and_variance_are_integers(self) -> None:
        """Accuracy and variance are read as integers, and a filter refuses a hexadecimal text."""
        row = self.single(self.gm, "clock_accuracy offset_scaled_log_variance")
        self.assertEqual(row, {"clock_accuracy": 33, "offset_scaled_log_variance": 20061})
        types = self.data('{ __type(name: "ClockNodeType") { fields { name type { name } } } }')["fields"]
        named = {field["name"]: field["type"]["name"] for field in types}
        for field in ("clock_accuracy", "offset_scaled_log_variance"):
            self.assertEqual(named[field], "Int")
            query = f'{{ clock_node_list(filters: {{{field}: {{filter_lookup: {{exact: "0x21"}}}}}}) {{ id }} }}'
            answer = self.ask(query)
            self.assertIsNone(answer.get("data"))
            self.assertIn('Int cannot represent non-integer value: "0x21"', answer["errors"][0]["message"])

    def test_hidden_relations(self) -> None:
        """Hidden parts of a clock are null, are not named in its text and cannot be asked for."""
        user = self.make_user("part", "netbox_timing.view_clocknode")
        self.assertEqual(
            self.single(self.bc, "display device { id } domain { id } ports { id } sources { id }", user),
            {
                "display": "hidden device (hidden domain)",
                "device": None,
                "domain": None,
                "ports": [],
                "sources": [],
            },
        )
        self.grant(user, "dcim.view_device", {"name": "GM"})
        self.grant(user, "netbox_timing.view_timingdomain", {"name": "Core"})
        rows = self.data("{ clock_node_list { display a: device { name } b: device { id } } }", user)
        gm = {"display": "GM (Core)", "a": {"name": "GM"}, "b": {"id": str(self.gm.device_id)}}
        hidden = {"a": None, "b": None}
        self.assertEqual(
            rows,
            [
                {"display": "hidden device (Core)", **hidden},
                gm,
                {"display": "hidden device (hidden domain)", **hidden},
                {"display": "hidden device (hidden domain)", **hidden},
            ],
        )
        for filters, expected in {
            'device: {name: {in_list: ["GM", "BC"]}}': ["GM"],
            f"device_id: {self.bc.device_id}": [],
            f"domain_id: {self.partial.pk}": [],
            "domain: {domain_number: {filter_lookup: {exact: 7}}}": [],
            "ports: {master_only: {exact: true}}": [],
            "sources: {rank: {filter_lookup: {exact: 1}}}": [],
        }.items():
            with self.subTest(filters=filters):
                self.assertEqual(self.found(filters, user), expected)

    def test_same_relation_asked_twice(self) -> None:
        """A relation asked under two names, with other filters or in a fragment, hides the same rows."""
        user = self.make_user("part", "netbox_timing.view_clocknode", "netbox_timing.view_timingport")
        self.grant(user, "netbox_timing.view_timingdomain", {"name": "Core"})
        self.grant(user, "dcim.view_device", {"name": "GM"})
        self.grant(user, "dcim.view_interface", {"name": "eth1"})
        query = (
            f"{{ clock_node(id: {self.gm.pk}) {{ "
            "a: ports(filters: {local_priority: {filter_lookup: {exact: 30}}}) { display clock { display } } "
            "b: ports(pagination: {offset: 1, limit: 1}) { ...port } c: ports { ...port } "
            "d: domain { clocks { display } } e: domain { clocks { display device { name } } } } } "
            "fragment port on TimingPortType { display x: interface { name } y: interface { id } }"
        )
        visible = {"display": "GM (Core) eth1", "x": {"name": "eth1"}, "y": {"id": str(self.gm1.interface_id)}}
        hidden = {"display": "GM (Core) hidden interface", "x": None, "y": None}
        self.assertEqual(
            self.data(query, user),
            {
                "a": [{"display": "GM (Core) eth1", "clock": {"display": "GM (Core)"}}],
                "b": [hidden],
                "c": [visible, hidden],
                "d": {"clocks": [{"display": "hidden device (Core)"}, {"display": "GM (Core)"}]},
                "e": {
                    "clocks": [
                        {"display": "hidden device (Core)", "device": None},
                        {"display": "GM (Core)", "device": {"name": "GM"}},
                    ]
                },
            },
        )

    def test_display_of_unnamed_device(self) -> None:
        """The text of a clock on a device without a name is the one NetBox shows."""
        clock = self.make_clock(self.peer, self.make_device(None), RoleChoices.BOUNDARY)
        self.assertEqual(self.single(clock, "display"), {"display": str(clock)})

    def test_queries_do_not_grow_with_rows(self) -> None:
        """The list with everything nested takes the same number of queries for two rows and for all."""
        fields = "display device { name } domain { name } ports { display } sources { display upstream { display } }"
        self.assert_constant_queries(fields, [self.gm, self.bc])


class TimingPortGraphQLTest(GraphQLTestBase):
    """The queries ``timing_port`` and ``timing_port_list``."""

    model = TimingPort
    query_name = "timing_port"

    FIELDS = (
        "clock { id } interface { name } master_only local_priority ip_address { address } multicast_address "
        "log_announce_interval log_sync_interval log_min_delay_req_interval log_min_pdelay_req_interval "
        "delay_asymmetry_ns synce_enabled synce_ql_out synce_ql_in_expected"
    )

    def test_single(self) -> None:
        """A single port has every field with its value."""
        self.assert_all_fields_exist()
        common, expected = self.common_fields(self.gm1, "port note")
        self.assertEqual(
            self.single(self.gm1, f"{self.FIELDS} {common}"),
            {
                "clock": {"id": str(self.gm.pk)},
                "interface": {"name": "eth1"},
                "master_only": True,
                "local_priority": 30,
                "ip_address": None,
                "multicast_address": "01-1B-19-00-00-00",
                "log_announce_interval": -3,
                "log_sync_interval": -4,
                "log_min_delay_req_interval": -4,
                "log_min_pdelay_req_interval": None,
                "delay_asymmetry_ns": -15,
                "synce_enabled": True,
                "synce_ql_out": "prtc",
                "synce_ql_in_expected": "dnu",
                **expected,
            },
        )
        # The values a port under G.8275.1 cannot have.
        self.assertEqual(self.single(self.udp, "ip_address { address }"), {"ip_address": {"address": "192.0.2.1/24"}})
        self.assertEqual(self.single(self.p2p, "log_min_pdelay_req_interval"), {"log_min_pdelay_req_interval": -2})

    def test_list(self) -> None:
        """The list has every port, by clock and interface."""
        rows = self.data("{ timing_port_list { display master_only log_sync_interval synce_ql_out } }")
        self.assertEqual(
            [tuple(row.values()) for row in rows],
            [
                ("BC (Core) eth1", False, -4, None),
                ("BC (Core) eth2", False, -4, None),
                ("GM (Core) eth1", True, -4, "prtc"),
                ("GM (Core) eth2", True, -4, None),
                ("GM2 (Partial) eth1", True, -5, None),
                ("OC (Peer) eth1", False, 0, None),
            ],
        )

    def test_relations(self) -> None:
        """A port leads to its clock, interface and address, and to the sources at both of its ends."""
        fields = "clock { id } interface { id } ip_address { id } sources { id } downstream_sources { id }"
        empty: dict[str, Any] = {"ip_address": None, "sources": [], "downstream_sources": []}
        for port, expected in (
            (self.bc1, {**empty, "sources": [{"id": str(self.first.pk)}]}),
            (self.gm1, {**empty, "downstream_sources": [{"id": str(self.first.pk)}]}),
            (self.udp, {**empty, "ip_address": {"id": str(self.address.pk)}}),
        ):
            ends = {"clock": {"id": str(port.clock_id)}, "interface": {"id": str(port.interface_id)}}
            self.assertEqual(self.single(port, fields), {**ends, **expected})

    def test_filters(self) -> None:
        """Every field of a port can be filtered."""
        others = ["BC eth1", "BC eth2", "GM eth2", "GM2 eth1", "OC eth1"]
        self.assert_common_filters("GM eth1", others)
        self.assert_finds(
            {
                f"clock_id: {self.bc.pk}": ["BC eth1", "BC eth2"],
                "clock: {role: {exact: ROLE_T_GM}}": ["GM eth1", "GM eth2", "GM2 eth1"],
                f"clock: {{domain_id: {self.peer.pk}}}": ["OC eth1"],
                f"interface_id: {self.gm1.interface_id}": ["GM eth1"],
                'interface: {name: {exact: "eth2"}}': ["BC eth2", "GM eth2"],
                "master_only: {exact: false}": ["BC eth1", "BC eth2", "OC eth1"],
                "local_priority: {comparison_lookup: {lt: 128}}": ["GM eth1"],
                "local_priority: {filter_lookup: {is_null: true}}": ["OC eth1"],
                f"ip_address_id: {self.address.pk}": ["GM2 eth1"],
                'ip_address: {address: {exact: "192.0.2.1/24"}}': ["GM2 eth1"],
                "multicast_address: {exact: ADDRESS_01_1B_19_00_00_00}": ["GM eth1"],
                "log_announce_interval: {filter_lookup: {exact: -1}}": ["GM2 eth1"],
                "log_sync_interval: {comparison_lookup: {lt: -4}}": ["GM2 eth1"],
                "log_min_delay_req_interval: {range_lookup: {start: -7, end: -5}}": ["GM2 eth1"],
                "log_min_pdelay_req_interval: {filter_lookup: {exact: -2}}": ["OC eth1"],
                "delay_asymmetry_ns: {comparison_lookup: {lt: 0}}": ["GM eth1"],
                "synce_enabled: {exact: true}": ["GM eth1"],
                "synce_ql_out: {exact: LEVEL_PRTC}": ["GM eth1"],
                "synce_ql_in_expected: {exact: LEVEL_DNU}": ["GM eth1"],
                "sources: {rank: {filter_lookup: {exact: 2}}}": ["BC eth2"],
                "downstream_sources: {rank: {filter_lookup: {exact: 2}}}": ["GM eth2"],
            }
        )

    def test_permissions_required(self) -> None:
        """A port is shown only to a user who may view it."""
        self.assert_permissions(self.gm1, self.bc1)

    def test_hidden_relations(self) -> None:
        """Hidden parts of a port are null, are not named in its text and cannot be asked for."""
        user = self.make_user("part", "netbox_timing.view_timingport")
        fields = "display clock { id } interface { id } ip_address { id } sources { id } downstream_sources { id } "
        nothing: dict[str, Any] = {
            "clock": None,
            "interface": None,
            "ip_address": None,
            "sources": [],
            "downstream_sources": [],
        }
        for port in (self.udp, self.bc1, self.gm1):
            self.assertEqual(self.single(port, fields, user), {"display": "hidden clock hidden interface", **nothing})
        for permission in VIEW_ALL[4:]:
            self.grant(user, permission)
        self.grant(user, "netbox_timing.view_clocknode", {"role": RoleChoices.T_GM})
        rows = self.data(f"{{ timing_port_list(filters: {{NOT: {{clock_id: {self.gm2.pk}}}}}) {{ display }} }}", user)
        self.assertEqual(
            [row["display"] for row in rows],
            [
                "hidden clock eth1",
                "hidden clock eth2",
                "GM (hidden domain) eth1",
                "GM (hidden domain) eth2",
                "hidden clock eth1",
            ],
        )
        for filters, expected in {
            f"clock_id: {self.bc.pk}": [],
            f"clock_id: {self.gm2.pk}": ["GM2 eth1"],
            "clock: {priority1: {filter_lookup: {is_null: false}}}": ["GM eth1", "GM eth2", "GM2 eth1"],
            'clock: {domain: {name: {exact: "Core"}}}': [],
            'ip_address: {address: {exact: "192.0.2.1/24"}}': [],
            f"ip_address_id: {self.address.pk}": [],
            "sources: {rank: {filter_lookup: {exact: 1}}}": [],
            "downstream_sources: {rank: {filter_lookup: {exact: 1}}}": [],
        }.items():
            with self.subTest(filters=filters):
                self.assertEqual(self.found(filters, user), expected)

    def test_queries_do_not_grow_with_rows(self) -> None:
        """The list with everything nested takes the same number of queries for two rows and for all."""
        fields = "display clock { display } interface { name } sources { display } downstream_sources { display }"
        self.assert_constant_queries(fields, [self.gm1, self.bc1])


class TimingSourceGraphQLTest(GraphQLTestBase):
    """The queries ``timing_source`` and ``timing_source_list``."""

    model = TimingSource
    query_name = "timing_source"

    def test_single(self) -> None:
        """A single source has every field with its value."""
        self.assert_all_fields_exist()
        common, expected = self.common_fields(self.first, "source note")
        fields = "clock { id } rank port { id } upstream { id } link_time_error_ns"
        self.assertEqual(
            self.single(self.first, f"{fields} {common}"),
            {
                "clock": {"id": str(self.bc.pk)},
                "rank": 1,
                "port": {"id": str(self.bc1.pk)},
                "upstream": {"id": str(self.gm1.pk)},
                "link_time_error_ns": 10,
                **expected,
            },
        )

    def test_list(self) -> None:
        """The list has every source, by clock and rank."""
        self.assertEqual(
            self.data("{ timing_source_list { display rank link_time_error_ns } }"),
            [
                {"display": "BC (Core) rank 1", "rank": 1, "link_time_error_ns": 10},
                {"display": "BC (Core) rank 2", "rank": 2, "link_time_error_ns": None},
            ],
        )

    def test_relations(self) -> None:
        """A source leads to its clock and both ports, and each port leads back."""
        fields = (
            "clock { id sources { id } } port { id sources { id } clock { id } } "
            "upstream { id downstream_sources { id } clock { id } }"
        )
        this = [{"id": str(self.second.pk)}]
        self.assertEqual(
            self.single(self.second, fields),
            {
                "clock": {"id": str(self.bc.pk), "sources": [{"id": str(self.first.pk)}, *this]},
                "port": {"id": str(self.bc2.pk), "sources": this, "clock": {"id": str(self.bc.pk)}},
                "upstream": {
                    "id": str(self.gm2nd.pk),
                    "downstream_sources": this,
                    "clock": {"id": str(self.gm.pk)},
                },
            },
        )

    def test_filters(self) -> None:
        """Every field of a source can be filtered."""
        self.assert_common_filters("rank 1", ["rank 2"])
        self.assert_finds(
            {
                f"clock_id: {self.bc.pk}": ["rank 1", "rank 2"],
                f"clock_id: {self.gm.pk}": [],
                "clock: {role: {exact: ROLE_T_BC}}": ["rank 1", "rank 2"],
                "rank: {comparison_lookup: {gt: 1}}": ["rank 2"],
                f"port_id: {self.bc2.pk}": ["rank 2"],
                'port: {interface: {name: {exact: "eth1"}}}': ["rank 1"],
                f"upstream_id: {self.gm2nd.pk}": ["rank 2"],
                "upstream: {synce_enabled: {exact: true}}": ["rank 1"],
                "link_time_error_ns: {filter_lookup: {exact: 10}}": ["rank 1"],
                "link_time_error_ns: {filter_lookup: {is_null: true}}": ["rank 2"],
            }
        )

    def test_permissions_required(self) -> None:
        """A source is shown only to a user who may view it."""
        self.assert_permissions(self.first, self.second)

    def test_hidden_relations(self) -> None:
        """Hidden ends of a source are null, are not named in its text and cannot be asked for."""
        user = self.make_user("part", "netbox_timing.view_timingsource")
        self.assertEqual(
            self.single(self.first, "display clock { id } port { id } upstream { id }", user),
            {"display": "hidden clock rank 1", "clock": None, "port": None, "upstream": None},
        )
        self.grant(user, "netbox_timing.view_timingport", {"master_only": False})
        nested = "port { id clock { id } sources { rank } } upstream { id }"
        self.assertEqual(
            self.single(self.first, nested, user),
            {"port": {"id": str(self.bc1.pk), "clock": None, "sources": [{"rank": 1}]}, "upstream": None},
        )
        for filters, expected in {
            f"clock_id: {self.bc.pk}": [],
            "clock: {role: {exact: ROLE_T_BC}}": [],
            f"port_id: {self.bc1.pk}": ["rank 1"],
            f"upstream_id: {self.gm1.pk}": [],
            "upstream: {master_only: {exact: true}}": [],
        }.items():
            with self.subTest(filters=filters):
                self.assertEqual(self.found(filters, user), expected)

    def test_same_relation_asked_twice(self) -> None:
        """Sources reached under two names from a port have their full text."""
        query = (
            f"{{ timing_port(id: {self.bc1.pk}) {{ a: sources(filters: {{rank: {{filter_lookup: {{exact: 1}}}}}}) "
            "{ display port { display } } b: sources { display port { display } } } }"
        )
        source = [{"display": "BC (Core) rank 1", "port": {"display": "BC (Core) eth1"}}]
        self.assertEqual(self.data(query), {"a": source, "b": source})

    def test_queries_do_not_grow_with_rows(self) -> None:
        """The list with everything nested takes the same number of queries for one row and for all."""
        self.assert_constant_queries("display clock { display } port { display } upstream { display }", [self.first])
