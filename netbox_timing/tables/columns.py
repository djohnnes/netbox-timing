"""Table columns that several tables of netbox-timing use."""

from typing import Any

import django_tables2 as tables
from django.http import HttpRequest

from ..models import TimingPort
from ..utils import format_hex

# What the text of a device needs: its name, or without one its chassis or its device type.
DEVICE_TEXT = ("virtual_chassis", "device_type__manufacturer")
CLOCK_TEXT = ("domain", "device", *(f"device__{path}" for path in DEVICE_TEXT))
PORT_TEXT = ("interface", "clock", *(f"clock__{path}" for path in CLOCK_TEXT))
# What the text of a source needs.
SOURCE_TEXT = ("clock", *(f"clock__{path}" for path in CLOCK_TEXT))


class RelatedRowsAtOnce:
    """Make a table read the related rows of its columns at once, wherever it is shown.

    NetBox does that in its lists. On the pages that change or delete a selection it shows the same
    table without that step, and every row would need several queries of its own.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Create the table, which shows every column at first, and add to its rows what these need."""
        super().__init__(*args, **kwargs)
        self._rows = self.data.data  # type: ignore[attr-defined]
        self._apply_prefetching()  # type: ignore[attr-defined]

    def configure(self, request: HttpRequest) -> None:
        """Set the table up for a list, where NetBox itself reads what the columns chosen by the user need."""
        self.data.data = self._rows  # type: ignore[attr-defined]
        super().configure(request)  # type: ignore[misc]


class RelatedRowColumn(tables.Column):
    """Link to a related row whose text is made of further rows.

    NetBox loads ``prefetch_related`` once for the whole table, so that no row needs a query of its own.
    """

    def __init__(self, relation: str, text_paths: tuple[str, ...], **kwargs: Any) -> None:
        """Take the name of the foreign key and the paths, seen from the related row, that its text reads."""
        super().__init__(linkify=True, **kwargs)
        self.prefetch_related = tuple(f"{relation}__{path}" for path in text_paths)


class PortOfClockColumn(RelatedRowColumn):
    """Link to a port of the clock in the same row by its interface alone; the CSV export keeps the full name."""

    def render(self, value: TimingPort) -> str:
        """Return the name of the interface, because the row names the clock already."""
        return str(value.interface)

    def value(self, value: TimingPort) -> str:
        """Return the full name of the port for the export."""
        return str(value)


class HexColumn(tables.Column):
    """Show a number as in ``0x4E5D``, on the page and in the CSV export."""

    def __init__(self, digits: int, **kwargs: Any) -> None:
        """Take the lowest number of digits after ``0x``."""
        super().__init__(**kwargs)
        self.digits = digits

    def render(self, value: int) -> str:
        """Return the number in hexadecimal notation; NetBox shows an empty value as a dash."""
        return format_hex(value, self.digits)
