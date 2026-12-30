"""Forms of the timing port: add and edit, CSV import, bulk edit and filter."""

from collections.abc import Collection, Mapping
from typing import Any

from dcim.models import Device, Interface
from django import forms
from django.db.models import Q, QuerySet
from django.utils.translation import gettext_lazy as _
from ipam.models import IPAddress
from netbox.forms import NetBoxModelBulkEditForm, NetBoxModelFilterSetForm, NetBoxModelForm
from utilities.forms.fields import (
    CSVChoiceField,
    DynamicModelChoiceField,
    DynamicModelMultipleChoiceField,
    TagFilterField,
)
from utilities.forms.rendering import FieldSet
from utilities.forms.widgets import BulkEditNullBooleanSelect

from ..choices import MulticastAddressChoices, QualityLevelChoices
from ..collisions import RefuseCollisionFormMixin
from ..lookup import chassis_devices, find_interface
from ..models import ClockNode, TimingDomain, TimingPort
from ..profiles import OFFERED_MASTER_ONLY, QUALITY_LEVELS, TRANSPORT_IP_VERSIONS
from ..rules.port import is_in_use
from .clock_row import ClockRowImportForm
from .fields import (
    YES_OR_NO,
    CSVAddressField,
    CSVBooleanField,
    CSVNameField,
    ReloadingAPISelect,
    model_help,
    with_empty_choice,
)

NO_QUALITY_LEVELS = _("No level can be chosen, because the domain of the clock has no SyncE option.")
CLOCK_OF_NEW_PORT = _("The clock that speaks PTP on the interface")
_INTERVAL_BOUNDS = {"min_value": -128, "max_value": 127}


def chosen_clock(form: forms.ModelForm) -> ClockNode | None:
    """Return the clock a port or source form holds at the moment, sent or initial, or None."""
    chosen = form.data.get(form.add_prefix("clock")) if form.is_bound else form.initial.get("clock")
    if isinstance(chosen, ClockNode):
        return chosen
    if not str(chosen).isdecimal():
        return None
    return ClockNode.objects.select_related("device", "domain").filter(pk=int(str(chosen))).order_by("pk").first()


def gives_master_only(values: Mapping[str, Any]) -> bool:
    """Return True when the values answer ``master_only`` with yes or no; any other text counts as no answer."""
    return str(values.get("master_only")) in {"True", "False"}


def chosen_number(form: forms.ModelForm, name: str) -> str:
    """Return the number of the row that a field shows at first, given as row or as number, or a text without digits."""
    chosen = form.initial.get(name)
    return str(getattr(chosen, "pk", chosen))


def empty_what_is_not_offered(form: forms.ModelForm, **offered: QuerySet[Any]) -> None:
    """Take back the choices of a form that its clock does not offer, for example those made before the clock changed.

    ``offered`` names each field with the rows it offers. An edit form then shows the stored row again, also when the
    clock does not offer that one: the rules then refuse it with the reason, and it is not lost without notice. Without
    a stored row the field is emptied. A form that was sent shows what was sent and is not concerned.
    """
    for name, rows in offered.items():
        number = chosen_number(form, name)
        stored = getattr(form.instance, f"{name}_id")
        if not number.isdecimal() or int(number) == stored or rows.filter(pk=int(number)).exists():
            continue
        if stored is None:
            del form.initial[name]
        else:
            form.initial[name] = stored


def offer_stored_clock(form: forms.ModelForm) -> None:
    """Offer only the stored clock of a port or source, for a row whose clock cannot change.

    The rules refuse another clock all the same, whichever way it is sent.
    """
    widget = form.fields["clock"].widget
    widget.add_query_param("id", form.instance.clock_id)
    # Without this attribute NetBox leaves out the button that opens the search window.
    widget.attrs.pop("selector", None)


class TimingPortForm(RefuseCollisionFormMixin, NetBoxModelForm):
    """Add and edit one timing port.

    The form is loaded again when the clock changes. When a port is added it then offers the value
    of ``master_only`` that suits the role of the clock, or none where the user has to choose. A value
    that was handed over together with the clock, for example by a copied port, stays instead. An
    interface or IP address of another device that was chosen before is taken back. The quality levels
    are those of the SyncE option of the clock's domain. Without that option there are none.
    While a source uses a stored port, the form offers no other clock.
    """

    # The form only names the rows that are chosen; their usual order would join up to seven tables to find them.
    clock = DynamicModelChoiceField(
        label=_("Clock"),
        queryset=ClockNode.objects.order_by("pk"),
        widget=ReloadingAPISelect,
        selector=True,
        help_text=model_help(TimingPort, "clock"),
    )
    interface = DynamicModelChoiceField(
        label=_("Interface"),
        queryset=Interface.objects.order_by("pk"),
        context={"parent": "device"},
        help_text=model_help(TimingPort, "interface"),
    )
    master_only = forms.TypedChoiceField(
        label=_("Master only"),
        choices=YES_OR_NO,
        coerce=lambda value: value == "True",
        empty_value=None,
        help_text=model_help(TimingPort, "master_only"),
    )
    ip_address = DynamicModelChoiceField(
        label=_("IP address"),
        queryset=IPAddress.objects.all(),
        required=False,
        help_text=model_help(TimingPort, "ip_address"),
    )

    fieldsets = (
        FieldSet("clock", "interface", "master_only", "local_priority", "tags", name=_("Timing port")),
        FieldSet("ip_address", "multicast_address", name=_("Addressing")),
        FieldSet(
            "log_announce_interval",
            "log_sync_interval",
            "log_min_delay_req_interval",
            "log_min_pdelay_req_interval",
            "delay_asymmetry_ns",
            name=_("Messages and delay"),
        ),
        FieldSet("synce_enabled", "synce_ql_out", "synce_ql_in_expected", name=_("SyncE")),
    )

    class Meta:
        """The fields the user can write."""

        model = TimingPort
        fields = (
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
        )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Offer what suits the chosen clock; a ``master_only`` that is stored or handed over stays."""
        super().__init__(*args, **kwargs)
        clock = chosen_clock(self)
        if not self.is_bound and self.instance.pk is None and not gives_master_only(self.initial):
            self.initial["master_only"] = OFFERED_MASTER_ONLY.get(clock.role) if clock else None
        if clock:
            devices = list(chassis_devices(clock.device).values_list("pk", flat=True))
            self.fields["interface"].widget.add_query_params({"device_id": devices})
            self.fields["ip_address"].widget.add_query_params({"device_id": devices})
            interfaces = Interface.objects.order_by().filter(device__in=devices)
            empty_what_is_not_offered(self, interface=interfaces)
            fitting = Q(interface__device__in=devices)
            if family := TRANSPORT_IP_VERSIONS.get(clock.domain.transport):
                self.fields["ip_address"].widget.add_query_param("family", family)
                fitting &= Q(address__family=family)
            stored = self.instance.interface_id
            if stored is not None and chosen_number(self, "interface") == str(stored):
                fitting |= Q(interface=stored)
            addresses = IPAddress.objects.order_by().filter(fitting)
            empty_what_is_not_offered(self, ip_address=addresses)
            self.offer_quality_levels(QUALITY_LEVELS.get(clock.domain.synce_option, ()))
            if not clock.domain.synce_option:
                for name in ("synce_ql_out", "synce_ql_in_expected"):
                    self.fields[name].help_text = NO_QUALITY_LEVELS
        if self.instance.pk is None:
            self.fields["clock"].help_text = CLOCK_OF_NEW_PORT
        elif is_in_use(self.instance):
            offer_stored_clock(self)

    def offer_quality_levels(self, levels: Collection[str]) -> None:
        """Offer only these quality levels, and with them the stored one and the one that was sent.

        A stored level of another option is so not lost without notice, and a sent one is refused by
        the rule about quality levels, which says why.
        """
        for name in ("synce_ql_out", "synce_ql_in_expected"):
            kept = {*levels, getattr(self.instance, name)}
            if self.is_bound:
                kept.add(self.data.get(self.add_prefix(name)))
            self.fields[name].choices = [
                choice for choice in self.fields[name].choices if not choice[0] or choice[0] in kept
            ]


class TimingPortImportForm(ClockRowImportForm):
    """Read one row of a CSV file as a timing port."""

    interface = CSVNameField(
        label=_("Interface"),
        queryset=Interface.objects.all(),
        help_text=_("Name of the interface, on the device or else on another member of its virtual chassis"),
        error_messages={
            "not_found": _("Neither the device nor its virtual chassis has an interface named %(value)s."),
        },
    )
    master_only = CSVBooleanField(
        label=_("Master only"),
        help_text=_("true when the port only sends time, false when it may also receive it"),
    )
    ip_address = CSVAddressField(
        label=_("IP address"),
        required=False,
        help_text=_("Address with its prefix length, for example 10.0.0.1/32"),
    )
    multicast_address = CSVChoiceField(
        label=_("Multicast address"),
        choices=MulticastAddressChoices,
        required=False,
        help_text=_("Destination address of the PTP messages"),
    )
    synce_enabled = CSVBooleanField(
        label=_("SyncE enabled"),
        required=False,
        help_text=_("true or false; an empty cell of a new port means false"),
    )
    synce_ql_out = CSVChoiceField(
        label=_("SyncE quality level sent"),
        choices=QualityLevelChoices,
        required=False,
        help_text=_("The quality level the port is planned to send"),
    )
    synce_ql_in_expected = CSVChoiceField(
        label=_("SyncE quality level expected"),
        choices=QualityLevelChoices,
        required=False,
        help_text=_("The lowest quality level the plan accepts on this port"),
    )

    class Meta:
        """The columns that are read without further help; clock and interface are found by ``clean()``."""

        model = TimingPort
        fields = (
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
        )

    field_order = ("domain", "device", "interface", *Meta.fields)

    def clean(self) -> dict[str, Any]:
        """Find the clock and then the interface by their names."""
        super().clean()
        clock = self.resolve_clock()
        if clock is not None:
            self.instance.clock = clock
            if interface := self.resolve("interface", lambda name, rows: find_interface(clock.device, name, rows)):
                self.instance.interface = interface
        return self.cleaned_data


class TimingPortBulkEditForm(NetBoxModelBulkEditForm):
    """Change several timing ports at once."""

    model = TimingPort

    master_only = forms.NullBooleanField(label=_("Master only"), widget=BulkEditNullBooleanSelect(), required=False)
    local_priority = forms.IntegerField(label=_("Local priority"), min_value=1, max_value=255, required=False)
    multicast_address = forms.ChoiceField(
        label=_("Multicast address"), choices=with_empty_choice(MulticastAddressChoices), required=False
    )
    log_announce_interval = forms.IntegerField(label=_("Log announce interval"), required=False, **_INTERVAL_BOUNDS)
    log_sync_interval = forms.IntegerField(label=_("Log sync interval"), required=False, **_INTERVAL_BOUNDS)
    log_min_delay_req_interval = forms.IntegerField(
        label=_("Log minimum delay request interval"), required=False, **_INTERVAL_BOUNDS
    )
    log_min_pdelay_req_interval = forms.IntegerField(
        label=_("Log minimum peer delay request interval"), required=False, **_INTERVAL_BOUNDS
    )
    delay_asymmetry_ns = forms.IntegerField(
        label=_("Delay asymmetry (ns)"), min_value=-(2**31), max_value=2**31 - 1, required=False
    )
    synce_enabled = forms.NullBooleanField(label=_("SyncE enabled"), widget=BulkEditNullBooleanSelect(), required=False)
    synce_ql_out = forms.ChoiceField(
        label=_("SyncE quality level sent"), choices=with_empty_choice(QualityLevelChoices), required=False
    )
    synce_ql_in_expected = forms.ChoiceField(
        label=_("SyncE quality level expected"), choices=with_empty_choice(QualityLevelChoices), required=False
    )

    fieldsets = (
        FieldSet("master_only", "local_priority", "multicast_address", name=_("Timing port")),
        FieldSet(
            "log_announce_interval",
            "log_sync_interval",
            "log_min_delay_req_interval",
            "log_min_pdelay_req_interval",
            "delay_asymmetry_ns",
            name=_("Messages and delay"),
        ),
        FieldSet("synce_enabled", "synce_ql_out", "synce_ql_in_expected", name=_("SyncE")),
    )
    nullable_fields = (
        "local_priority",
        "multicast_address",
        "log_announce_interval",
        "log_sync_interval",
        "log_min_delay_req_interval",
        "log_min_pdelay_req_interval",
        "delay_asymmetry_ns",
        "synce_ql_out",
        "synce_ql_in_expected",
    )


class TimingPortFilterForm(NetBoxModelFilterSetForm):
    """Filter the list of timing ports."""

    model = TimingPort

    domain_id = DynamicModelMultipleChoiceField(label=_("Domain"), queryset=TimingDomain.objects.all(), required=False)
    device_id = DynamicModelMultipleChoiceField(label=_("Device"), queryset=Device.objects.all(), required=False)
    clock_id = DynamicModelMultipleChoiceField(
        label=_("Clock"),
        queryset=ClockNode.objects.all(),
        required=False,
        query_params={"domain_id": "$domain_id", "device_id": "$device_id"},
    )
    interface_id = DynamicModelMultipleChoiceField(
        label=_("Interface"),
        queryset=Interface.objects.all(),
        required=False,
        query_params={"device_id": "$device_id"},
        context={"parent": "device"},
    )
    ip_address_id = DynamicModelMultipleChoiceField(
        label=_("IP address"), queryset=IPAddress.objects.all(), required=False, null_option="None"
    )
    master_only = forms.NullBooleanField(label=_("Master only"), required=False, widget=forms.Select(choices=YES_OR_NO))
    multicast_address = forms.MultipleChoiceField(
        label=_("Multicast address"), choices=MulticastAddressChoices, required=False
    )
    synce_enabled = forms.NullBooleanField(
        label=_("SyncE enabled"), required=False, widget=forms.Select(choices=YES_OR_NO)
    )
    synce_ql_out = forms.MultipleChoiceField(
        label=_("SyncE quality level sent"), choices=QualityLevelChoices, required=False
    )
    synce_ql_in_expected = forms.MultipleChoiceField(
        label=_("SyncE quality level expected"), choices=QualityLevelChoices, required=False
    )
    tag = TagFilterField(model)

    fieldsets = (
        FieldSet("q", "filter_id", "tag"),
        FieldSet("domain_id", "device_id", "clock_id", "interface_id", "master_only", name=_("Timing port")),
        FieldSet("ip_address_id", "multicast_address", name=_("Addressing")),
        FieldSet("synce_enabled", "synce_ql_out", "synce_ql_in_expected", name=_("SyncE")),
    )
    selector_fields = ("filter_id", "q", "domain_id", "device_id")
