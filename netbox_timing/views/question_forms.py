"""The forms of the failure question and the drift check. They store nothing."""

from collections.abc import Iterable
from typing import Any

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from ..analysis.wording import short_name
from ..forms.fields import with_empty_choice
from ..models import ClockNode


class QuestionForm(forms.Form):
    """A form whose answer is computed by the analyses, which may refuse a value after the form accepted it."""

    def refuse(self, field: str, error: ValidationError) -> None:
        """Show the messages of a refusal at a field, in place of messages the field has already."""
        self.errors.pop(field, None)
        self.add_error(field, ValidationError(error.messages))


class FailureForm(QuestionForm):
    """Choose the clock that fails."""

    clock = forms.ChoiceField(label=_("Failed clock"), help_text=_("An active clock of this domain"))

    def __init__(self, *args: Any, clocks: Iterable[ClockNode], **kwargs: Any) -> None:
        """Offer the given clocks."""
        super().__init__(*args, **kwargs)
        self.fields["clock"].choices = with_empty_choice((clock.pk, short_name(clock)) for clock in clocks)


class DriftForm(QuestionForm):
    """Take a list of port states as an uploaded file or as pasted text.

    A valid form has the list in ``cleaned_data["content"]``, and in ``cleaned_data["origin"]`` the
    name of the field it came from.
    """

    file = forms.FileField(label=_("File"), required=False, help_text=_("A JSON file"))
    text = forms.CharField(
        label=_("JSON text"),
        required=False,
        widget=forms.Textarea(attrs={"rows": 12, "class": "font-monospace", "spellcheck": "false"}),
        help_text=_("The same list as pasted text, in place of a file"),
    )

    def clean_file(self) -> Any:
        """Refuse a file above the size the drift check accepts, before it is read into memory."""
        file = self.cleaned_data["file"]
        limit = settings.DATA_UPLOAD_MAX_MEMORY_SIZE
        if file and limit is not None and file.size > limit:
            raise ValidationError(
                _("The list has %(size)d bytes; NetBox accepts at most %(limit)d."),
                params={"size": file.size, "limit": limit},
            )
        return file

    def clean(self) -> dict[str, Any]:
        """Take the list from the one field that is filled in."""
        data = super().clean() or self.cleaned_data
        file, text = data.get("file"), data.get("text")
        if self.errors:
            return data
        if bool(file) == bool(text):
            self.add_error("file", _("Choose a file or paste a text, one of the two."))
            return data
        data["origin"] = "file" if file else "text"
        data["content"] = file.read() if file else text
        return data
