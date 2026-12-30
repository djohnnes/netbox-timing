"""What the tests of netbox-timing ask of a row and of a site: validation, imports, exports and requests."""

import csv
import io
import json
from typing import Any

from django.core.exceptions import ValidationError
from django.db.models import Model
from django.test import Client
from django.urls import reverse
from netbox.choices import CSVDelimiterChoices, ImportFormatChoices
from users.models import User


def refusals(instance: Any, **options: Any) -> dict[str, list[str]]:
    """Return every message of ``full_clean()`` by field, or an empty dictionary for an accepted row.

    The options go to ``full_clean()``. Without the constraints only the rules of the plugin answer.
    """
    try:
        instance.full_clean(**options)
    except ValidationError as error:
        return error.message_dict
    return {}


def rule_refusals(instance: Any) -> dict[str, list[str]]:
    """Return the messages of the rules alone, without the checks NetBox makes of unique values."""
    return refusals(instance, validate_unique=False, validate_constraints=False)


class RequestsMixin:
    """Methods that write and read rows through the pages and interfaces of a site."""

    client: Client

    def login_admin(self) -> User:
        """Create a superuser, let the test client act as this user, and return the user."""
        user = User.objects.create_user(username="timing-admin", is_superuser=True)
        self.client.force_login(user)
        return user

    @staticmethod
    def page_url(model: type[Model], name: str, pk: int | None = None) -> str:
        """Return the address of a page of a model; an empty name is the detail page."""
        view = f"plugins:netbox_timing:{model._meta.model_name}" + (f"_{name}" if name else "")
        return reverse(view, args=[] if pk is None else [pk])

    @staticmethod
    def rest_url(model: type[Model], pk: int | None = None) -> str:
        """Return the REST address of a row, or of the list."""
        view = f"plugins-api:netbox_timing-api:{model._meta.model_name}-" + ("list" if pk is None else "detail")
        return reverse(view, args=[] if pk is None else [pk])

    def rest(self, method: str, model: type[Model], data: Any = None, pk: int | None = None) -> Any:
        """Send a request with a JSON body to the REST address of a row or of the list."""
        body = "" if data is None else json.dumps(data)
        return getattr(self.client, method)(self.rest_url(model, pk), data=body, content_type="application/json")

    def graphql(self, query: str) -> dict[str, Any]:
        """Send a GraphQL query and return the whole answer."""
        return self.client.post(
            reverse("graphql"), data=json.dumps({"query": query}), content_type="application/json"
        ).json()

    def import_csv(self, model: type[Model], *lines: str) -> list[str]:
        """Import CSV lines, the header first, and return the messages of a refused import.

        An accepted import, which leads on to the list, returns an empty list.
        """
        response = self.client.post(
            self.page_url(model, "bulk_import"),
            {
                "data": "\n".join(lines),
                "format": ImportFormatChoices.CSV,
                "csv_delimiter": CSVDelimiterChoices.COMMA,
            },
        )
        if response.status_code == 302:
            return []
        if response.status_code != 200:
            raise AssertionError(f"The import answered with status {response.status_code}.")
        messages = [message for found in response.context["form"].errors.values() for message in found]
        if not messages:
            raise AssertionError("The import was refused without a message.")
        return messages

    def export_csv(self, model: type[Model], export: str = "") -> tuple[list[str], list[dict[str, str]]]:
        """Return the header and the rows of a CSV export; ``import`` gives the export for import."""
        response = self.client.get(self.page_url(model, "list"), {"export": export})
        if response.status_code != 200:
            raise AssertionError(f"The export answered with status {response.status_code}.")
        reader = csv.DictReader(io.StringIO(response.content.decode("utf-8-sig")))
        rows = list(reader)
        return list(reader.fieldnames or ()), rows
