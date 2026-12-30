"""The export for import: a CSV file with exactly the columns of the CSV import."""

import csv
import json
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from functools import cached_property
from typing import Any

from dcim.models import Device, Interface
from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Count, Model, Q, QuerySet
from django.http import HttpResponse
from extras.choices import CustomFieldTypeChoices, CustomFieldUIEditableChoices
from extras.models import CustomField
from ipam.models import IPAddress
from tenancy.models import Tenant
from users.models import User

from .forms import ClockNodeImportForm, TimingDomainImportForm, TimingPortImportForm, TimingSourceImportForm
from .forms.fields import HexIntegerField
from .models import ClockNode, TimingDomain, TimingPort, TimingSource

IMPORT_FORMS: dict[type[Model], type[forms.ModelForm]] = {
    TimingDomain: TimingDomainImportForm,
    ClockNode: ClockNodeImportForm,
    TimingPort: TimingPortImportForm,
    TimingSource: TimingSourceImportForm,
}
# The related rows each model needs, so that no row of the file costs a query.
_RELATED = {
    TimingDomain: ("tenant", "owner"),
    ClockNode: ("domain", "device", "owner"),
    TimingPort: ("clock__domain", "clock__device", "interface", "ip_address"),
    TimingSource: (
        "clock__domain",
        "clock__device",
        "port__clock__device",
        "port__interface",
        "upstream__clock__device",
        "upstream__interface",
    ),
}
_OBJECT_TYPES = (CustomFieldTypeChoices.TYPE_OBJECT, CustomFieldTypeChoices.TYPE_MULTIOBJECT)


def import_columns(model: type[Model]) -> list[str]:
    """Return the columns of the CSV import of a model, custom fields included and ``id`` left out."""
    form = IMPORT_FORMS[model]()
    left_out = {"id", *form.meta_fields}
    return [name for name, field in form.fields.items() if name not in left_out and not field.widget.is_hidden]


def export_response(queryset: QuerySet, user: User | None = None) -> HttpResponse:
    """Return a CSV file for download with a header line and one line per row of the queryset.

    With a user, a name counts as not clear only because of rows this user may view: an empty cell
    must not tell of others. The import refuses such a name for a user who may view several.

    The cells are separated by commas whatever the preference of the user is.
    """
    model = queryset.model
    columns = import_columns(model)
    rows = list(queryset.prefetch_related(*_RELATED[model], "tags"))
    row_writer = _RowWriter(model, rows, user)
    filename = f"netbox_{model._meta.verbose_name_plural}_import.csv".replace(" ", "_")
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    # The import guesses the format of a file. With every cell quoted it cannot guess wrong.
    writer = csv.writer(response, quoting=csv.QUOTE_ALL)
    writer.writerow(columns)
    writer.writerows(row_writer.cells(row, columns) for row in rows)
    return response


def _plain(text: str) -> str | None:
    """Return a text, or None when the import would not read it back because it strips every cell."""
    return text if text == text.strip() else None


def _same(stored: Any, read: Any) -> bool:
    """Return True when two custom field values are the same as the database compares them.

    A number is the same with and without decimal places, but it is not the same as yes or no, for
    which Python alone would take 1 and 0. The order of a list counts.
    """
    if isinstance(stored, bool) or isinstance(read, bool):
        return stored is read
    if isinstance(stored, list) and isinstance(read, list):
        return len(stored) == len(read) and all(map(_same, stored, read))
    if isinstance(stored, dict) and isinstance(read, dict):
        return stored.keys() == read.keys() and all(_same(value, read[key]) for key, value in stored.items())
    return stored == read


def _repeated(queryset: QuerySet, field: str, values: Iterable[Any]) -> set[Any]:
    """Return those of the values that several rows of the queryset have in a field."""
    counted = queryset.filter(**{f"{field}__in": set(values)}).order_by().values(field).annotate(rows=Count("pk"))
    return set(counted.filter(rows__gt=1).values_list(field, flat=True))


class _Names:
    """Tells for a list of rows which related objects the import finds by their names.

    Each question is answered for all rows by one query, made when it is asked for the first time.
    Every method returns None for an object the import would not find or would confuse with another.
    Other objects count only if the user may view them; without a user all count.
    """

    def __init__(self, rows: Sequence[Any], user: User | None = None) -> None:
        """Keep the rows and the user."""
        self.rows = rows
        self.user = user

    def _counting(self, model: type[Model], named: Iterable[Model]) -> QuerySet:
        """Return the objects a name can be confused with: the visible ones and those the rows name themselves."""
        if self.user is None:
            return model._default_manager.all()
        visible = model._default_manager.restrict(self.user, "view")
        return model._default_manager.filter(Q(pk__in=visible.values("pk")) | Q(pk__in={row.pk for row in named}))

    @cached_property
    def _repeated_tenants(self) -> set[str]:
        """The tenant names that several tenants have."""
        tenants = [row.tenant for row in self.rows if row.tenant]
        return _repeated(self._counting(Tenant, tenants), "name", (tenant.name for tenant in tenants))

    @cached_property
    def _repeated_devices(self) -> set[str]:
        """The device names that several devices have."""
        devices = [row.device for row in self.rows if row.device.name]
        return _repeated(self._counting(Device, devices), "name", (device.name for device in devices))

    @cached_property
    def _repeated_addresses(self) -> set[str]:
        """The addresses that several IP addresses have."""
        addresses = [row.ip_address for row in self.rows if row.ip_address]
        texts = {str(address.address) for address in addresses}
        return {str(text) for text in _repeated(self._counting(IPAddress, addresses), "address", texts)}

    @cached_property
    def _ports(self) -> list[TimingPort]:
        """The ports that the rows, which are ports or sources, name by device and interface."""
        return [
            port for row in self.rows for port in ((row.port, row.upstream) if hasattr(row, "upstream") else (row,))
        ]

    @cached_property
    def _repeated_clocks(self) -> set[tuple[int, str]]:
        """The pairs of a domain and a device name that several clocks have."""
        clocks = [port.clock for port in self._ports]
        counted = (
            self._counting(ClockNode, clocks)
            .filter(
                domain__in={clock.domain_id for clock in clocks},
                device__name__in={clock.device.name for clock in clocks if clock.device.name},
            )
            .order_by()
            .values("domain_id", "device__name")
            .annotate(rows=Count("pk"))
        )
        return set(counted.filter(rows__gt=1).values_list("domain_id", "device__name"))

    @cached_property
    def _interfaces(self) -> tuple[dict[tuple[int, str], int], dict[tuple[int, str], list[int]]]:
        """The interface IDs by device and name, and of those that count by virtual chassis and name."""
        devices = [port.clock.device for port in self._ports]
        chassis = {device.virtual_chassis_id for device in devices} - {None}
        on_device: dict[tuple[int, str], int] = {}
        on_chassis: dict[tuple[int, str], list[int]] = defaultdict(list)
        found = Interface.objects.filter(
            Q(device__in={device.pk for device in devices}) | Q(device__virtual_chassis__in=chassis),
            name__in={port.interface.name for port in self._ports},
        )
        counting = self._counting(Interface, [port.interface for port in self._ports])
        shared = set(counting.filter(device__virtual_chassis__in=chassis).values_list("pk", flat=True))
        for pk, name, device, member_of in found.order_by().values_list(
            "pk", "name", "device_id", "device__virtual_chassis_id"
        ):
            on_device[device, name] = pk
            if member_of is not None and pk in shared:
                on_chassis[member_of, name].append(pk)
        return on_device, on_chassis

    def tenant(self, tenant: Tenant) -> str | None:
        """Return the name of a tenant when no other tenant has it."""
        return None if tenant.name in self._repeated_tenants else _plain(tenant.name)

    def device(self, device: Device) -> str | None:
        """Return the name of a device when no other device has it."""
        return None if not device.name or device.name in self._repeated_devices else _plain(device.name)

    def address(self, address: IPAddress) -> str | None:
        """Return an address with its prefix length when no other IP address has the same."""
        text = str(address.address)
        return None if text in self._repeated_addresses else text

    def clock(self, clock: ClockNode) -> str | None:
        """Return the device name of a clock when no other clock of its domain has it."""
        name = clock.device.name
        return None if not name or (clock.domain_id, name) in self._repeated_clocks else _plain(name)

    def interface(self, port: TimingPort) -> str | None:
        """Return the interface name of a port when the import finds this interface from the clock's device."""
        device, name = port.clock.device, port.interface.name
        on_device, on_chassis = self._interfaces
        found = on_device.get((device.pk, name))
        if found is None and device.virtual_chassis_id is not None:
            members = on_chassis.get((device.virtual_chassis_id, name), [])
            found = members[0] if len(members) == 1 else None
        return _plain(name) if found == port.interface_id else None


class _RowWriter:
    """Writes rows of one model as cells that the CSV import reads back exactly."""

    def __init__(self, model: type[Model], rows: Sequence[Any], user: User | None = None) -> None:
        """Prepare for these rows and this user, so that writing one of them needs no query of its own."""
        self.rows = rows
        self.fields = IMPORT_FORMS[model]().fields
        self.names = _Names(rows, user)
        # The cell that makes the import refuse the row when it is empty.
        self.identity = "name" if model is TimingDomain else "device"
        self.custom_fields = {f"cf_{field.name}": field for field in CustomField.objects.get_for_model(model)}
        self.fixed_custom_fields = [
            field for field in self.custom_fields.values() if field.ui_editable != CustomFieldUIEditableChoices.YES
        ]
        self.writers = self._writers(model)

    def _writers(self, model: type[Model]) -> dict[str, Callable[[Any], str | None]]:
        """Return the functions that write the columns naming another object; None means not clear."""
        names = self.names
        writers: dict[str, Callable[[Any], str | None]] = {
            "tags": lambda row: ",".join(tag.slug for tag in row.tags.all()),
            "owner": lambda row: _plain(row.owner.name) if row.owner else "",
        }
        if model is TimingDomain:
            writers["tenant"] = lambda row: names.tenant(row.tenant) if row.tenant else ""
        elif model is ClockNode:
            writers["domain"] = lambda row: _plain(row.domain.name)
            writers["device"] = lambda row: names.device(row.device)
        else:
            writers["domain"] = lambda row: _plain(row.clock.domain.name)
            writers["device"] = lambda row: names.clock(row.clock)
        if model is TimingPort:
            writers["interface"] = names.interface
            writers["ip_address"] = lambda row: names.address(row.ip_address) if row.ip_address else ""
        elif model is TimingSource:
            writers["interface"] = lambda row: names.interface(row.port)
            writers["upstream_device"] = lambda row: names.clock(row.upstream.clock)
            writers["upstream_interface"] = lambda row: names.interface(row.upstream)
        return writers

    def cells(self, row: Any, columns: Sequence[str]) -> list[str]:
        """Return the cells of a row for these columns, in the forms the CSV import reads.

        A named object that cannot be named clearly gives an empty cell. Where the import would accept
        that empty cell, the device cell of the row, or the name cell of a domain, is empty as well, so
        that the import refuses the row.
        """
        texts = {column: self._cell(row, column) for column in columns}
        lost = any(text is None and not self.fields[column].required for column, text in texts.items())
        if lost or self._loses_custom_value(row):
            texts[self.identity] = None
        return [texts[column] or "" for column in columns]

    def _cell(self, row: Any, column: str) -> str | None:
        """Return the text of one cell, or None when the import would not read back the same value."""
        if column in self.writers:
            return self.writers[column](row)
        if column in self.custom_fields:
            return self._custom_cell(self.custom_fields[column], row, self.fields[column])
        value = getattr(row, column)
        field = self.fields[column]
        if value is None:
            return ""
        if value == "" and row._meta.get_field(column).null:
            return None  # The import stores null for an empty cell of such a column.
        text = field.prepare_value(value) if isinstance(field, HexIntegerField) else str(value)
        try:
            return text if field.clean(text.strip()) == value else None
        except ValidationError:
            return None

    def _custom_cell(self, custom_field: CustomField, row: Any, field: forms.Field) -> str | None:
        """Return the text of a custom field value, or None when the import would not read it back.

        Whatever the type is, the text goes through the field of the import form and counts only when
        exactly the stored value comes out. An entry the row does not have is the same as null.
        """
        value = row.custom_field_data.get(custom_field.name)
        if value is None:
            text = ""
        elif custom_field.type in _OBJECT_TYPES:
            return self._object_cell(custom_field, value)
        elif custom_field.type == CustomFieldTypeChoices.TYPE_MULTISELECT:
            text = ",".join(value)
        elif custom_field.type == CustomFieldTypeChoices.TYPE_JSON:
            text = json.dumps(value, ensure_ascii=False)
        else:
            text = str(value)
        try:
            cleaned = field.clean(text.strip())
        except ValidationError:
            return None
        # NetBox stores null for everything its form field takes as empty, such as "" and [].
        read = None if cleaned in field.empty_values else custom_field.serialize(cleaned)
        if custom_field.type == CustomFieldTypeChoices.TYPE_DATETIME:
            # The same moment can be written in several ways.
            read, value = custom_field.deserialize(read), custom_field.deserialize(value)
        return text if _same(value, read) else None

    def _object_cell(self, custom_field: CustomField, value: Any) -> str | None:
        """Return the IDs in a custom field that names objects, or None when the import would not store the same.

        NetBox's import takes objects of custom fields by their IDs. It stores several of them each
        once and in the order of their own list.
        """
        places = self._existing_objects[custom_field.pk]
        if custom_field.type == CustomFieldTypeChoices.TYPE_OBJECT:
            return str(value) if value in places else None
        read = sorted(places.keys() & set(value), key=places.__getitem__)
        return ",".join(map(str, value)) if value and value == read else None

    @cached_property
    def _existing_objects(self) -> dict[int, dict[int, int]]:
        """The objects that the custom fields of the rows name and that exist.

        By custom field, each ID has its place in the order in which NetBox lists these objects.
        """
        existing = {}
        for custom_field in self.custom_fields.values():
            if custom_field.type in _OBJECT_TYPES:
                wanted: set[int] = set()
                for row in self.rows:
                    value = row.custom_field_data.get(custom_field.name) or []
                    wanted.update(value if isinstance(value, list) else [value])
                related = custom_field.related_object_type.model_class()
                found = related.objects.filter(pk__in=wanted).values_list("pk", flat=True)
                existing[custom_field.pk] = {pk: place for place, pk in enumerate(found)}
        return existing

    def _loses_custom_value(self, row: Any) -> bool:
        """Return True when a custom field that no import can write holds another value than its default."""
        return any(
            not _same(row.custom_field_data.get(field.name), field.default) for field in self.fixed_custom_fields
        )
