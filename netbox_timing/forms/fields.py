"""Form fields and widget attributes that the forms of netbox-timing share."""

import re
from collections.abc import Callable, Iterable
from typing import Any

from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Model, QuerySet
from django.db.models.fields import BLANK_CHOICE_LABEL
from django.utils.functional import Promise
from django.utils.translation import gettext_lazy as _
from ipam.formfields import IPNetworkFormField
from ipam.models import IPAddress
from utilities.forms.widgets import APISelect

from ..lookup import NameNotFound
from ..utils import format_hex


def model_help(model: type[Model], field: str) -> str | Promise:
    """Return the help text of a model field, for a form field that replaces the one Django derives."""
    return model._meta.get_field(field).help_text


def with_empty_choice(choices: Iterable[Any]) -> tuple[Any, ...]:
    """Return choices after an empty one with the words that Django uses in every other selection."""
    return (("", BLANK_CHOICE_LABEL), *choices)


YES_OR_NO = with_empty_choice((("True", _("Yes")), ("False", _("No"))))


class ReloadingAPISelect(APISelect):
    """A selection of a related object that loads the form again when the user changes it.

    It does for a dynamic selection what NetBox's ``HTMXSelect`` does for a fixed list of choices.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Add the attributes that send the values of the form and replace its fields by the answer."""
        super().__init__(*args, **kwargs)
        self.attrs.update({"hx-get": ".", "hx-include": "#form_fields", "hx-target": "#form_fields"})


class HexIntegerField(forms.IntegerField):
    """A number that is written in decimal or with ``0x`` and shown with ``0x``.

    Only the digits 0 to 9, or ``0x`` and hexadecimal digits, are accepted. Django's own field would
    also read ``33.0``, ``+33``, ``1_0`` as 10, and the digits of other scripts.

    It is a text input, because the number input of a browser does not send ``0x21``.
    """

    widget = forms.TextInput
    default_error_messages = {
        "invalid": _("Enter a whole number in decimal or with 0x, for example 33 or 0x21."),
    }

    def __init__(self, *, digits: int, **kwargs: Any) -> None:
        """Take the number of hexadecimal digits, which also sets the highest value."""
        self.digits = digits
        super().__init__(min_value=0, max_value=16**digits - 1, **kwargs)

    def to_python(self, value: Any) -> int | None:
        """Return the number a text stands for, or None for an empty text."""
        if value in self.empty_values:
            return None
        text = str(value).strip()
        if re.fullmatch(r"0[xX][0-9a-fA-F]+", text):
            return int(text, 16)
        # A negative number goes on, so that the message names the lowest value.
        if text and not re.fullmatch(r"[0-9]+|-0*[1-9][0-9]*", text):
            raise ValidationError(self.error_messages["invalid"], code="invalid")
        return super().to_python(text)

    def prepare_value(self, value: Any) -> Any:
        """Show a stored number with ``0x`` and what the user has typed as it is."""
        if isinstance(value, int):
            return format_hex(value, self.digits)
        return value


class CSVTextInput(forms.TextInput):
    """An input for which an empty cell is the same as a missing column, as for NetBox's CSV choices.

    A new row then gets the default of the model field, and an existing row keeps its value.
    """

    def value_omitted_from_data(self, data: Any, files: Any, name: str) -> bool:
        """Return True when the row has no value for the column."""
        return data.get(name) in (None, "")


class CSVBooleanField(forms.Field):
    """A yes or no value of a CSV file.

    A text that is neither is refused, while Django's own field would read it as yes. An empty cell
    of a column that is not required leaves the default or the stored value.
    """

    widget = CSVTextInput
    default_error_messages = {
        "invalid": _("%(value)s is neither true nor false."),
    }
    TRUE = frozenset({"true", "yes", "1"})
    FALSE = frozenset({"false", "no", "0"})

    def to_python(self, value: Any) -> bool | None:
        """Return the value a text stands for, and None for an empty text."""
        text = "" if value is None else str(value).strip().lower()
        if text in self.TRUE:
            return True
        if text in self.FALSE:
            return False
        if text:
            raise ValidationError(self.error_messages["invalid"], code="invalid", params={"value": value})
        return None


class CSVNameField(forms.CharField):
    """The name of a device or interface in a CSV file.

    What the name stands for depends on other columns, so the import form finds the object with
    ``resolve()``. The queryset holds the objects the user may view: NetBox restricts it before the
    row is read. Objects outside it count as not there, also for the question whether a name is unique.
    """

    default_error_messages = {
        "accessor": _("This column takes a name; %(accessor)s cannot be used here."),
        "not_found": _("Object not found: %(value)s"),
    }

    def __init__(self, *, queryset: QuerySet, **kwargs: Any) -> None:
        """Take the objects the name can stand for."""
        self.queryset = queryset
        self.to_field_name = "name"
        super().__init__(**kwargs)

    def clean(self, value: Any) -> str:
        """Return the name; refuse a column header such as ``device.id``."""
        if self.to_field_name != "name":
            raise ValidationError(
                self.error_messages["accessor"], code="accessor", params={"accessor": self.to_field_name}
            )
        return super().clean(value)

    def resolve[ModelT: Model](self, find: Callable[[str, QuerySet], ModelT], name: str) -> ModelT:
        """Return the object that a function of ``lookup`` finds for a name among those the user may view.

        Raises ``ValidationError`` when there is none and when the name stands for several of them.
        """
        try:
            return find(name, self.queryset)
        except NameNotFound:
            raise ValidationError(self.error_messages["not_found"], code="not_found", params={"value": name}) from None


class CSVAddressField(forms.Field):
    """An IP address of a CSV file, written with its prefix length and found only when it is unique.

    Only the addresses the user may view count.
    """

    widget = forms.TextInput
    default_error_messages = {
        "accessor": _("This column takes an address; %(accessor)s cannot be used here."),
        "ambiguous": _("Several IP addresses are %(value)s."),
        "not_found": _("Object not found: %(value)s"),
    }

    def __init__(self, **kwargs: Any) -> None:
        """Start with all addresses; NetBox restricts them to those the user may view."""
        self.queryset = IPAddress.objects.all()
        self.to_field_name = "address"
        super().__init__(**kwargs)

    def to_python(self, value: Any) -> IPAddress | None:
        """Return the only IP address with this value that the user may view, or None for an empty cell."""
        if value in self.empty_values:
            return None
        if self.to_field_name != "address":
            raise ValidationError(
                self.error_messages["accessor"], code="accessor", params={"accessor": self.to_field_name}
            )
        address = IPNetworkFormField().clean(str(value).strip())
        found = list(self.queryset.filter(address=address)[:2])
        if len(found) > 1:
            raise ValidationError(self.error_messages["ambiguous"], code="ambiguous", params={"value": value})
        if not found:
            raise ValidationError(self.error_messages["not_found"], code="not_found", params={"value": value})
        return found[0]
