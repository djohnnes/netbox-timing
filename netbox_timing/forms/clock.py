"""Forms of the clock: add and edit, CSV import, bulk edit and filter."""

from typing import Any

from dcim.models import Device
from django import forms
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _
from netbox.forms import (
    PrimaryModelBulkEditForm,
    PrimaryModelFilterSetForm,
    PrimaryModelForm,
    PrimaryModelImportForm,
)
from utilities.forms.fields import (
    CSVChoiceField,
    CSVModelChoiceField,
    DynamicModelChoiceField,
    DynamicModelMultipleChoiceField,
    TagFilterField,
)
from utilities.forms.rendering import FieldSet
from utilities.forms.widgets import BulkEditNullBooleanSelect

from ..choices import ClockStatusChoices, PerformanceClassChoices, PrimaryReferenceChoices, RoleChoices
from ..collisions import RefuseCollisionFormMixin
from ..lookup import find_device
from ..models import ClockNode, TimingDomain
from .clock_row import DEVICE_REQUIRED
from .fields import (
    YES_OR_NO,
    CSVBooleanField,
    CSVNameField,
    HexIntegerField,
    model_help,
    with_empty_choice,
)

CLOCK_ACCURACY_HELP = _("clockAccuracy, 0 to 255, in decimal or as 0x00 to 0xFF")
VARIANCE_HELP = _("offsetScaledLogVariance, 0 to 65535, in decimal or as 0x0000 to 0xFFFF")


class ClockNodeForm(RefuseCollisionFormMixin, PrimaryModelForm):
    """Add and edit one clock."""

    device = DynamicModelChoiceField(
        label=_("Device"),
        queryset=Device.objects.all(),
        selector=True,
        help_text=model_help(ClockNode, "device"),
    )
    domain = DynamicModelChoiceField(
        label=_("Domain"),
        queryset=TimingDomain.objects.all(),
        selector=True,
        help_text=model_help(ClockNode, "domain"),
    )
    clock_accuracy = HexIntegerField(
        label=_("Clock accuracy"),
        digits=2,
        required=False,
        help_text=CLOCK_ACCURACY_HELP,
    )
    offset_scaled_log_variance = HexIntegerField(
        label=_("Offset scaled log variance"),
        digits=4,
        required=False,
        help_text=VARIANCE_HELP,
    )

    fieldsets = (
        FieldSet(
            "device",
            "domain",
            "status",
            "role",
            "slave_only",
            "primary_reference",
            "description",
            "tags",
            name=_("Clock"),
        ),
        FieldSet(
            "clock_class",
            "clock_accuracy",
            "offset_scaled_log_variance",
            "priority1",
            "priority2",
            "local_priority",
            name=_("PTP attributes"),
        ),
        FieldSet("performance_class", "holdover_spec", name=_("Performance")),
    )

    class Meta:
        """The fields the user can write."""

        model = ClockNode
        fields = (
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
        )


class ClockNodeImportForm(PrimaryModelImportForm):
    """Read one row of a CSV file as a clock."""

    domain = CSVModelChoiceField(
        label=_("Domain"),
        queryset=TimingDomain.objects.all(),
        to_field_name="name",
        help_text=_("Name of the timing domain"),
    )
    device = CSVNameField(
        label=_("Device"),
        queryset=Device.objects.all(),
        help_text=_("Name of the device; only one device may have this name"),
        error_messages={"required": DEVICE_REQUIRED, "not_found": _("No device is named %(value)s.")},
    )
    status = CSVChoiceField(
        label=_("Status"),
        choices=ClockStatusChoices,
        required=False,
        help_text=_("Planning state; an empty cell of a new clock means planned"),
    )
    role = CSVChoiceField(
        label=_("Role"),
        choices=RoleChoices,
        help_text=_("The type of clock"),
    )
    slave_only = CSVBooleanField(
        label=_("Slave only"),
        required=False,
        help_text=_("true or false; an empty cell of a new clock means false"),
    )
    primary_reference = CSVChoiceField(
        label=_("Primary reference"),
        choices=PrimaryReferenceChoices,
        required=False,
        help_text=_("The clock's own time reference"),
    )
    clock_accuracy = HexIntegerField(
        label=_("Clock accuracy"),
        digits=2,
        required=False,
        help_text=_("0 to 255, in decimal or with 0x"),
    )
    offset_scaled_log_variance = HexIntegerField(
        label=_("Offset scaled log variance"),
        digits=4,
        required=False,
        help_text=_("0 to 65535, in decimal or with 0x"),
    )
    performance_class = CSVChoiceField(
        label=_("Performance class"),
        choices=PerformanceClassChoices,
        required=False,
        help_text=_("Class of a telecom boundary, slave or transparent clock"),
    )

    class Meta:
        """The columns that are read without further help; ``device`` is found by ``clean()``."""

        model = ClockNode
        fields = (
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
        )

    field_order = ("domain", "device", *Meta.fields[1:])

    def clean(self) -> dict[str, Any]:
        """Find the device by its name."""
        super().clean()
        if name := self.cleaned_data.get("device"):
            try:
                self.instance.device = self.fields["device"].resolve(find_device, name)
            except ValidationError as error:
                self.add_error("device", error)
        return self.cleaned_data


class ClockNodeBulkEditForm(PrimaryModelBulkEditForm):
    """Change several clocks at once."""

    model = ClockNode

    status = forms.ChoiceField(label=_("Status"), choices=with_empty_choice(ClockStatusChoices), required=False)
    role = forms.ChoiceField(label=_("Role"), choices=with_empty_choice(RoleChoices), required=False)
    slave_only = forms.NullBooleanField(label=_("Slave only"), widget=BulkEditNullBooleanSelect(), required=False)
    primary_reference = forms.ChoiceField(
        label=_("Primary reference"), choices=with_empty_choice(PrimaryReferenceChoices), required=False
    )
    clock_class = forms.IntegerField(label=_("Clock class"), min_value=0, max_value=255, required=False)
    clock_accuracy = HexIntegerField(label=_("Clock accuracy"), digits=2, required=False, help_text=CLOCK_ACCURACY_HELP)
    offset_scaled_log_variance = HexIntegerField(
        label=_("Offset scaled log variance"), digits=4, required=False, help_text=VARIANCE_HELP
    )
    priority1 = forms.IntegerField(label=_("Priority 1"), min_value=0, max_value=255, required=False)
    priority2 = forms.IntegerField(label=_("Priority 2"), min_value=0, max_value=255, required=False)
    local_priority = forms.IntegerField(label=_("Local priority"), min_value=1, max_value=255, required=False)
    performance_class = forms.ChoiceField(
        label=_("Performance class"), choices=with_empty_choice(PerformanceClassChoices), required=False
    )
    holdover_spec = forms.CharField(label=_("Holdover specification"), max_length=200, required=False)
    description = forms.CharField(label=_("Description"), max_length=200, required=False)

    fieldsets = (
        FieldSet("status", "role", "slave_only", "primary_reference", "description", name=_("Clock")),
        FieldSet(
            "clock_class",
            "clock_accuracy",
            "offset_scaled_log_variance",
            "priority1",
            "priority2",
            "local_priority",
            name=_("PTP attributes"),
        ),
        FieldSet("performance_class", "holdover_spec", name=_("Performance")),
    )
    nullable_fields = (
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
    )


class ClockNodeFilterForm(PrimaryModelFilterSetForm):
    """Filter the list of clocks."""

    model = ClockNode

    domain_id = DynamicModelMultipleChoiceField(label=_("Domain"), queryset=TimingDomain.objects.all(), required=False)
    device_id = DynamicModelMultipleChoiceField(label=_("Device"), queryset=Device.objects.all(), required=False)
    status = forms.MultipleChoiceField(label=_("Status"), choices=ClockStatusChoices, required=False)
    role = forms.MultipleChoiceField(label=_("Role"), choices=RoleChoices, required=False)
    slave_only = forms.NullBooleanField(label=_("Slave only"), required=False, widget=forms.Select(choices=YES_OR_NO))
    primary_reference = forms.MultipleChoiceField(
        label=_("Primary reference"), choices=PrimaryReferenceChoices, required=False
    )
    performance_class = forms.MultipleChoiceField(
        label=_("Performance class"), choices=PerformanceClassChoices, required=False
    )
    tag = TagFilterField(model)

    fieldsets = (
        FieldSet("q", "filter_id", "tag"),
        FieldSet(
            "domain_id",
            "device_id",
            "status",
            "role",
            "slave_only",
            "primary_reference",
            "performance_class",
            name=_("Clock"),
        ),
        FieldSet("owner_group_id", "owner_id", name=_("Ownership")),
    )
    selector_fields = ("filter_id", "q", "domain_id", "device_id")
