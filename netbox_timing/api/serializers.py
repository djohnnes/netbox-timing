"""REST API serializers of netbox-timing."""

from typing import Any

from dcim.api.serializers import DeviceSerializer, InterfaceSerializer
from drf_spectacular.helpers import lazy_serializer
from drf_spectacular.utils import extend_schema_field
from ipam.api.serializers import IPAddressSerializer
from netbox.api.fields import ChoiceField
from netbox.api.serializers import NetBoxModelSerializer, PrimaryModelSerializer
from rest_framework import serializers
from tenancy.api.serializers import TenantSerializer
from utilities.api import get_related_object_by_attrs

from ..analysis.tree import TreeNode
from ..choices import (
    BudgetStateChoices,
    ClockStatusChoices,
    DelayMechanismChoices,
    MulticastAddressChoices,
    PerformanceClassChoices,
    PortStateChoices,
    PrimaryReferenceChoices,
    ProfileChoices,
    QualityLevelChoices,
    RoleChoices,
    SynceOptionChoices,
    TransportChoices,
    WarningChoices,
)
from ..models import ClockNode, TimingDomain, TimingPort, TimingSource


class ViewableRowMixin:
    """Let a request name a related row only when its user may view it.

    NetBox accepts the ID of any row. The rules judge the row that is named, so their messages would
    tell something about a row the user may not view; such an ID is therefore refused with the
    message for an ID that does not exist.
    """

    def to_internal_value(self, data: Any) -> Any:
        """Return the row a nested value names, or the validated data of the serializer's own row."""
        if not self.resolves_existing_object:  # type: ignore[attr-defined]
            return super().to_internal_value(data)  # type: ignore[misc]
        rows = self.Meta.model.objects.all()  # type: ignore[attr-defined]
        if request := self.context.get("request"):  # type: ignore[attr-defined]
            rows = rows.restrict(request.user, "view")
        return get_related_object_by_attrs(rows, data)


class EmptyChoiceMixin:
    """Store null when a request clears an optional choice with an empty text.

    NetBox's own choice fields accept both. The forms and the CSV import store null as well, so a
    choice without a value has one stored form only.
    """

    def to_internal_value(self, data: Any) -> Any:
        """Return the validated data with null for every choice that is an empty text."""
        values = super().to_internal_value(data)  # type: ignore[misc]
        if not isinstance(values, dict):
            return values
        choices = {name for name, field in self.fields.items() if isinstance(field, ChoiceField)}  # type: ignore[attr-defined]
        return {name: None if name in choices and value == "" else value for name, value in values.items()}


class TimingTenantSerializer(ViewableRowMixin, TenantSerializer):
    """The tenant of a domain."""


class TimingDeviceSerializer(ViewableRowMixin, DeviceSerializer):
    """The device of a clock."""


class TimingInterfaceSerializer(ViewableRowMixin, InterfaceSerializer):
    """The interface of a port."""


class TimingIPAddressSerializer(ViewableRowMixin, IPAddressSerializer):
    """The IP address of a port."""


class TimingDomainSerializer(EmptyChoiceMixin, ViewableRowMixin, PrimaryModelSerializer):
    """Read and write a timing domain."""

    tenant = TimingTenantSerializer(nested=True, required=False, allow_null=True)
    profile = ChoiceField(choices=ProfileChoices)
    transport = ChoiceField(choices=TransportChoices)
    delay_mechanism = ChoiceField(choices=DelayMechanismChoices)
    synce_option = ChoiceField(choices=SynceOptionChoices, required=False, allow_blank=True, allow_null=True)

    class Meta:
        """All fields, and those of the brief form."""

        model = TimingDomain
        fields = (
            "id",
            "url",
            "display_url",
            "display",
            "name",
            "tenant",
            "profile",
            "domain_number",
            "transport",
            "delay_mechanism",
            "network_limit_ns",
            "dynamic_allowance_ns",
            "synce_option",
            "description",
            "comments",
            "owner",
            "tags",
            "custom_fields",
            "created",
            "last_updated",
        )
        brief_fields = ("id", "url", "display", "name", "description")


class ClockNodeSerializer(EmptyChoiceMixin, ViewableRowMixin, PrimaryModelSerializer):
    """Read and write a clock."""

    device = TimingDeviceSerializer(nested=True)
    domain = TimingDomainSerializer(nested=True)
    status = ChoiceField(choices=ClockStatusChoices, required=False)
    role = ChoiceField(choices=RoleChoices)
    primary_reference = ChoiceField(choices=PrimaryReferenceChoices, required=False, allow_blank=True, allow_null=True)
    performance_class = ChoiceField(choices=PerformanceClassChoices, required=False, allow_blank=True, allow_null=True)

    class Meta:
        """All fields, and those of the brief form."""

        model = ClockNode
        fields = (
            "id",
            "url",
            "display_url",
            "display",
            "device",
            "domain",
            "status",
            "role",
            "slave_only",
            "primary_reference",
            "clock_class",
            "clock_accuracy",
            "offset_scaled_log_variance",
            "priority1",
            "priority2",
            "local_priority",
            "performance_class",
            "holdover_spec",
            "description",
            "comments",
            "owner",
            "tags",
            "custom_fields",
            "created",
            "last_updated",
        )
        brief_fields = ("id", "url", "display", "device", "domain", "description")


class TimingPortSerializer(EmptyChoiceMixin, ViewableRowMixin, NetBoxModelSerializer):
    """Read and write a timing port."""

    clock = ClockNodeSerializer(nested=True)
    interface = TimingInterfaceSerializer(nested=True)
    ip_address = TimingIPAddressSerializer(nested=True, required=False, allow_null=True)
    multicast_address = ChoiceField(choices=MulticastAddressChoices, required=False, allow_blank=True, allow_null=True)
    synce_ql_out = ChoiceField(choices=QualityLevelChoices, required=False, allow_blank=True, allow_null=True)
    synce_ql_in_expected = ChoiceField(choices=QualityLevelChoices, required=False, allow_blank=True, allow_null=True)

    class Meta:
        """All fields, and those of the brief form."""

        model = TimingPort
        fields = (
            "id",
            "url",
            "display_url",
            "display",
            "clock",
            "interface",
            "master_only",
            "local_priority",
            "ip_address",
            "multicast_address",
            "log_announce_interval",
            "log_sync_interval",
            "log_min_delay_req_interval",
            "log_min_pdelay_req_interval",
            "delay_asymmetry_ns",
            "synce_enabled",
            "synce_ql_out",
            "synce_ql_in_expected",
            "tags",
            "custom_fields",
            "created",
            "last_updated",
        )
        brief_fields = ("id", "url", "display", "clock", "interface")


class TimingSourceSerializer(NetBoxModelSerializer):
    """Read and write a timing source."""

    clock = ClockNodeSerializer(nested=True)
    port = TimingPortSerializer(nested=True)
    upstream = TimingPortSerializer(nested=True)

    class Meta:
        """All fields, and those of the brief form."""

        model = TimingSource
        fields = (
            "id",
            "url",
            "display_url",
            "display",
            "clock",
            "rank",
            "port",
            "upstream",
            "link_time_error_ns",
            "tags",
            "custom_fields",
            "created",
            "last_updated",
        )
        brief_fields = ("id", "url", "display", "clock", "rank")


# --- The answers of the actions. They only write; what they read are the results of the actions and analyses. ---


class TimingRowSerializer(serializers.Serializer):
    """Name a row of the plugin by its ID and display text."""

    id = serializers.IntegerField(source="pk")
    display = serializers.CharField(source="__str__")


class TimingRankedRowSerializer(TimingRowSerializer):
    """Name a source and give its rank."""

    rank = serializers.IntegerField()


class TimingClockRowSerializer(serializers.Serializer):
    """Name the clock that an entry of a result is about."""

    id = serializers.IntegerField(source="clock.pk")
    display = serializers.CharField(source="clock.__str__")


class TimingActionFailureSerializer(serializers.Serializer):
    """Name a row that stands in the way of an action; the display text is empty for an unknown ID."""

    id = serializers.IntegerField()
    display = serializers.CharField(allow_blank=True)
    reason = serializers.CharField()


class TimingRefusalSerializer(serializers.Serializer):
    """Say why an action is refused, and which rows stand in its way."""

    detail = serializers.CharField()
    failures = TimingActionFailureSerializer(many=True)


class TimingActivationSerializer(serializers.Serializer):
    """Take the choice of planned clocks for Activate; without it all planned clocks of the domain are chosen."""

    clocks = serializers.ListField(child=serializers.IntegerField(), required=False)


class TimingActivatedSerializer(serializers.Serializer):
    """List the clocks that Activate has set to active."""

    activated = TimingRowSerializer(many=True)


class TimingChangedRanksSerializer(serializers.Serializer):
    """List the sources whose rank Make primary has changed."""

    changed = TimingRankedRowSerializer(many=True)


class TimingBudgetSerializer(serializers.Serializer):
    """Give the time-error budget of a clock."""

    state = serializers.ChoiceField(choices=BudgetStateChoices.values())
    sum_ns = serializers.IntegerField(allow_null=True)
    remaining_ns = serializers.IntegerField(allow_null=True)
    over_by_ns = serializers.IntegerField(allow_null=True)
    missing_links = serializers.IntegerField()
    reasons = serializers.ListField(child=serializers.CharField())


class TimingTreeNodeSerializer(TimingClockRowSerializer):
    """Give a clock of the timing tree with everything that stands under it."""

    status = serializers.ChoiceField(source="clock.status", choices=ClockStatusChoices.values())
    budget = TimingBudgetSerializer(allow_null=True)
    upstream_hidden = serializers.BooleanField()
    children = serializers.SerializerMethodField()

    @extend_schema_field(lazy_serializer("netbox_timing.api.serializers.TimingTreeNodeSerializer")(many=True))
    def get_children(self, node: TreeNode) -> list[dict[str, Any]]:
        """Return the list that ``to_representation`` fills with the clocks whose rank 1 upstream is this clock."""
        return []

    def to_representation(self, instance: TreeNode) -> dict[str, Any]:
        """Return a clock with everything that stands under it, however deep the tree is."""
        top = super().to_representation(instance)
        open_nodes = [(instance, top)]
        while open_nodes:
            node, given = open_nodes.pop()
            for child in node.children:
                below = super().to_representation(child)
                given["children"].append(below)
                open_nodes.append((child, below))
        return top


class TimingWarningSerializer(serializers.Serializer):
    """Give a warning about the plan with the rows it names."""

    code = serializers.ChoiceField(choices=WarningChoices.values())
    message = serializers.CharField()
    objects = TimingRowSerializer(many=True)


class TimingTreeSerializer(serializers.Serializer):
    """Give the timing tree of a domain with its budget results and warnings."""

    domain = TimingRowSerializer()
    tree = TimingTreeNodeSerializer(many=True)
    warnings = TimingWarningSerializer(many=True)
    hidden_rows = serializers.BooleanField()


class TimingFailureQuestionSerializer(serializers.Serializer):
    """Take the active clock that is assumed to fail."""

    clock = serializers.IntegerField()


class TimingFailureEntrySerializer(TimingClockRowSerializer):
    """Give a clock that is supplied or in holdover after the failure."""

    free_running = serializers.BooleanField()


class TimingFallbackEntrySerializer(TimingFailureEntrySerializer):
    """Give a clock that moves to a fallback, with the rank of that source."""

    rank = serializers.IntegerField()


class TimingFailureSerializer(serializers.Serializer):
    """Answer what the other active clocks do when a clock fails."""

    clock = TimingRowSerializer()
    primary = TimingFailureEntrySerializer(many=True)
    fallback = TimingFallbackEntrySerializer(many=True)
    holdover = TimingFailureEntrySerializer(many=True)
    hidden_rows = serializers.BooleanField()


class TimingPortStateSerializer(serializers.Serializer):
    """Give one PTP port as the network reports it; only a port in state ``slave`` has a parent."""

    device = serializers.CharField()
    interface = serializers.CharField()
    domain_number = serializers.IntegerField()
    state = serializers.ChoiceField(choices=PortStateChoices.values())
    parent_device = serializers.CharField(required=False)
    parent_interface = serializers.CharField(required=False)

    def to_representation(self, instance: Any) -> dict[str, Any]:
        """Return the entry with the keys it had in the request, so without the parent it does not have."""
        return {key: value for key, value in super().to_representation(instance).items() if value is not None}


class TimingDriftFallbackSerializer(TimingClockRowSerializer):
    """Give a clock that follows a fallback, with the rank of that source."""

    rank = serializers.IntegerField()


class TimingDriftNotJudgedSerializer(serializers.Serializer):
    """Give an entry for a port of a clock that the drift check does not judge, with the reason."""

    entry = TimingPortStateSerializer()
    clock = TimingRowSerializer()
    reason = serializers.CharField()


class TimingDriftSerializer(serializers.Serializer):
    """Give the groups into which the drift check puts the active clocks and the entries of the list."""

    primary = TimingClockRowSerializer(many=True)
    fallback = TimingDriftFallbackSerializer(many=True)
    not_in_plan = TimingClockRowSerializer(many=True)
    no_slave_port = TimingClockRowSerializer(many=True)
    no_entries = TimingClockRowSerializer(many=True)
    unknown_entries = TimingPortStateSerializer(many=True)
    not_judged = TimingDriftNotJudgedSerializer(many=True)
    ignored = serializers.IntegerField()
    hidden_rows = serializers.BooleanField()
