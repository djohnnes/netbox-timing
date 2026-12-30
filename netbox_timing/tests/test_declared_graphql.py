"""What the GraphQL API declares, and that no filter leads to related rows the user may not view."""

from inspect import get_annotations
from typing import Any

from django.db import connection
from django.db.models import Model
from django.test import SimpleTestCase
from django.test.utils import CaptureQueriesContext
from netbox.graphql.schema import schema

from netbox_timing import models
from netbox_timing.graphql import filters, types
from netbox_timing.tests import test_graphql

# Enumeration -> its names and the stored values they stand for.
ENUMS: dict[str, dict[str, str]] = {
    "TimingProfileEnum": {
        "PROFILE_G8275_1": "g8275-1",
        "PROFILE_G8275_2": "g8275-2",
        "PROFILE_G8265_1": "g8265-1",
        "PROFILE_ENTERPRISE": "enterprise",
        "PROFILE_IEEE1588_E2E": "ieee1588-e2e",
        "PROFILE_IEEE1588_P2P": "ieee1588-p2p",
        "PROFILE_IEEE1588_HA": "ieee1588-ha",
        "PROFILE_SMPTE_2059_2": "smpte-2059-2",
        "PROFILE_IEEE_C37_238": "ieee-c37-238",
        "PROFILE_IEEE_802_1AS": "ieee-802-1as",
    },
    "TimingTransportEnum": {
        "TRANSPORT_ETHERNET": "ethernet",
        "TRANSPORT_UDP_IPV4": "udp-ipv4",
        "TRANSPORT_UDP_IPV6": "udp-ipv6",
    },
    "TimingDelayMechanismEnum": {"MECHANISM_E2E": "e2e", "MECHANISM_P2P": "p2p"},
    "TimingSynceOptionEnum": {"OPTION_1": "option-1", "OPTION_2": "option-2"},
    "TimingClockStatusEnum": {
        "STATUS_PLANNED": "planned",
        "STATUS_ACTIVE": "active",
        "STATUS_DECOMMISSIONING": "decommissioning",
    },
    "TimingClockRoleEnum": {
        "ROLE_T_GM": "t-gm",
        "ROLE_T_BC": "t-bc",
        "ROLE_T_TSC": "t-tsc",
        "ROLE_T_TC": "t-tc",
        "ROLE_T_BC_P": "t-bc-p",
        "ROLE_T_BC_A": "t-bc-a",
        "ROLE_T_TSC_P": "t-tsc-p",
        "ROLE_T_TSC_A": "t-tsc-a",
        "ROLE_PACKET_MASTER": "packet-master",
        "ROLE_PACKET_SLAVE": "packet-slave",
        "ROLE_GRANDMASTER": "grandmaster",
        "ROLE_ORDINARY": "ordinary",
        "ROLE_BOUNDARY": "boundary",
        "ROLE_TRANSPARENT": "transparent",
    },
    "TimingPrimaryReferenceEnum": {
        "REFERENCE_PRTC_A": "prtc-a",
        "REFERENCE_PRTC_B": "prtc-b",
        "REFERENCE_EPRTC": "eprtc",
        "REFERENCE_GNSS": "gnss",
        "REFERENCE_OTHER": "other",
    },
    "TimingPerformanceClassEnum": {"CLASS_A": "A", "CLASS_B": "B", "CLASS_C": "C", "CLASS_D": "D"},
    "TimingMulticastAddressEnum": {
        "ADDRESS_01_80_C2_00_00_0E": "01-80-C2-00-00-0E",
        "ADDRESS_01_1B_19_00_00_00": "01-1B-19-00-00-00",
    },
    "TimingQualityLevelEnum": {
        "LEVEL_EPRTC": "eprtc",
        "LEVEL_PRTC": "prtc",
        "LEVEL_EPRC": "eprc",
        "LEVEL_PRC": "prc",
        "LEVEL_SSU_A": "ssu-a",
        "LEVEL_SSU_B": "ssu-b",
        "LEVEL_ESEC": "esec",
        "LEVEL_SEC": "sec",
        "LEVEL_DNU": "dnu",
        "LEVEL_PRS": "prs",
        "LEVEL_STU": "stu",
        "LEVEL_ST2": "st2",
        "LEVEL_TNC": "tnc",
        "LEVEL_ST3E": "st3e",
        "LEVEL_ST3": "st3",
        "LEVEL_SMC": "smc",
        "LEVEL_PROV": "prov",
        "LEVEL_DUS": "dus",
    },
}

# The filters of NetBox that the plugin declares again, so that they do not lead to hidden rows.
GUARDED_FILTERS = {"tags": "TagFilter", "journal_entries": "JournalEntryFilter"}
GUARDED_OWNER = {"owner": "OwnerFilter", "owner_id": "ID"}
# Model -> filter the plugin declares -> type of the value it takes.
FILTERS: dict[str, dict[str, str]] = {
    "TimingDomain": {
        **GUARDED_FILTERS,
        **GUARDED_OWNER,
        "name": "StrFilterLookup",
        "tenant": "TenantFilter",
        "tenant_id": "ID",
        "profile": "TimingProfileEnumBaseFilterLookup",
        "domain_number": "IntegerLookup",
        "transport": "TimingTransportEnumBaseFilterLookup",
        "delay_mechanism": "TimingDelayMechanismEnumBaseFilterLookup",
        "network_limit_ns": "IntegerLookup",
        "dynamic_allowance_ns": "IntegerLookup",
        "synce_option": "TimingSynceOptionEnumBaseFilterLookup",
        "clocks": "ClockNodeFilter",
    },
    "ClockNode": {
        **GUARDED_FILTERS,
        **GUARDED_OWNER,
        "device": "DeviceFilter",
        "device_id": "ID",
        "domain": "TimingDomainFilter",
        "domain_id": "ID",
        "status": "TimingClockStatusEnumBaseFilterLookup",
        "role": "TimingClockRoleEnumBaseFilterLookup",
        "slave_only": "BoolFilterLookup",
        "primary_reference": "TimingPrimaryReferenceEnumBaseFilterLookup",
        "clock_class": "IntegerLookup",
        "clock_accuracy": "IntegerLookup",
        "offset_scaled_log_variance": "IntegerLookup",
        "priority1": "IntegerLookup",
        "priority2": "IntegerLookup",
        "local_priority": "IntegerLookup",
        "performance_class": "TimingPerformanceClassEnumBaseFilterLookup",
        "holdover_spec": "StrFilterLookup",
        "ports": "TimingPortFilter",
        "sources": "TimingSourceFilter",
    },
    "TimingPort": {
        **GUARDED_FILTERS,
        "clock": "ClockNodeFilter",
        "clock_id": "ID",
        "interface": "InterfaceFilter",
        "interface_id": "ID",
        "master_only": "BoolFilterLookup",
        "local_priority": "IntegerLookup",
        "ip_address": "IPAddressFilter",
        "ip_address_id": "ID",
        "multicast_address": "TimingMulticastAddressEnumBaseFilterLookup",
        "log_announce_interval": "IntegerLookup",
        "log_sync_interval": "IntegerLookup",
        "log_min_delay_req_interval": "IntegerLookup",
        "log_min_pdelay_req_interval": "IntegerLookup",
        "delay_asymmetry_ns": "IntegerLookup",
        "synce_enabled": "BoolFilterLookup",
        "synce_ql_out": "TimingQualityLevelEnumBaseFilterLookup",
        "synce_ql_in_expected": "TimingQualityLevelEnumBaseFilterLookup",
        "sources": "TimingSourceFilter",
        "downstream_sources": "TimingSourceFilter",
    },
    "TimingSource": {
        **GUARDED_FILTERS,
        "clock": "ClockNodeFilter",
        "clock_id": "ID",
        "rank": "IntegerLookup",
        "port": "TimingPortFilter",
        "port_id": "ID",
        "upstream": "TimingPortFilter",
        "upstream_id": "ID",
        "link_time_error_ns": "IntegerLookup",
    },
}

# Model -> field that is the plugin's own -> its type; ``!`` marks a value that is never null.
FIELDS: dict[str, dict[str, str]] = {
    "TimingDomain": {
        "id": "ID!",
        "name": "String!",
        "tenant": "TenantType",
        "profile": "String!",
        "domain_number": "Int!",
        "transport": "String!",
        "delay_mechanism": "String!",
        "network_limit_ns": "Int",
        "dynamic_allowance_ns": "Int",
        "synce_option": "String",
        "clocks": "[ClockNodeType!]!",
    },
    "ClockNode": {
        "id": "ID!",
        "display": "String!",
        "device": "DeviceType",
        "domain": "TimingDomainType",
        "status": "String!",
        "role": "String!",
        "slave_only": "Boolean!",
        "primary_reference": "String",
        "clock_class": "Int",
        "clock_accuracy": "Int",
        "offset_scaled_log_variance": "Int",
        "priority1": "Int",
        "priority2": "Int",
        "local_priority": "Int",
        "performance_class": "String",
        "holdover_spec": "String!",
        "ports": "[TimingPortType!]!",
        "sources": "[TimingSourceType!]!",
    },
    "TimingPort": {
        "id": "ID!",
        "display": "String!",
        "clock": "ClockNodeType",
        "interface": "InterfaceType",
        "master_only": "Boolean!",
        "local_priority": "Int",
        "ip_address": "IPAddressType",
        "multicast_address": "String",
        "log_announce_interval": "Int",
        "log_sync_interval": "Int",
        "log_min_delay_req_interval": "Int",
        "log_min_pdelay_req_interval": "Int",
        "delay_asymmetry_ns": "Int",
        "synce_enabled": "Boolean!",
        "synce_ql_out": "String",
        "synce_ql_in_expected": "String",
        "sources": "[TimingSourceType!]!",
        "downstream_sources": "[TimingSourceType!]!",
    },
    "TimingSource": {
        "id": "ID!",
        "display": "String!",
        "clock": "ClockNodeType",
        "rank": "Int!",
        "port": "TimingPortType",
        "upstream": "TimingPortType",
        "link_time_error_ns": "Int",
    },
}
QUERIES = {
    "timing_domain": "TimingDomain",
    "clock_node": "ClockNode",
    "timing_port": "TimingPort",
    "timing_source": "TimingSource",
}


def names_from_netbox(*classes: type) -> set[str]:
    """Return the names that the classes inherit from classes outside the plugin."""
    names: set[str] = set()
    for base in {base for cls in classes for base in cls.__mro__ if not base.__module__.startswith("netbox_timing")}:
        names |= {*vars(base), *get_annotations(base)}
        if options := getattr(base, "_meta", None):
            names |= {field.name for field in options.get_fields()}
    return names


class DeclaredSchemaTest(SimpleTestCase):
    """The part of NetBox's GraphQL schema that comes from the plugin."""

    maxDiff = None

    types: Any = schema._schema.type_map

    def own_fields(self, name: str, expected: dict[str, str], *classes: type) -> dict[str, str]:
        """Return the fields of a type with their types, without those that only NetBox brings."""
        inherited = names_from_netbox(*classes) - set(expected)
        return {key: str(entry.type) for key, entry in self.types[name].fields.items() if key not in inherited}

    def test_enumerations(self) -> None:
        """Every name of an enumeration says what it names, and stands for the stored value."""
        for name, expected in ENUMS.items():
            with self.subTest(enumeration=name):
                values = {key: entry.value for key, entry in self.types[name].values.items()}
                self.assertEqual({key: getattr(value, "value", value) for key, value in values.items()}, expected)

    def test_filters(self) -> None:
        """Every model can be filtered by exactly these fields beside NetBox's own, and by combinations of them."""
        for model, expected in FILTERS.items():
            with self.subTest(model=model):
                found = self.own_fields(f"{model}Filter", expected, getattr(filters, f"{model}Filter"))
                combined = {**dict.fromkeys(("AND", "OR", "NOT"), f"{model}Filter"), "DISTINCT": "Boolean"}
                self.assertEqual(found, {**expected, **combined})

    def test_fields(self) -> None:
        """Every model shows just these fields beside NetBox's own; a related row may be null, as it can be hidden."""
        for model, expected in FIELDS.items():
            with self.subTest(model=model):
                classes = getattr(types, f"{model}Type"), getattr(models, model)
                found = self.own_fields(f"{model}Type", expected, *classes)
                self.assertEqual(found, expected)

    def test_queries(self) -> None:
        """Every model has a query for one row and one for a list that can be filtered and read in pages."""
        fields = self.types["Query"].fields
        for name, model in QUERIES.items():
            with self.subTest(query=name):
                one, many = fields[name], fields[f"{name}_list"]
                self.assertEqual(str(one.type), f"{model}Type!")
                self.assertEqual({key: str(entry.type) for key, entry in one.args.items()}, {"id": "ID!"})
                self.assertEqual(str(many.type), f"[{model}Type!]!")
                self.assertEqual(
                    {key: str(entry.type) for key, entry in many.args.items()},
                    {"filters": f"{model}Filter", "pagination": "OffsetPaginationInput"},
                )

    def test_related_lists(self) -> None:
        """A list of related rows can be filtered and read in pages, too."""
        for model, name, related in (
            ("TimingDomain", "clocks", "ClockNode"),
            ("ClockNode", "ports", "TimingPort"),
            ("ClockNode", "sources", "TimingSource"),
            ("TimingPort", "sources", "TimingSource"),
            ("TimingPort", "downstream_sources", "TimingSource"),
        ):
            with self.subTest(model=model, field=name):
                arguments = self.types[f"{model}Type"].fields[name].args
                self.assertEqual(
                    {key: str(entry.type) for key, entry in arguments.items()},
                    {"filters": f"{related}Filter", "pagination": "OffsetPaginationInput"},
                )


class RelatedFilterTest(test_graphql.GraphQLTestBase):
    """The filters by related rows, and the texts made of related rows, for the user who asks."""

    def finds(self, model: type[Model], filters: str, user: Any) -> list[int]:
        """Return the IDs of the rows of a model that a filter finds for a user."""
        name = next(query for query, label in QUERIES.items() if label == model.__name__)
        return [int(row["id"]) for row in self.data(f"{{ {name}_list(filters: {{{filters}}}) {{ id }} }}", user)]

    def test_a_filter_by_a_related_row_needs_the_permission_for_it(self) -> None:
        """A filter by a related row finds nothing until the user may view that row, by its fields and by its ID."""
        source, port = self.first, self.udp
        cases: tuple[tuple[Any, str, Any, str], ...] = (
            (self.core, "tenant", self.tenant, "tenancy.view_tenant"),
            (self.core, "owner", self.owner, "users.view_owner"),
            (self.core, "clocks", self.gm, "netbox_timing.view_clocknode"),
            (self.gm, "device", self.gm.device, "dcim.view_device"),
            (self.gm, "domain", self.core, "netbox_timing.view_timingdomain"),
            (self.gm, "owner", self.owner, "users.view_owner"),
            (self.gm, "ports", self.gm1, "netbox_timing.view_timingport"),
            (self.bc, "sources", source, "netbox_timing.view_timingsource"),
            (port, "clock", self.gm2, "netbox_timing.view_clocknode"),
            (port, "interface", port.interface, "dcim.view_interface"),
            (port, "ip_address", self.address, "ipam.view_ipaddress"),
            (self.bc1, "sources", source, "netbox_timing.view_timingsource"),
            (self.gm1, "downstream_sources", source, "netbox_timing.view_timingsource"),
            (source, "clock", self.bc, "netbox_timing.view_clocknode"),
            (source, "port", self.bc1, "netbox_timing.view_timingport"),
            (source, "upstream", self.gm1, "netbox_timing.view_timingport"),
            *((row, "tags", self.tag, "extras.view_tag") for row in (self.core, self.gm, self.gm1, source)),
            *(
                (row, "journal_entries", row.journal_entries.get(), "extras.view_journalentry")
                for row in (self.core, self.gm, self.gm1, source)
            ),
        )
        for number, (row, relation, related, permission) in enumerate(cases):
            model = type(row)
            user = self.make_user(f"user {number}", f"netbox_timing.view_{model._meta.model_name}")
            queries = [f"{relation}: {{id: {{exact: {related.pk}}}}}"]
            if f"{relation}_id" in FILTERS[model.__name__]:
                queries.append(f"{relation}_id: {related.pk}")
            with self.subTest(model=model.__name__, relation=relation):
                for query in queries:
                    self.assertEqual(self.finds(model, query, user), [])
                self.grant(user, permission)
                for query in queries:
                    self.assertIn(row.pk, self.finds(model, query, user))
                    # The other rows that are found lead to the same related row.
                    others = model._default_manager.filter(**{relation: related}).values_list("pk", flat=True)
                    self.assertCountEqual(self.finds(model, query, user), others)

    def test_texts_alone_are_read_at_once(self) -> None:
        """A list that asks for the texts only takes as many queries for all rows as for a few."""
        for number, clock in enumerate((self.gm, self.bc, self.oc, self.gm2)):
            if number % 2:
                self.make_chassis(f"Stack {number}", clock.device)
            clock.device.name = None
            clock.device.save()
        user = self.make_user("counter", *test_graphql.VIEW_ALL)
        for name, few in (
            ("clock_node", [self.gm, self.bc]),
            ("timing_port", [self.gm1, self.bc1]),
            ("timing_source", [self.first]),
        ):
            with self.subTest(query=name):
                every = {str(row.pk): str(row) for row in type(few[0])._default_manager.all()}
                ids = ", ".join(str(row.pk) for row in few)
                # The first query fills caches such as the one of the content types.
                self.data(f"{{ {name}_list {{ id display }} }}", user)
                counts = []
                for arguments, size in ((f"(filters: {{id: {{in_list: [{ids}]}}}})", len(few)), ("", len(every))):
                    with CaptureQueriesContext(connection) as queries:
                        rows = self.data(f"{{ {name}_list{arguments} {{ id display }} }}", user)
                    counts.append(len(queries))
                    # The list itself reads what the texts need; the rows are not asked for a second time.
                    own = f'SELECT "{few[0]._meta.db_table}".'
                    self.assertEqual(len([query for query in queries if query["sql"].startswith(own)]), 1)
                    self.assertEqual(len(rows), size)
                    self.assertEqual({row["id"]: row["display"] for row in rows}.items() - every.items(), set())
                self.assertEqual(counts[0], counts[1])
