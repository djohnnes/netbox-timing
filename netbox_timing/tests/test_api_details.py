"""What the REST API says about its requests and answers, down to every key, and what its parts are made of."""

from types import SimpleNamespace
from typing import Any, ClassVar
from unittest import mock

from django.core.exceptions import ValidationError as InvalidValue
from django.test import SimpleTestCase, TestCase
from drf_spectacular.drainage import GENERATOR_STATS
from rest_framework.exceptions import ValidationError

from netbox_timing import filtersets
from netbox_timing.api import serializers, views
from netbox_timing.api.bulk import SaveOrderViewSetMixin
from netbox_timing.models import TimingPort, TimingSource
from netbox_timing.tests.rest import RestCase
from netbox_timing.tests.test_api import PluginSchema

PORT_STATE = {
    "device": "string",
    "interface": "string",
    "domain_number": "integer",
    "state": "master, slave, passive, other",
    "parent_device": "string optional",
    "parent_interface": "string optional",
}
# The keys of the actions' requests and answers. A name in brackets is a list; "or null" says that null is allowed, and
# "optional" that the key may be left out.
ACTION_SHAPES = {
    "TimingRow": {"id": "integer", "display": "string"},
    "TimingRankedRow": {"id": "integer", "display": "string", "rank": "integer"},
    "TimingClockRow": {"id": "integer", "display": "string"},
    "TimingActionFailure": {"id": "integer", "display": "string", "reason": "string"},
    "TimingRefusal": {"detail": "string", "failures": "[TimingActionFailure]"},
    "TimingActivationRequest": {"clocks": "[integer] optional"},
    "TimingActivated": {"activated": "[TimingRow]"},
    "TimingChangedRanks": {"changed": "[TimingRankedRow]"},
    "TimingBudget": {
        "state": "within, over, not_judged",
        "sum_ns": "integer or null",
        "remaining_ns": "integer or null",
        "over_by_ns": "integer or null",
        "missing_links": "integer",
        "reasons": "[string]",
    },
    "TimingTreeNode": {
        "id": "integer",
        "display": "string",
        "status": "planned, active, decommissioning",
        "budget": "TimingBudget or null",
        "upstream_hidden": "boolean",
        "children": "[TimingTreeNode]",
    },
    "TimingWarning": {
        "code": (
            "equal-grandmasters, unusual-quality, synce-missing, hop-without-ptp, "
            "quality-too-low, budget-exceeded, moved"
        ),
        "message": "string",
        "objects": "[TimingRow]",
    },
    "TimingTree": {
        "domain": "TimingRow",
        "tree": "[TimingTreeNode]",
        "warnings": "[TimingWarning]",
        "hidden_rows": "boolean",
    },
    "TimingFailureQuestionRequest": {"clock": "integer"},
    "TimingFailureEntry": {"id": "integer", "display": "string", "free_running": "boolean"},
    "TimingFallbackEntry": {"id": "integer", "display": "string", "free_running": "boolean", "rank": "integer"},
    "TimingFailure": {
        "clock": "TimingRow",
        "primary": "[TimingFailureEntry]",
        "fallback": "[TimingFallbackEntry]",
        "holdover": "[TimingFailureEntry]",
        "hidden_rows": "boolean",
    },
    "TimingPortStateRequest": PORT_STATE,
    "TimingPortState": PORT_STATE,
    "TimingDriftFallback": {"id": "integer", "display": "string", "rank": "integer"},
    "TimingDriftNotJudged": {"entry": "TimingPortState", "clock": "TimingRow", "reason": "string"},
    "TimingDrift": {
        "primary": "[TimingClockRow]",
        "fallback": "[TimingDriftFallback]",
        "not_in_plan": "[TimingClockRow]",
        "no_slave_port": "[TimingClockRow]",
        "no_entries": "[TimingClockRow]",
        "unknown_entries": "[TimingPortState]",
        "not_judged": "[TimingDriftNotJudged]",
        "ignored": "integer",
        "hidden_rows": "boolean",
    },
}
LEVELS = "eprtc, prtc, eprc, prc, ssu-a, ssu-b, esec, sec, dnu, prs, stu, st2, tnc, st3e, st3, smc, prov, dus"
ROLES = (
    "t-gm, t-bc, t-tsc, t-tc, t-bc-p, t-bc-a, t-tsc-p, t-tsc-a, packet-master, packet-slave, "
    "grandmaster, ordinary, boundary, transparent"
)
PROFILES = (
    "g8275-1, g8275-2, g8265-1, enterprise, ieee1588-e2e, ieee1588-p2p, ieee1588-ha, smpte-2059-2, "
    "ieee-c37-238, ieee-802-1as"
)
# The related rows and choices of a row that is written. An empty text is allowed where "empty" stands.
WRITTEN_SHAPES = {
    "TimingDomainRequest": {
        "tenant": "integer / BriefTimingTenantRequest or null optional",
        "profile": PROFILES,
        "transport": "ethernet, udp-ipv4, udp-ipv6",
        "delay_mechanism": "e2e, p2p",
        "synce_option": "option-1, option-2, empty or null optional",
    },
    "ClockNodeRequest": {
        "device": "integer / BriefTimingDeviceRequest",
        "domain": "integer / BriefTimingDomainRequest",
        "status": "planned, active, decommissioning optional",
        "role": ROLES,
        "primary_reference": "prtc-a, prtc-b, eprtc, gnss, other, empty or null optional",
        "performance_class": "A, B, C, D, empty or null optional",
    },
    "TimingPortRequest": {
        "clock": "integer / BriefClockNodeRequest",
        "interface": "integer / BriefTimingInterfaceRequest",
        "ip_address": "integer / BriefTimingIPAddressRequest or null optional",
        "multicast_address": "01-80-C2-00-00-0E, 01-1B-19-00-00-00, empty or null optional",
        "synce_ql_out": f"{LEVELS}, empty or null optional",
        "synce_ql_in_expected": f"{LEVELS}, empty or null optional",
    },
    "TimingSourceRequest": {
        "clock": "integer / BriefClockNodeRequest",
        "port": "integer / BriefTimingPortRequest",
        "upstream": "integer / BriefTimingPortRequest",
    },
}

# View set -> its filters, and the related rows that are read at once for the fields of an answer.
VIEW_SETS: dict[Any, tuple[type, dict[tuple[str, ...], tuple[str, ...]]]] = {
    views.TimingDomainViewSet: (filtersets.TimingDomainFilterSet, {}),
    views.ClockNodeViewSet: (
        filtersets.ClockNodeFilterSet,
        {("display", "device"): ("device__device_type__manufacturer",)},
    ),
    views.TimingPortViewSet: (
        filtersets.TimingPortFilterSet,
        {
            ("display", "clock"): ("clock__device__device_type__manufacturer",),
            ("interface",): ("interface__device__device_type__manufacturer",),
        },
    ),
    views.TimingSourceViewSet: (
        filtersets.TimingSourceFilterSet,
        {
            ("display", "clock"): ("clock__device__device_type__manufacturer",),
            ("port",): (
                "port__clock__device__device_type__manufacturer",
                "port__interface__device__device_type__manufacturer",
            ),
            ("upstream",): (
                "upstream__clock__device__device_type__manufacturer",
                "upstream__interface__device__device_type__manufacturer",
            ),
        },
    ),
}
VIEW, CHANGE = "%(app_label)s.view_%(model_name)s", "%(app_label)s.change_%(model_name)s"
# The fields of the brief form of a row.
BRIEF: dict[Any, tuple[str, ...]] = {
    serializers.TimingDomainSerializer: ("id", "url", "display", "name", "description"),
    serializers.ClockNodeSerializer: ("id", "url", "display", "device", "domain", "description"),
    serializers.TimingPortSerializer: ("id", "url", "display", "clock", "interface"),
    serializers.TimingSourceSerializer: ("id", "url", "display", "clock", "rank"),
}


def shape(schema: dict[str, Any]) -> str:
    """Return what a value may be, in the words of the tables above."""
    null = " or null" if schema.get("nullable") else ""
    if "$ref" in schema:
        text = schema["$ref"].rsplit("/", 1)[-1]
    elif "allOf" in schema:
        text = shape(schema["allOf"][0])
    elif "oneOf" in schema:
        text = " / ".join(shape(choice).removesuffix(" or null") for choice in schema["oneOf"])
    elif "enum" in schema:
        text = ", ".join(value or "empty" for value in schema["enum"] if value is not None)
    elif schema["type"] == "array":
        text = f"[{shape(schema['items'])}]"
    else:
        text = schema["type"]
    return text + null


class SchemaDetailTest(TestCase):
    """The schema names every key of the requests and answers with its kind of value."""

    maxDiff = None
    schema: ClassVar[dict[str, Any]]

    @classmethod
    def setUpTestData(cls) -> None:
        """Build the schema once."""
        with GENERATOR_STATS.silence():
            cls.schema = PluginSchema().get_schema(request=None, public=True)
        GENERATOR_STATS.reset()

    def shapes(self, name: str) -> dict[str, str]:
        """Return the keys of a component of the schema."""
        component = self.schema["components"]["schemas"][name]
        required = component.get("required", [])
        return {
            key: shape(value) + ("" if key in required else " optional")
            for key, value in component["properties"].items()
        }

    def test_actions(self) -> None:
        """Every request and answer of an action has exactly these keys."""
        for name, expected in ACTION_SHAPES.items():
            with self.subTest(component=name):
                self.assertEqual(self.shapes(name), expected)

    def test_written_rows(self) -> None:
        """A related row is given by its ID or its natural values, and a choice by one of its values."""
        for name, expected in WRITTEN_SHAPES.items():
            with self.subTest(component=name):
                shapes = self.shapes(name)
                self.assertEqual({key: shapes[key] for key in expected}, expected)

    def test_refusals(self) -> None:
        """Every action that can be refused says so with status 400; the tree has one answer only."""
        paths = self.schema["paths"]
        for path in (
            "domains/{id}/activate",
            "domains/{id}/failure",
            "domains/{id}/drift",
            "sources/{id}/make-primary",
        ):
            with self.subTest(path=path):
                answers = paths[f"/api/plugins/timing/{path}/"]["post"]["responses"]
                self.assertEqual(list(answers), ["200", "400"])
                self.assertEqual(answers["400"]["description"], "The action is refused; nothing changed.")
        self.assertEqual(list(paths["/api/plugins/timing/domains/{id}/tree/"]["get"]["responses"]), ["200"])

    def test_drift_takes_a_list(self) -> None:
        """The body of the drift check is a list of port states."""
        body = self.schema["paths"]["/api/plugins/timing/domains/{id}/drift/"]["post"]["requestBody"]
        self.assertEqual(shape(body["content"]["application/json"]["schema"]), "[TimingPortStateRequest]")


class ApiPartTest(SimpleTestCase):
    """What the view sets and serializers are made of."""

    def test_view_sets(self) -> None:
        """Each view set has its own filters and reads the rows that the display texts need."""
        for view_set, (filters, related) in VIEW_SETS.items():
            with self.subTest(view_set=view_set.__name__):
                self.assertIs(view_set.filterset_class, filters)
                self.assertEqual(view_set.field_prefetches, related)

    def test_permissions_of_the_actions(self) -> None:
        """An action that only answers needs the view permission; one that changes rows also needs that for changes."""
        self.assertEqual(views.PostNeedsView.perms_map["POST"], [VIEW])
        self.assertEqual(views.PostNeedsViewAndChange.perms_map["POST"], [VIEW, CHANGE])
        self.assertEqual(
            views.TimingDomainViewSet.action_permissions,
            dict.fromkeys(("activate", "failure", "drift"), views.PostNeedsView),
        )
        self.assertEqual(views.TimingSourceViewSet.action_permissions, {"make_primary": views.PostNeedsViewAndChange})

    def test_brief_fields(self) -> None:
        """The brief form of a row has these fields."""
        for serializer, fields in BRIEF.items():
            with self.subTest(serializer=serializer.__name__):
                self.assertEqual(serializer.Meta.brief_fields, fields)


class SentValueTest(RestCase):
    """How the REST API reads what a request sends."""

    def test_related_row_the_user_may_view(self) -> None:
        """A related row is found by its ID only when the user of the request may view it."""
        domain = self.make_domain("Metro")

        def read(**context: Any) -> Any:
            """Return the row that the ID names."""
            return serializers.TimingDomainSerializer(nested=True, context=context).run_validation(domain.pk)

        self.assertEqual(read(), domain)
        request = mock.Mock(user=self.limited)
        with self.assertRaises(InvalidValue):
            read(request=request)
        self.grant(self.limited, "netbox_timing.view_timingdomain")
        self.assertEqual(read(request=request), domain)

    def test_emptied_choice(self) -> None:
        """An empty text empties a choice, and stays an empty text in a field for text."""
        domain = self.make_domain("Metro", synce_option="option-1", description="North")
        self.ok("patch", self.detail_url(domain), {"synce_option": "", "description": ""})
        domain.refresh_from_db()
        self.assertEqual((domain.synce_option, domain.description), (None, ""))

    def test_list_in_place_of_an_object(self) -> None:
        """A list sent to the failure question is refused like an object without a clock."""
        url = self.detail_url(self.make_domain("Metro"), "failure")
        self.assertEqual(self.ok("post", url, [1], 400), self.ok("post", url, {}, 400))


class BulkUpdateTest(SimpleTestCase):
    """What the plugin adds to a bulk update."""

    class Update(SaveOrderViewSetMixin, SimpleNamespace):
        """The addition of the plugin without a view set."""

    def test_errors_in_the_order_of_the_request(self) -> None:
        """The errors stand in the order of the request, and those without a row stand last."""
        errors = [{}, {"id": 1}, {"id": 2}, {"id": 3}]

        class Stored:
            """Answers as NetBox does when it has refused three rows."""

            def perform_bulk_update(self, objects: Any, update_data: Any, partial: bool) -> Any:
                """Return the errors in the order in which the rows were tried."""
                return [], errors, 400

        class Answer(SaveOrderViewSetMixin, Stored):
            """The addition of the plugin before the part of NetBox."""

        _updated, found, status = Answer().perform_bulk_update([], {3: {}, 1: {}, 2: {}}, partial=True)
        self.assertEqual((found, status), ([{"id": 3}, {"id": 1}, {"id": 2}, {}], 400))

    def test_unreadable_value(self) -> None:
        """A value that cannot be read is left out, and the others are still taken."""
        upstream, row = TimingPort(pk=5), TimingSource(rank=2)
        for error in (ValidationError("No."), InvalidValue("No.")):
            with self.subTest(error=type(error).__module__):
                rank = mock.Mock(**{"to_internal_value.side_effect": error})
                port = mock.Mock(**{"to_internal_value.return_value": upstream})
                serializer = SimpleNamespace(fields={"rank": rank, "upstream": port})
                update = self.Update(get_serializer=lambda *_args, found=serializer, **_values: found)
                change = update._intended(row, {"rank": "x", "upstream": 5}, partial=True)
                self.assertIs(change.before, row)
                self.assertEqual((change.after.rank, change.after.upstream), (2, upstream))
