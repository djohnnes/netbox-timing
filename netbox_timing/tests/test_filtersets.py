"""The filters of the four lists, as the list page and the REST API use them."""

from typing import Any, ClassVar

from core.models import ObjectType
from django.db.models import BooleanField, ForeignKey
from django.http import QueryDict
from django.test import TestCase
from django.urls import reverse
from extras.models import Tag
from netbox.registry import registry
from netbox.search.backends import search_backend
from tenancy.models import Tenant, TenantGroup
from users.models import Owner, OwnerGroup

from netbox_timing import filtersets, forms
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.search import TimingDomainIndex, filter_by_text
from netbox_timing.tests.base import TimingObjectsMixin

MODELS: tuple[Any, ...] = (TimingDomain, ClockNode, TimingPort, TimingSource)

# Filters every NetBox filter set has and NetBox tests itself.
NETBOX_FILTERS = {
    "id",
    "created",
    "last_updated",
    "created_by_request",
    "updated_by_request",
    "modified_by_request",
    "q",
}

# A case: the query parameters and the labels of the rows they find.
Case = tuple[dict[str, Any], set[str]]


class FilterCases(TimingObjectsMixin, TestCase):
    """Run cases against the filter set, the list page and the filter form of one model."""

    model: ClassVar[Any]
    rows: ClassVar[dict[str, Any]]

    @classmethod
    def make_tags(cls) -> None:
        """Create two tags."""
        cls.red = Tag.objects.create(name="Red", slug="red")
        cls.blue = Tag.objects.create(name="Blue", slug="blue")

    @classmethod
    def make_owners(cls) -> None:
        """Create two owners in two groups."""
        cls.owners = [
            Owner.objects.create(name=f"Team {number}", group=OwnerGroup.objects.create(name=f"Department {number}"))
            for number in (1, 2)
        ]

    @staticmethod
    def query(params: dict[str, Any]) -> QueryDict:
        """Return the parameters as a request carries them, that is as text."""
        query = QueryDict(mutable=True)
        for name, value in params.items():
            query.setlist(name, [str(item) for item in (value if isinstance(value, list) else [value])])
        return query

    def filterset(self, params: dict[str, Any]) -> Any:
        """Return the filter set of the model for these parameters."""
        return getattr(filtersets, f"{self.model.__name__}FilterSet")(self.query(params), self.model.objects.all())

    def found(self, params: dict[str, Any]) -> set[str]:
        """Return the labels of the rows the filter set finds; every parameter has to be valid."""
        filterset = self.filterset(params)
        self.assertTrue(filterset.is_valid(), filterset.errors)
        self.assertLessEqual(set(params), set(filterset.filters))
        return self.labels(filterset.qs)

    def labels(self, found: Any) -> set[str]:
        """Return the labels of rows and check that none is found twice."""
        keys = [row.pk for row in found]
        self.assertEqual(len(keys), len(set(keys)))
        return {label for label, row in self.rows.items() if row.pk in keys}

    def listed(self, params: dict[str, Any]) -> set[str]:
        """Return the labels of the rows the list page shows."""
        if "_auth_user_id" not in self.client.session:
            user = self.make_user("reader", f"netbox_timing.view_{self.model._meta.model_name}")
            self.client.force_login(user)
        url = reverse(f"plugins:netbox_timing:{self.model._meta.model_name}_list")
        response = self.client.get(url, self.query(params))
        self.assertEqual(response.status_code, 200)
        return self.labels(row.record for row in response.context["table"].rows)

    def assert_cases(self, cases: list[Case]) -> None:
        """Assert that filter set and list page find exactly the expected rows of every case."""
        for params, expected in cases:
            with self.subTest(params=params):
                self.assertEqual(self.found(params), expected)
                self.assertEqual(self.listed(params), expected)

    def assert_every_filter_has_a_case(self, cases: list[Case]) -> None:
        """Assert that no filter of the filter set is missing in the cases."""
        names = {name for name in self.filterset({}).filters if "__" not in name}
        self.assertEqual(
            names - NETBOX_FILTERS, {name for params, _found in cases for name in params if "__" not in name}
        )

    def assert_refused_value(self, name: str, value: Any) -> None:
        """Assert that the filter set refuses a value and names its filter."""
        filterset = self.filterset({name: value})
        self.assertFalse(filterset.is_valid())
        self.assertEqual(set(filterset.errors), {name})

    def assert_form(self, values: dict[str, Any], names: set[str]) -> None:
        """Assert that the filter form has these fields, that the filter set knows them, and that they are accepted."""
        form_class = getattr(forms, f"{self.model.__name__}FilterForm")
        fields = set(form_class().fields)
        self.assertLessEqual(names | {"q", "tag"}, fields)
        self.assertLessEqual(fields - {"filter_id"}, set(self.filterset({}).filters))
        self.assertEqual(set(values), names | {"q", "tag"})
        form = form_class(self.query(values))
        self.assertTrue(form.is_valid(), form.errors)
        empty = [name for name in values if form.cleaned_data[name] in (None, "", []) or not str(form[name].value())]
        self.assertEqual(empty, [])

    def assert_same_as_global_search(self, texts: dict[str, set[str]]) -> None:
        """Assert that the text filter and the global search both find exactly the expected rows."""
        search_backend.cache(self.model.objects.all())
        object_type = ObjectType.objects.get_for_model(self.model)
        for text, expected in texts.items():
            with self.subTest(text=text):
                self.assertEqual(self.found({"q": text}), expected)
                results = search_backend.search(text, object_types=[object_type])
                self.assertEqual(self.labels(result.object for result in results), expected)


class TimingDomainFilterTest(FilterCases):
    """The filters of the list of domains."""

    model = TimingDomain

    @classmethod
    def setUpTestData(cls) -> None:
        """Create three domains that differ in every field."""
        cls.make_tags()
        cls.make_owners()
        cls.groups = [TenantGroup.objects.create(name=f"Group {number}", slug=f"group-{number}") for number in (1, 2)]
        cls.tenants = [
            Tenant.objects.create(name=f"Tenant {number}", slug=f"tenant-{number}", group=group)
            for number, group in enumerate(cls.groups, start=1)
        ]
        cls.rows = {
            "metro": cls.make_domain(
                "Metro North",
                "g8275-1",
                network_limit_ns=1100,
                dynamic_allowance_ns=200,
                synce_option="option-1",
                tenant=cls.tenants[0],
                owner=cls.owners[0],
                description="Core ring",
                comments="Built in spring",
            ),
            "mobile": cls.make_domain(
                "Mobile South",
                "g8275-2",
                synce_option="option-2",
                tenant=cls.tenants[1],
                owner=cls.owners[1],
                description="Radio sites",
                comments="Built in autumn",
            ),
            "studio": cls.make_domain("Studio", "ieee1588-p2p", domain_number=0, transport="udp-ipv6"),
        }
        cls.rows["metro"].tags.add(cls.red, cls.blue)
        cls.rows["mobile"].tags.add(cls.blue)

    def test_each_filter(self) -> None:
        """Every filter finds the rows with its value, and several values find the rows with any of them."""
        cases: list[Case] = [
            ({"name": "Metro North"}, {"metro"}),
            ({"name": "metro north"}, set()),
            ({"name__ic": "SOUTH"}, {"mobile"}),
            ({"profile": "g8275-1"}, {"metro"}),
            ({"profile": ["g8275-1", "ieee1588-p2p"]}, {"metro", "studio"}),
            ({"profile__n": "g8275-1"}, {"mobile", "studio"}),
            ({"domain_number": 24}, {"metro"}),
            ({"domain_number": 0}, {"studio"}),
            ({"domain_number": [24, 44]}, {"metro", "mobile"}),
            ({"domain_number__gte": 24}, {"metro", "mobile"}),
            ({"transport": "udp-ipv4"}, {"mobile"}),
            ({"transport": ["ethernet", "udp-ipv6"]}, {"metro", "studio"}),
            ({"delay_mechanism": "p2p"}, {"studio"}),
            ({"delay_mechanism": "e2e"}, {"metro", "mobile"}),
            ({"network_limit_ns": 1100}, {"metro"}),
            ({"network_limit_ns__empty": True}, {"mobile", "studio"}),
            ({"dynamic_allowance_ns": 200}, {"metro"}),
            ({"dynamic_allowance_ns": 201}, set()),
            ({"synce_option": "option-1"}, {"metro"}),
            ({"synce_option": ["option-1", "option-2"]}, {"metro", "mobile"}),
            ({"synce_option__empty": True}, {"studio"}),
            ({"tenant_id": self.tenants[0].pk}, {"metro"}),
            ({"tenant": "tenant-2"}, {"mobile"}),
            ({"tenant_group_id": self.groups[0].pk}, {"metro"}),
            ({"tenant_group": ["group-1", "group-2"]}, {"metro", "mobile"}),
            ({"description": "Core ring"}, {"metro"}),
            ({"comments": "Built in autumn"}, {"mobile"}),
            ({"owner_id": self.owners[0].pk}, {"metro"}),
            ({"owner": "Team 2"}, {"mobile"}),
            ({"owner_group_id": self.owners[0].group.pk}, {"metro"}),
            ({"owner_group": "Department 2"}, {"mobile"}),
            ({"tag": "blue"}, {"metro", "mobile"}),
            ({"tag": ["red", "blue"]}, {"metro"}),
            ({"tag_id": self.red.pk}, {"metro"}),
            ({"profile": "g8275-1", "transport": "udp-ipv4"}, set()),
        ]
        self.assert_every_filter_has_a_case(cases)
        self.assert_cases(cases)
        self.assert_refused_value("profile", "g8275")
        self.assert_refused_value("domain_number", "x")

    def test_q(self) -> None:
        """The text search finds part of a name, whatever its case, and a blank text finds every row."""
        self.assert_cases(
            [
                ({"q": "metro"}, {"metro"}),
                ({"q": "M"}, {"metro", "mobile"}),
                ({"q": "nothing"}, set()),
                ({"q": "  "}, {"metro", "mobile", "studio"}),
            ]
        )

    def test_filter_form(self) -> None:
        """The filter form offers every choice and foreign-key field, the domain number, owner, tags and text."""
        values = {
            "q": "Metro",
            "profile": ["g8275-1"],
            "domain_number": 24,
            "transport": ["ethernet"],
            "delay_mechanism": ["e2e"],
            "synce_option": ["option-1"],
            "tenant_id": [self.tenants[0].pk],
            "owner_id": [self.owners[0].pk],
            "tag": ["red"],
        }
        self.assert_form(values, set(values) - {"q", "tag"})
        self.assertEqual(self.found(values), {"metro"})

    def test_q_covers_search_fields(self) -> None:
        """Name, description and comments are searched, in the list as in the global search, and nothing else."""
        self.assert_same_as_global_search(
            {
                "north": {"metro"},
                "radio": {"mobile"},
                "spring": {"metro"},
                "built in": {"metro", "mobile"},
                "Tenant 1": set(),
                "g8275": set(),
            }
        )


class ClockNodeFilterTest(FilterCases):
    """The filters of the list of clocks."""

    model = ClockNode

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a grandmaster, a boundary clock and a slave-only clock that differ in every field."""
        cls.make_tags()
        cls.make_owners()
        cls.metro = cls.make_domain("Metro")
        cls.studio = cls.make_domain("Studio", "ieee1588-p2p")
        cls.rows = {
            "gm": cls.make_clock(
                cls.metro,
                "Roof",
                "t-gm",
                status="active",
                primary_reference="prtc-a",
                clock_class=6,
                clock_accuracy=0x21,
                offset_scaled_log_variance=0x4E5D,
                priority1=128,
                priority2=1,
                local_priority=128,
                holdover_spec="Rubidium oscillator",
                description="Rooftop antenna",
                comments="Checked yearly",
                owner=cls.owners[0],
            ),
            "bc": cls.make_clock(
                cls.metro,
                "Cellar",
                "t-bc",
                primary_reference="gnss",
                clock_class=248,
                clock_accuracy=0xFE,
                offset_scaled_log_variance=0xFFFF,
                priority1=128,
                priority2=128,
                local_priority=90,
                performance_class="B",
                holdover_spec="Quartz oscillator",
                description="Basement rack",
                comments="Checked monthly",
                owner=cls.owners[1],
            ),
            "camera": cls.make_clock(
                cls.studio,
                "Camera",
                "ordinary",
                status="decommissioning",
                slave_only=True,
                clock_class=0,
                clock_accuracy=0,
                offset_scaled_log_variance=0,
                priority1=0,
                priority2=0,
            ),
        }
        cls.rows["gm"].tags.add(cls.red, cls.blue)
        cls.rows["bc"].tags.add(cls.blue)

    def test_each_filter(self) -> None:
        """Every filter finds the rows with its value, and several values find the rows with any of them."""
        gm, bc, camera = self.rows.values()
        cases: list[Case] = [
            ({"device_id": gm.device.pk}, {"gm"}),
            ({"device_id": [gm.device.pk, bc.device.pk]}, {"gm", "bc"}),
            ({"device": "Cellar"}, {"bc"}),
            ({"domain_id": self.metro.pk}, {"gm", "bc"}),
            ({"domain": "Studio"}, {"camera"}),
            ({"status": "planned"}, {"bc"}),
            ({"status": ["active", "decommissioning"]}, {"gm", "camera"}),
            ({"status__n": "active"}, {"bc", "camera"}),
            ({"role": "t-gm"}, {"gm"}),
            ({"role": ["t-bc", "ordinary"]}, {"bc", "camera"}),
            ({"slave_only": True}, {"camera"}),
            ({"slave_only": False}, {"gm", "bc"}),
            ({"primary_reference": "prtc-a"}, {"gm"}),
            ({"primary_reference": ["prtc-a", "gnss"]}, {"gm", "bc"}),
            ({"primary_reference__empty": True}, {"camera"}),
            ({"clock_class": 6}, {"gm"}),
            ({"clock_class": 0}, {"camera"}),
            ({"clock_accuracy": 33}, {"gm"}),
            ({"clock_accuracy": 0}, {"camera"}),
            ({"offset_scaled_log_variance": 65535}, {"bc"}),
            ({"offset_scaled_log_variance__lte": 20061}, {"gm", "camera"}),
            ({"priority1": 128}, {"gm", "bc"}),
            ({"priority2": 1}, {"gm"}),
            ({"local_priority": 90}, {"bc"}),
            ({"local_priority__empty": True}, {"camera"}),
            ({"performance_class": "B"}, {"bc"}),
            ({"performance_class": ["A", "C"]}, set()),
            ({"holdover_spec": "Quartz oscillator"}, {"bc"}),
            ({"holdover_spec__ic": "OSCILLATOR"}, {"gm", "bc"}),
            ({"description": "Rooftop antenna"}, {"gm"}),
            ({"comments": "Checked monthly"}, {"bc"}),
            ({"owner_id": self.owners[0].pk}, {"gm"}),
            ({"owner": "Team 2"}, {"bc"}),
            ({"owner_group_id": self.owners[0].group.pk}, {"gm"}),
            ({"owner_group": "Department 2"}, {"bc"}),
            ({"tag": "blue"}, {"gm", "bc"}),
            ({"tag": ["red", "blue"]}, {"gm"}),
            ({"tag_id": self.red.pk}, {"gm"}),
        ]
        self.assert_every_filter_has_a_case(cases)
        self.assert_cases(cases)
        self.assert_refused_value("status", "offline")
        self.assert_refused_value("clock_accuracy", "0x21")
        self.assert_refused_value("offset_scaled_log_variance", "0x4E5D")

    def test_q(self) -> None:
        """The text search finds part of a device name, whatever its case, and a blank text finds every row."""
        self.assert_cases(
            [
                ({"q": "ROOF"}, {"gm"}),
                ({"q": "ce"}, {"bc"}),
                ({"q": "nothing"}, set()),
                ({"q": "  "}, {"gm", "bc", "camera"}),
            ]
        )

    def test_filter_form(self) -> None:
        """The filter form offers every choice, boolean and foreign-key field, owner, tags and text."""
        gm = self.rows["gm"]
        values = {
            "q": "Roof",
            "device_id": [gm.device.pk],
            "domain_id": [self.metro.pk],
            "status": ["active"],
            "role": ["t-gm"],
            "slave_only": "False",
            "primary_reference": ["prtc-a"],
            "performance_class": ["B"],
            "owner_id": [self.owners[0].pk],
            "tag": ["red"],
        }
        self.assert_form(values, set(values) - {"q", "tag"})
        self.assertEqual(self.found(values), set())
        del values["performance_class"]
        self.assertEqual(self.found(values), {"gm"})

    def test_q_covers_search_fields(self) -> None:
        """Device name, holdover specification, description and comments are searched, and nothing else."""
        self.rows["gm"].device.asset_tag = "Inventory 77"
        self.rows["gm"].device.save()
        self.assert_same_as_global_search(
            {
                "cellar": {"bc"},
                "rubidium": {"gm"},
                "basement": {"bc"},
                "yearly": {"gm"},
                "checked": {"gm", "bc"},
                "Inventory 77": set(),
                "Metro": set(),
                "t-gm": set(),
            }
        )


class TimingPortFilterTest(FilterCases):
    """The filters of the list of ports."""

    model = TimingPort

    @classmethod
    def setUpTestData(cls) -> None:
        """Create ports of two Ethernet clocks and two UDP clocks that differ in every field."""
        cls.make_tags()
        cls.metro = cls.make_domain("Metro", synce_option="option-1")
        cls.studio = cls.make_domain("Studio", "ieee1588-p2p", transport="udp-ipv6")
        cls.mobile = cls.make_domain("Mobile", "g8275-2", transport="udp-ipv4")
        cls.clocks = {
            "gm": cls.make_clock(cls.metro, "Roof", "t-gm", primary_reference="prtc-a"),
            "bc": cls.make_clock(cls.metro, "Cellar", "t-bc"),
            "camera": cls.make_clock(cls.studio, "Camera", "ordinary", slave_only=True),
            "edge": cls.make_clock(cls.mobile, "Edge", "t-bc-p"),
        }
        interfaces = {
            label: cls.make_interface(clock.device, name)
            for (label, clock), name in zip(cls.clocks.items(), ("xe-0/0/1", "xe-0/0/2", "eth0", "ge-1"), strict=True)
        }
        cls.addresses = {
            "camera": cls.make_address(interfaces["camera"], "2001:db8::1/64"),
            "edge": cls.make_address(interfaces["edge"], "192.0.2.1/32"),
        }
        g8275_1 = {"log_announce_interval": -3, "log_sync_interval": -4, "log_min_delay_req_interval": -4}
        values: dict[str, dict[str, Any]] = {
            "gm": {
                "master_only": True,
                "local_priority": 10,
                "multicast_address": "01-80-C2-00-00-0E",
                "delay_asymmetry_ns": 25,
                "synce_enabled": True,
                "synce_ql_out": "prtc",
                "synce_ql_in_expected": "dnu",
                **g8275_1,
            },
            "bc": {
                "master_only": False,
                "local_priority": 20,
                "multicast_address": "01-1B-19-00-00-00",
                "delay_asymmetry_ns": -7,
                "synce_enabled": True,
                "synce_ql_out": "sec",
                "synce_ql_in_expected": "prtc",
                **g8275_1,
            },
            "camera": {
                "master_only": False,
                "ip_address": cls.addresses["camera"],
                "log_announce_interval": 1,
                "log_sync_interval": 0,
                "log_min_pdelay_req_interval": 2,
            },
            "edge": {
                "master_only": False,
                "local_priority": 30,
                "ip_address": cls.addresses["edge"],
                "log_announce_interval": -1,
                "log_sync_interval": -5,
                "log_min_delay_req_interval": -6,
            },
        }
        cls.rows = {
            label: cls.make_port(clock, interfaces[label], **values[label]) for label, clock in cls.clocks.items()
        }
        cls.rows["gm"].tags.add(cls.red, cls.blue)
        cls.rows["bc"].tags.add(cls.blue)

    def test_each_filter(self) -> None:
        """Every filter finds the rows with its value, and several values find the rows with any of them."""
        cases: list[Case] = [
            ({"clock_id": self.clocks["gm"].pk}, {"gm"}),
            ({"clock_id": [self.clocks["gm"].pk, self.clocks["edge"].pk]}, {"gm", "edge"}),
            ({"device_id": self.clocks["bc"].device.pk}, {"bc"}),
            ({"device": ["Camera", "Edge"]}, {"camera", "edge"}),
            ({"domain_id": self.metro.pk}, {"gm", "bc"}),
            ({"domain": "Mobile"}, {"edge"}),
            ({"interface_id": self.rows["gm"].interface.pk}, {"gm"}),
            ({"interface": "xe-0/0/2"}, {"bc"}),
            ({"interface__isw": "xe"}, {"gm", "bc"}),
            ({"master_only": True}, {"gm"}),
            ({"master_only": False}, {"bc", "camera", "edge"}),
            ({"local_priority": 10}, {"gm"}),
            ({"local_priority__gt": 10}, {"bc", "edge"}),
            ({"ip_address_id": self.addresses["edge"].pk}, {"edge"}),
            ({"ip_address_id": [address.pk for address in self.addresses.values()]}, {"camera", "edge"}),
            ({"multicast_address": "01-80-C2-00-00-0E"}, {"gm"}),
            ({"multicast_address": ["01-80-C2-00-00-0E", "01-1B-19-00-00-00"]}, {"gm", "bc"}),
            ({"log_announce_interval": -3}, {"gm", "bc"}),
            ({"log_announce_interval__gte": -1}, {"camera", "edge"}),
            ({"log_sync_interval": 0}, {"camera"}),
            ({"log_min_delay_req_interval": -6}, {"edge"}),
            ({"log_min_pdelay_req_interval": 2}, {"camera"}),
            ({"delay_asymmetry_ns": -7}, {"bc"}),
            ({"synce_enabled": True}, {"gm", "bc"}),
            ({"synce_enabled": False}, {"camera", "edge"}),
            ({"synce_ql_out": "prtc"}, {"gm"}),
            ({"synce_ql_out__empty": True}, {"camera", "edge"}),
            ({"synce_ql_in_expected": "prtc"}, {"bc"}),
            ({"synce_ql_in_expected": ["prtc", "dnu"]}, {"gm", "bc"}),
            ({"tag": "blue"}, {"gm", "bc"}),
            ({"tag": ["red", "blue"]}, {"gm"}),
            ({"tag_id": self.red.pk}, {"gm"}),
        ]
        self.assert_every_filter_has_a_case(cases)
        self.assert_cases(cases)
        self.assert_refused_value("synce_ql_out", "best")

    def test_q(self) -> None:
        """The text search finds part of an interface name, whatever its case, and a blank text finds every row."""
        self.assert_cases(
            [
                ({"q": "XE-0"}, {"gm", "bc"}),
                ({"q": "eth0"}, {"camera"}),
                ({"q": "nothing"}, set()),
                ({"q": "  "}, {"gm", "bc", "camera", "edge"}),
            ]
        )

    def test_filter_form(self) -> None:
        """The filter form offers every choice, boolean and foreign-key field, device, domain, tags and text."""
        values = {
            "q": "xe",
            "device_id": [self.clocks["gm"].device.pk],
            "domain_id": [self.metro.pk],
            "clock_id": [self.clocks["gm"].pk],
            "interface_id": [self.rows["gm"].interface.pk],
            "ip_address_id": [self.addresses["edge"].pk],
            "master_only": "True",
            "multicast_address": ["01-80-C2-00-00-0E"],
            "synce_enabled": "True",
            "synce_ql_out": ["prtc"],
            "synce_ql_in_expected": ["dnu"],
            "tag": ["red"],
        }
        self.assert_form(values, set(values) - {"q", "tag"})
        self.assertEqual(self.found(values), set())
        del values["ip_address_id"]
        self.assertEqual(self.found(values), {"gm"})

    def test_q_covers_search_fields(self) -> None:
        """The interface name is searched, in the list as in the global search, and nothing else."""
        interface = self.rows["gm"].interface
        interface.label = "Panel 5"
        interface.save()
        self.assert_same_as_global_search(
            {"xe-0/0/1": {"gm"}, "GE-": {"edge"}, "Panel 5": set(), "Camera": set(), "Metro": set()}
        )


class TimingSourceFilterTest(FilterCases):
    """The filters of the list of sources."""

    model = TimingSource

    @classmethod
    def setUpTestData(cls) -> None:
        """Create the sources of two chains, one of them with a fallback."""
        cls.make_tags()
        cls.metro = cls.make_domain("Metro")
        cls.mobile = cls.make_domain("Mobile", "g8275-2")
        cls.chain = cls.make_chain(cls.metro, ("Roof", "Cellar", "Attic"), ("t-gm", "t-bc", "t-bc"))
        cls.other = cls.make_chain(cls.mobile, ("Mast", "Edge"), ("t-gm", "t-bc-p"), link_time_error_ns=None)
        first, second = cls.chain.sources[2, 1], cls.chain.sources[3, 1]
        cls.rows = {
            "first": first,
            "second": second,
            "fallback": cls.make_source(second.port, first.upstream, rank=2, link_time_error_ns=0),
            "other": cls.other.sources[2, 1],
        }
        first.tags.add(cls.red, cls.blue)
        second.tags.add(cls.blue)

    def test_each_filter(self) -> None:
        """Every filter finds the rows with its value, and several values find the rows with any of them."""
        first, second, other = (self.rows[label] for label in ("first", "second", "other"))
        cases: list[Case] = [
            ({"clock_id": second.clock.pk}, {"second", "fallback"}),
            ({"clock_id": [first.clock.pk, other.clock.pk]}, {"first", "other"}),
            ({"device_id": first.clock.device.pk}, {"first"}),
            ({"device": "Attic"}, {"second", "fallback"}),
            ({"device": "Roof"}, set()),
            ({"domain_id": self.mobile.pk}, {"other"}),
            ({"domain": "Metro"}, {"first", "second", "fallback"}),
            ({"port_id": second.port.pk}, {"second", "fallback"}),
            ({"port_id": first.upstream.pk}, set()),
            ({"upstream_id": first.upstream.pk}, {"first", "fallback"}),
            ({"upstream_id": [second.upstream.pk, other.upstream.pk]}, {"second", "other"}),
            ({"rank": 1}, {"first", "second", "other"}),
            ({"rank__gt": 1}, {"fallback"}),
            ({"link_time_error_ns": 10}, {"first", "second"}),
            ({"link_time_error_ns": 0}, {"fallback"}),
            ({"link_time_error_ns__empty": True}, {"other"}),
            ({"tag": "blue"}, {"first", "second"}),
            ({"tag": ["red", "blue"]}, {"first"}),
            ({"tag_id": self.red.pk}, {"first"}),
        ]
        self.assert_every_filter_has_a_case(cases)
        self.assert_cases(cases)
        self.assert_refused_value("rank", "first")

    def test_q(self) -> None:
        """The text search finds part of the receiving device's name, and a blank text finds every row."""
        self.assert_cases(
            [
                ({"q": "CELL"}, {"first"}),
                ({"q": "attic"}, {"second", "fallback"}),
                ({"q": "nothing"}, set()),
                ({"q": "  "}, {"first", "second", "fallback", "other"}),
            ]
        )

    def test_filter_form(self) -> None:
        """The filter form offers every foreign-key field, device, domain, tags and text."""
        first = self.rows["first"]
        values = {
            "q": "Cellar",
            "device_id": [first.clock.device.pk],
            "domain_id": [self.metro.pk],
            "clock_id": [first.clock.pk],
            "port_id": [first.port.pk],
            "upstream_id": [first.upstream.pk],
            "tag": ["red"],
        }
        self.assert_form(values, set(values) - {"q", "tag"})
        self.assertEqual(self.found(values), {"first"})

    def test_q_covers_search_fields(self) -> None:
        """The device name of the receiving clock is searched, not that of the upstream clock, and nothing else."""
        self.assert_same_as_global_search(
            {"cellar": {"first"}, "Edge": {"other"}, "Roof": set(), "Metro": set(), "down": set()}
        )


class AllFilterSetsTest(TimingObjectsMixin, TestCase):
    """What the filters of all four models have in common."""

    @staticmethod
    def filters_of(model: Any) -> dict[str, Any]:
        """Return the filters of the filter set of a model."""
        return getattr(filtersets, f"{model.__name__}FilterSet")({}, model.objects.all()).filters

    @staticmethod
    def form_fields_of(model: Any) -> dict[str, Any]:
        """Return the fields of the filter form of a model."""
        return getattr(forms, f"{model.__name__}FilterForm")().fields

    def test_description_and_comments_filters(self) -> None:
        """Domains and clocks are found by their description, their comments and their owner."""
        owner = Owner.objects.create(name="Team")
        fields = {"description": "Core ring", "comments": "Built in spring", "owner": owner}
        domain = self.make_domain("Domain", **fields)
        clock = self.make_clock(domain, "Roof", "t-gm", **fields)
        self.make_clock(self.make_domain("Other"), "Cellar", "t-bc", description="Core", comments="Built")
        user = self.make_user("reader", "netbox_timing.view_timingdomain", "netbox_timing.view_clocknode")
        self.client.force_login(user)
        for row in (domain, clock):
            name = row._meta.model_name
            for params in (
                {"description": "Core ring"},
                {"description__ic": "RING"},
                {"comments": "Built in spring"},
                {"comments__ic": "SPRING"},
                {"owner": "Team"},
                {"owner_id": owner.pk},
            ):
                with self.subTest(model=name, params=params):
                    self.assertIn(next(iter(params)), self.filters_of(type(row)))
                    page = self.client.get(reverse(f"plugins:netbox_timing:{name}_list"), params)
                    self.assertEqual([found.record for found in page.context["table"].rows], [row])
                    answer = self.client.get(reverse(f"plugins-api:netbox_timing-api:{name}-list"), params)
                    self.assertEqual([found["id"] for found in answer.json()["results"]], [row.pk])

    def test_every_choice_boolean_and_fk_field(self) -> None:
        """Filter set and filter form have every choice, boolean and foreign-key field, tags and a text search."""
        for model in MODELS:
            names = {"q", "tag"} | ({"domain_number"} if model is TimingDomain else set())
            for field in model._meta.concrete_fields:
                if isinstance(field, ForeignKey):
                    names.add(f"{field.name}_id")
                elif field.choices or isinstance(field, BooleanField):
                    names.add(field.name)
            with self.subTest(model=model.__name__, of="filter set"):
                self.assertEqual(names - set(self.filters_of(model)), set())
            with self.subTest(model=model.__name__, of="filter form"):
                self.assertEqual(names - set(self.form_fields_of(model)), set())

    def test_ports_and_sources_by_device_and_domain(self) -> None:
        """Ports and sources are filtered by device and domain, by ID and by name, in filter set and form."""
        for model in (TimingPort, TimingSource):
            with self.subTest(model=model.__name__, of="filter set"):
                self.assertLessEqual({"device_id", "device", "domain_id", "domain"}, set(self.filters_of(model)))
            with self.subTest(model=model.__name__, of="filter form"):
                self.assertLessEqual({"device_id", "domain_id"}, set(self.form_fields_of(model)))

    def test_every_model_has_search_index(self) -> None:
        """The global search knows all four models, with the fields the lists search."""
        fields: dict[Any, list[str]] = {
            TimingDomain: ["name", "description", "comments"],
            ClockNode: ["device__name", "holdover_spec", "description", "comments"],
            TimingPort: ["interface__name"],
            TimingSource: ["clock__device__name"],
        }
        for model, expected in fields.items():
            with self.subTest(model=model.__name__):
                index = registry["search"][model._meta.label_lower]
                self.assertIs(index.model, model)
                self.assertEqual(index.lookup_paths(), expected)

    def test_blank_text_filters_nothing(self) -> None:
        """The text search that all lists share keeps every row for a text of blanks."""
        rows = {self.make_domain("One").pk, self.make_domain("Two").pk}
        for text in ("", "  "):
            with self.subTest(text=text):
                found = filter_by_text(TimingDomain.objects.all(), TimingDomainIndex, text)
                self.assertEqual({row.pk for row in found}, rows)
