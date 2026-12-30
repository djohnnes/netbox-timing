"""The panels on the detail pages of netbox-timing."""

from collections.abc import Mapping
from typing import Any

from django.db.models import Model
from django.utils.html import format_html
from django.utils.safestring import SafeString
from django.utils.translation import gettext_lazy as _
from netbox.ui import attrs, panels

NANOSECONDS = "{} ns"
NOT_VISIBLE = _("Not visible to you")


class VisibleObjectAttr(attrs.RelatedObjectAttr):
    """A related row that is named only to a user who may view it."""

    def render(self, obj: Model, context: Mapping[str, Any]) -> str | SafeString:
        """Return the link to the related row, or a text that says that it is hidden."""
        value = self.get_value(obj)
        if value is None:
            return super().render(obj, context)
        if not type(value).objects.restrict(context["perms"].user, "view").filter(pk=value.pk).exists():
            return format_html('<span class="text-secondary">{}</span>', NOT_VISIBLE)
        return super().render(obj, context)


# Beyond these the count per second or the seconds are too long a number to help anybody.
_EXPLAINED_INTERVALS = range(-16, 17)


class IntervalAttr(attrs.TextAttr):
    """A message interval: the stored logarithm, followed by what it means."""

    def __init__(self, *args: Any, minimum: bool = False, **kwargs: Any) -> None:
        """Take whether the value is the shortest interval allowed, and so the highest rate."""
        super().__init__(*args, **kwargs)
        self.minimum = minimum

    def get_value(self, obj: Model) -> str | None:
        """Return for example ``-3 (8 per second)`` or ``1 (every 2 s)``, or None without a value.

        A minimum interval gives ``-3 (at most 8 per second)`` or ``1 (at most one every 2 s)``.
        """
        value = super().get_value(obj)
        if value is None or value not in _EXPLAINED_INTERVALS:
            return value
        if self.minimum:
            if value > 0:
                return _("%(value)d (at most one every %(seconds)d s)") % {"value": value, "seconds": 2**value}
            return _("%(value)d (at most %(count)d per second)") % {"value": value, "count": 2**-value}
        if value > 0:
            return _("%(value)d (every %(seconds)d s)") % {"value": value, "seconds": 2**value}
        return _("%(value)d (%(count)d per second)") % {"value": value, "count": 2**-value}


class TimingDomainPanel(panels.ObjectAttributesPanel):
    """What a domain is and which profile it follows."""

    name = attrs.TextAttr("name", label=_("Name"))
    tenant = VisibleObjectAttr("tenant", label=_("Tenant"), linkify=True)
    profile = attrs.ChoiceAttr("profile", label=_("Profile"))
    domain_number = attrs.NumericAttr("domain_number", label=_("Domain number"))
    transport = attrs.ChoiceAttr("transport", label=_("Transport"))
    delay_mechanism = attrs.ChoiceAttr("delay_mechanism", label=_("Delay mechanism"))
    synce_option = attrs.ChoiceAttr("synce_option", label=_("SyncE option"))
    description = attrs.TextAttr("description", label=_("Description"))


class BudgetLimitsPanel(panels.ObjectAttributesPanel):
    """The two limits of the time-error budget of a domain."""

    title = _("Time-error budget")
    network_limit_ns = attrs.TextAttr("network_limit_ns", label=_("Network limit"), format_string=NANOSECONDS)
    dynamic_allowance_ns = attrs.TextAttr(
        "dynamic_allowance_ns", label=_("Dynamic allowance"), format_string=NANOSECONDS
    )


class ClockNodePanel(panels.ObjectAttributesPanel):
    """What a clock is and what it does in its domain."""

    device = attrs.RelatedObjectAttr("device", label=_("Device"), linkify=True)
    domain = attrs.RelatedObjectAttr("domain", label=_("Domain"), linkify=True)
    status = attrs.ChoiceAttr("status", label=_("Status"))
    role = attrs.ChoiceAttr("role", label=_("Role"))
    slave_only = attrs.BooleanAttr("slave_only", label=_("Slave only"))
    primary_reference = attrs.ChoiceAttr("primary_reference", label=_("Primary reference"))
    performance_class = attrs.ChoiceAttr("performance_class", label=_("Performance class"))
    holdover_spec = attrs.TextAttr("holdover_spec", label=_("Holdover specification"))
    description = attrs.TextAttr("description", label=_("Description"))


class ClockAttributesPanel(panels.ObjectAttributesPanel):
    """The PTP attributes planned for normal operation."""

    title = _("PTP attributes")
    clock_class = attrs.NumericAttr("clock_class", label=_("Clock class"))
    clock_accuracy = attrs.TextAttr("clock_accuracy_hex", label=_("Clock accuracy"), style="font-monospace")
    offset_scaled_log_variance = attrs.TextAttr(
        "offset_scaled_log_variance_hex", label=_("Offset scaled log variance"), style="font-monospace"
    )
    priority1 = attrs.NumericAttr("priority1", label=_("Priority 1"))
    priority2 = attrs.NumericAttr("priority2", label=_("Priority 2"))
    local_priority = attrs.NumericAttr("local_priority", label=_("Local priority"))


class TimingPortPanel(panels.ObjectAttributesPanel):
    """Where a port is and how it takes part in PTP."""

    clock = attrs.RelatedObjectAttr("clock", label=_("Clock"), linkify=True)
    interface = attrs.RelatedObjectAttr("interface", label=_("Interface"), linkify=True)
    master_only = attrs.BooleanAttr("master_only", label=_("Master only"))
    local_priority = attrs.NumericAttr("local_priority", label=_("Local priority"))
    ip_address = VisibleObjectAttr("ip_address", label=_("IP address"), linkify=True)
    multicast_address = attrs.ChoiceAttr("multicast_address", label=_("Multicast address"))
    delay_asymmetry_ns = attrs.TextAttr("delay_asymmetry_ns", label=_("Delay asymmetry"), format_string=NANOSECONDS)


class IntervalsPanel(panels.ObjectAttributesPanel):
    """The message intervals of a port."""

    title = _("Message intervals (base-2 logarithm of seconds)")
    log_announce_interval = IntervalAttr("log_announce_interval", label=_("Announce"))
    log_sync_interval = IntervalAttr("log_sync_interval", label=_("Sync"))
    log_min_delay_req_interval = IntervalAttr(
        "log_min_delay_req_interval", label=_("Minimum delay request"), minimum=True
    )
    log_min_pdelay_req_interval = IntervalAttr(
        "log_min_pdelay_req_interval", label=_("Minimum peer delay request"), minimum=True
    )


class SyncePanel(panels.ObjectAttributesPanel):
    """How a port takes part in Synchronous Ethernet."""

    title = _("Synchronous Ethernet")
    synce_enabled = attrs.BooleanAttr("synce_enabled", label=_("SyncE enabled"))
    synce_ql_out = attrs.ChoiceAttr("synce_ql_out", label=_("Quality level sent"))
    synce_ql_in_expected = attrs.ChoiceAttr("synce_ql_in_expected", label=_("Quality level expected"))


class TimingSourcePanel(panels.ObjectAttributesPanel):
    """From where a clock takes time at this rank."""

    clock = attrs.RelatedObjectAttr("clock", label=_("Clock"), linkify=True)
    rank = attrs.NumericAttr("rank", label=_("Rank"))
    port = VisibleObjectAttr("port", label=_("Receiving port"), linkify=True)
    upstream = VisibleObjectAttr("upstream", label=_("Upstream port"), linkify=True)
    link_time_error_ns = attrs.TextAttr("link_time_error_ns", label=_("Link time error"), format_string=NANOSECONDS)
