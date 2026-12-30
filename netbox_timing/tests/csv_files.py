"""Importing and exporting CSV files in tests, through the pages a user works with."""

import csv
from io import StringIO
from typing import Any

from core.models import ObjectType
from dcim.models import Device
from django.http import HttpResponse
from django.urls import reverse
from extras.choices import CustomFieldTypeChoices
from extras.models import CustomField, CustomFieldChoiceSet, Tag
from users.models import Owner, OwnerGroup, User

from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.tests.base import TimingObjectsMixin

MODELS: tuple[Any, ...] = (TimingDomain, ClockNode, TimingPort, TimingSource)

# Texts that are neither plain decimal digits nor 0x with hexadecimal digits, though Django reads most of them.
UNREADABLE_NUMBERS = ("0x", "33.0", "1_0", "0x1_0", "+33", "-0", "1e1", "3 3", "٣٣", "３３", "0b1", "21h")


def read_csv(response: HttpResponse) -> list[dict[str, str]]:
    """Return the rows of a CSV answer by column."""
    return list(csv.DictReader(StringIO(response.content.decode(), newline="")))


def write_csv(rows: list[dict[str, Any]]) -> str:
    """Return a CSV file with these rows, whose columns are those of the first row."""
    text = StringIO(newline="")
    writer = csv.DictWriter(text, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return text.getvalue()


class CsvFilesMixin(TimingObjectsMixin):
    """Import CSV files as a user does and create what the files name."""

    admin: User

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a user who may do everything."""
        cls.admin = User.objects.create_superuser(username="admin")

    @staticmethod
    def page(model: Any, name: str) -> str:
        """Return the path of a page of a model, such as ``list`` or ``bulk_import``."""
        return reverse(f"plugins:netbox_timing:{model._meta.model_name}_{name}")

    def import_text(self, model: Any, text: str, user: User | None = None) -> list[str]:
        """Import a CSV file on the import page and return its error messages; none means it was imported."""
        self.client.force_login(user or self.admin)  # type: ignore[attr-defined]
        response = self.client.post(  # type: ignore[attr-defined]
            self.page(model, "bulk_import"),
            {"import_method": "direct", "data": text, "format": "auto", "csv_delimiter": "auto"},
        )
        if response.status_code == 302:
            return []
        self.assertEqual(response.status_code, 200)  # type: ignore[attr-defined]
        errors = response.context["form"].errors
        self.assertTrue(errors)  # type: ignore[attr-defined]
        return [message for messages in errors.values() for message in messages]

    def import_rows(self, model: Any, *rows: dict[str, Any], user: User | None = None) -> list[str]:
        """Import rows whose columns are those of the first row, and return the error messages."""
        return self.import_text(model, write_csv(list(rows)), user)

    def assert_imported(self, model: Any, *rows: dict[str, Any], user: User | None = None) -> None:
        """Assert that rows are imported without an error."""
        self.assertEqual(self.import_rows(model, *rows, user=user), [])  # type: ignore[attr-defined]

    def assert_import_refused(self, model: Any, *rows: dict[str, Any], errors: list[str], **options: Any) -> None:
        """Assert that an import is refused with exactly these messages and stores nothing."""
        before = list(model.objects.order_by("pk").values())
        self.assertEqual(self.import_rows(model, *rows, **options), errors)  # type: ignore[attr-defined]
        self.assertEqual(list(model.objects.order_by("pk").values()), before)  # type: ignore[attr-defined]

    @classmethod
    def make_owner(cls, name: str = "Transport team") -> Owner:
        """Create an owner."""
        return Owner.objects.create(name=name, group=OwnerGroup.objects.get_or_create(name="Network")[0])

    @classmethod
    def make_tags(cls) -> list[Tag]:
        """Create two tags."""
        return [Tag.objects.create(name=name, slug=name.lower()) for name in ("Blue", "Red")]

    @classmethod
    def make_custom_field(cls, name: str, type: str, model: Any, **fields: Any) -> CustomField:
        """Create a custom field for one model."""
        custom_field = CustomField.objects.create(name=name, type=type, **fields)
        custom_field.object_types.add(cls.object_type(model))
        return custom_field

    @staticmethod
    def object_type(model: Any) -> Any:
        """Return the object type of a model."""
        return ObjectType.objects.get_for_model(model)

    @classmethod
    def make_custom_fields(cls, model: Any) -> dict[str, Any]:
        """Create one custom field of every type for a model and return a value to store in each."""
        types = CustomFieldTypeChoices
        choices = CustomFieldChoiceSet.objects.get_or_create(
            name="Rings", defaults={"extra_choices": [["n", "North"], ["s", "South"], ["w", "West"]]}
        )[0]
        devices = [cls.make_device(f"{model._meta.model_name} target {number}") for number in (1, 2)]
        related = {"related_object_type": cls.object_type(Device)}
        fields: dict[str, tuple[str, dict[str, Any], Any]] = {
            "text": (types.TYPE_TEXT, {}, 'Rack 4, "left"; top'),
            "longtext": (types.TYPE_LONGTEXT, {}, "First line\r\nSecond line, with a comma"),
            "integer": (types.TYPE_INTEGER, {}, -7),
            "decimal": (types.TYPE_DECIMAL, {}, 12.5),
            "yes_no": (types.TYPE_BOOLEAN, {}, False),
            "day": (types.TYPE_DATE, {}, "2026-03-29"),
            "moment": (types.TYPE_DATETIME, {}, "2026-03-29T10:15:30+00:00"),
            "link": (types.TYPE_URL, {}, "https://timing.example/a?b=1,2"),
            "json": (types.TYPE_JSON, {}, {"offset": [1, None], "text": "é, ü"}),
            "choice": (types.TYPE_SELECT, {"choice_set": choices}, "s"),
            "choices": (types.TYPE_MULTISELECT, {"choice_set": choices}, ["n", "w"]),
            "device": (types.TYPE_OBJECT, related, devices[0].pk),
            "devices": (types.TYPE_MULTIOBJECT, related, [device.pk for device in devices]),
        }
        for name, (field_type, options, _value) in fields.items():
            cls.make_custom_field(name, field_type, model, **options)
        return {name: value for name, (_type, _options, value) in fields.items()}
