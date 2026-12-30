"""Reading NetBox pages in tests: attribute tables, table rows and messages."""

import re
from html import unescape
from typing import Any

from django.contrib.messages import get_messages
from django.http import HttpResponse
from utilities.testing import TestCase

from netbox_timing.tests.base import TimingObjectsMixin


def text_of(html: str) -> str:
    """Return the text of a piece of HTML with single spaces.

    An icon counts as its title, and a place where a name may break counts as nothing.
    """
    html = html.replace("<wbr>", "")
    html = re.sub(r'<i [^>]*title="([^"]*)"[^>]*>', r" \1 ", html)
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def without_token(response: HttpResponse) -> str:
    """Return the HTML of a page without its CSRF tokens.

    A token is 64 random letters and digits, so a short name can turn up in it by chance.
    """
    return re.sub(r"\b[A-Za-z0-9]{64}\b", "", response.content.decode())


def attributes(response: HttpResponse) -> dict[str, str]:
    """Return the rows of all attribute tables of a detail page, label to value, as text."""
    rows = re.findall(r'<th scope="row"[^>]*>(.*?)</th>\s*<td[^>]*>(.*?)</td>', response.content.decode(), re.S)
    return {text_of(label): text_of(value) for label, value in rows}


def cards(response: HttpResponse) -> dict[str, str]:
    """Return the cards of a page, heading to the HTML up to the next heading."""
    parts = re.split(r"<h2\b[^>]*>(.*?)</h2>", response.content.decode(), flags=re.S)
    return {text_of(heading): body for heading, body in zip(parts[1::2], parts[2::2], strict=True)}


def table_rows(html: str) -> list[list[str]]:
    """Return the body of the first table in a piece of HTML as rows of cell texts."""
    body = re.search(r"<tbody>(.*?)</tbody>", html, re.S)
    if body is None:
        return []
    return [
        [text_of(cell) for cell in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", body[1], re.S)
    ]


class PageTestCase(TimingObjectsMixin, TestCase):
    """A test case with a logged-in user who starts without any permission."""

    def allow(self, *permissions: str) -> None:
        """Give the user permissions of the plugin, named like ``view_clocknode``, on all rows."""
        self.add_permissions(*(name if "." in name else f"netbox_timing.{name}" for name in permissions))

    def allow_all(self) -> None:
        """Make the user a superuser."""
        self.user.is_superuser = True
        self.user.save()

    def page(self, url: str, status: int = 200) -> Any:
        """Return the answer to a GET request and assert its status."""
        response = self.client.get(url)
        self.assertHttpStatus(response, status)
        return response

    def send(self, url: str, data: dict[str, Any] | None = None, status: int = 200) -> Any:
        """Return the answer to a POST request and assert its status."""
        response = self.client.post(url, data or {})
        self.assertHttpStatus(response, status)
        return response

    @staticmethod
    def messages(response: HttpResponse) -> list[str]:
        """Return the messages NetBox shows the user after a request."""
        return [str(message) for message in get_messages(response.wsgi_request)]
