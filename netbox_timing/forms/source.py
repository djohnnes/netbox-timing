"""Forms of the timing source: add and edit, CSV import, bulk edit and filter."""

from typing import Any

from dcim.models import Device
from django import forms
from django.utils.translation import gettext_lazy as _
from netbox.forms import NetBoxModelBulkEditForm, NetBoxModelFilterSetForm, NetBoxModelForm
from utilities.forms.fields import DynamicModelChoiceField, DynamicModelMultipleChoiceField, TagFilterField
from utilities.forms.rendering import FieldSet

from ..collisions import RefuseCollisionFormMixin
from ..lookup import find_clock, find_port
from ..models import ClockNode, TimingDomain, TimingPort, TimingSource
from .clock_row import ClockRowImportForm
from .fields import CSVNameField, ReloadingAPISelect, model_help
from .port import chosen_clock, empty_what_is_not_offered, offer_stored_clock

_INT32_MAX = 2**31 - 1


class TimingSourceForm(RefuseCollisionFormMixin, NetBoxModelForm):
    """Add and edit one timing source.

    The form is loaded again when the clock changes. It then lists the ports of the clock as receiving
    ports, and the ports of the other clocks of its domain as upstream ports. A port chosen before that
    is not among them is emptied; the edit form shows the stored one again. The clock of a stored source
    cannot change, so the edit form offers no other.
    """

    # The form only names the rows that are chosen; their usual order would join up to seven tables to find them.
    clock = DynamicModelChoiceField(
        label=_("Clock"),
        queryset=ClockNode.objects.order_by("pk"),
        widget=ReloadingAPISelect,
        selector=True,
        help_text=model_help(TimingSource, "clock"),
    )
    port = DynamicModelChoiceField(
        label=_("Receiving port"),
        queryset=TimingPort.objects.order_by("pk"),
        help_text=model_help(TimingSource, "port"),
    )
    upstream = DynamicModelChoiceField(
        label=_("Upstream port"),
        queryset=TimingPort.objects.order_by("pk"),
        help_text=model_help(TimingSource, "upstream"),
    )

    fieldsets = (FieldSet("clock", "rank", "port", "upstream", "link_time_error_ns", "tags", name=_("Timing source")),)

    class Meta:
        """The fields the user can write."""

        model = TimingSource
        fields = (
            "clock",
            "rank",
            "port",
            "upstream",
            "link_time_error_ns",
            "tags",
        )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """List the ports that can belong to the chosen clock."""
        super().__init__(*args, **kwargs)
        if clock := chosen_clock(self):
            self.fields["port"].widget.add_query_param("clock_id", clock.pk)
            self.fields["upstream"].widget.add_query_params({"domain_id": clock.domain_id, "clock_id__n": clock.pk})
            ports = TimingPort.objects.order_by()
            others = ports.filter(clock__domain=clock.domain_id).exclude(clock=clock)
            empty_what_is_not_offered(self, port=ports.filter(clock=clock), upstream=others)
        if self.instance.pk is not None:
            offer_stored_clock(self)


class TimingSourceImportForm(ClockRowImportForm):
    """Read one row of a CSV file as a timing source."""

    interface = CSVNameField(
        label=_("Interface"),
        queryset=TimingPort.objects.all(),
        help_text=_("Name of the interface of the receiving port"),
        error_messages={"not_found": _("The clock has no port on an interface named %(value)s.")},
    )
    upstream_device = CSVNameField(
        label=_("Upstream device"),
        queryset=ClockNode.objects.all(),
        help_text=_(
            "Name of the device that has the upstream clock; the name has to fit exactly one clock of the domain"
        ),
        error_messages={
            "required": _(
                "Enter the name of the upstream device. A device without a name cannot be named in a CSV file."
            ),
            "not_found": _("The domain has no clock on a device named %(value)s."),
        },
    )
    upstream_interface = CSVNameField(
        label=_("Upstream interface"),
        queryset=TimingPort.objects.all(),
        help_text=_("Name of the interface of the upstream port"),
        error_messages={"not_found": _("The upstream clock has no port on an interface named %(value)s.")},
    )

    class Meta:
        """The columns that are read without further help; clock and ports are found by ``clean()``."""

        model = TimingSource
        fields = (
            "rank",
            "link_time_error_ns",
            "tags",
        )

    field_order = (
        "domain",
        "device",
        "rank",
        "interface",
        "upstream_device",
        "upstream_interface",
        "link_time_error_ns",
        "tags",
    )

    columns = {"clock": "device", "port": "interface", "upstream": "upstream_interface"}

    def clean(self) -> dict[str, Any]:
        """Find the clock and then the two ports by their names."""
        super().clean()
        clock = self.resolve_clock()
        if clock is not None:
            self.instance.clock = clock
            if port := self.resolve("interface", lambda name, ports: find_port(clock, name, ports)):
                self.instance.port = port
            self._resolve_upstream(clock)
        return self.cleaned_data

    def _resolve_upstream(self, clock: ClockNode) -> None:
        """Find the upstream port on a clock of the same domain.

        A row that updates an existing one may leave out both columns, or ``upstream_device`` alone.
        """
        stored = self.instance.upstream.clock if self.instance.pk else None
        upstream = stored
        if "upstream_device" in self.fields:
            upstream = self.resolve("upstream_device", lambda name, clocks: find_clock(clock.domain, name, clocks))
        if upstream is None:
            return
        if "upstream_interface" in self.fields:
            if port := self.resolve("upstream_interface", lambda name, ports: find_port(upstream, name, ports)):
                self.instance.upstream = port
        elif upstream != stored:
            self.add_error(
                "upstream_device", _("Another device can be given only together with the column upstream_interface.")
            )


class TimingSourceBulkEditForm(NetBoxModelBulkEditForm):
    """Change several timing sources at once."""

    model = TimingSource

    rank = forms.IntegerField(label=_("Rank"), min_value=1, max_value=_INT32_MAX, required=False)
    link_time_error_ns = forms.IntegerField(
        label=_("Link time error (ns)"), min_value=0, max_value=_INT32_MAX, required=False
    )

    fieldsets = (FieldSet("rank", "link_time_error_ns", name=_("Timing source")),)
    nullable_fields = ("link_time_error_ns",)


class TimingSourceFilterForm(NetBoxModelFilterSetForm):
    """Filter the list of timing sources."""

    model = TimingSource

    domain_id = DynamicModelMultipleChoiceField(label=_("Domain"), queryset=TimingDomain.objects.all(), required=False)
    device_id = DynamicModelMultipleChoiceField(label=_("Device"), queryset=Device.objects.all(), required=False)
    clock_id = DynamicModelMultipleChoiceField(
        label=_("Clock"),
        queryset=ClockNode.objects.all(),
        required=False,
        query_params={"domain_id": "$domain_id", "device_id": "$device_id"},
    )
    port_id = DynamicModelMultipleChoiceField(
        label=_("Receiving port"),
        queryset=TimingPort.objects.all(),
        required=False,
        query_params={"clock_id": "$clock_id"},
    )
    upstream_id = DynamicModelMultipleChoiceField(
        label=_("Upstream port"),
        queryset=TimingPort.objects.all(),
        required=False,
        query_params={"domain_id": "$domain_id"},
    )
    tag = TagFilterField(model)

    fieldsets = (
        FieldSet("q", "filter_id", "tag"),
        FieldSet("domain_id", "device_id", "clock_id", "port_id", "upstream_id", name=_("Timing source")),
    )
    selector_fields = ("filter_id", "q", "domain_id", "device_id")
