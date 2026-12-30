"""What the CSV import forms of ports and sources share: finding the clock and other rows by name."""

from collections.abc import Callable, Mapping
from typing import ClassVar

from django.core.exceptions import ValidationError
from django.db.models import Model, QuerySet
from django.utils.translation import gettext_lazy as _
from netbox.forms import NetBoxModelImportForm
from utilities.forms.fields import CSVModelChoiceField

from ..lookup import find_clock
from ..models import ClockNode, TimingDomain
from .fields import CSVNameField

DEVICE_REQUIRED = _(
    "Enter the name of the device. A device without a name cannot be named in a CSV file. The export for import "
    "leaves this cell empty when another value of the row could not be written."
)


class ClockRowImportForm(NetBoxModelImportForm):
    """Read a row that names its clock by the columns ``domain`` and ``device``."""

    domain = CSVModelChoiceField(
        label=_("Domain"),
        queryset=TimingDomain.objects.all(),
        to_field_name="name",
        help_text=_("Name of the timing domain"),
    )
    device = CSVNameField(
        label=_("Device"),
        queryset=ClockNode.objects.all(),
        help_text=_("Name of the device that has the clock; the name has to fit exactly one clock of the domain"),
        error_messages={
            "required": DEVICE_REQUIRED,
            "not_found": _("The domain has no clock on a device named %(value)s."),
        },
    )

    # Model field -> column that stands for it in the messages of the rules.
    columns: ClassVar[Mapping[str, str]] = {"clock": "device"}

    def _update_errors(self, errors: ValidationError) -> None:
        """Report what the rules say about a field under the column of the file that stands for it."""
        if hasattr(errors, "error_dict"):
            found: dict[str, list[ValidationError]] = {}
            for name, messages in errors.error_dict.items():
                found.setdefault(self.columns.get(name, name), []).extend(messages)
            errors = ValidationError(found)
        super()._update_errors(errors)

    def resolve[ModelT: Model](self, column: str, find: Callable[[str, QuerySet], ModelT]) -> ModelT | None:
        """Return the object the name in a column stands for; a failure is reported for the column."""
        name = self.cleaned_data.get(column)
        if not name:
            return None
        try:
            return self.fields[column].resolve(find, name)
        except ValidationError as error:
            self.add_error(column, error)
            return None

    def resolve_clock(self) -> ClockNode | None:
        """Return the clock of the row, or None when it is not known because of a reported error.

        A row that updates an existing one may leave out both columns, or ``domain`` alone.
        """
        stored = self.instance.clock if self.instance.pk else None
        domain = self.cleaned_data.get("domain") if "domain" in self.fields else stored and stored.domain
        if domain is None:
            return None
        if "device" in self.fields:
            return self.resolve("device", lambda name, clocks: find_clock(domain, name, clocks))
        if stored is not None and stored.domain_id != domain.pk:
            self.add_error("domain", _("Another domain can be given only together with the column device."))
            return None
        return stored
