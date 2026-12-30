"""Texts that name rows of a plan, once with the domain of every clock and once without it.

The display text of a clock ends with its domain. On a page about one domain that says the same thing
in every line, so such a page takes the short wording. REST and every other place keep the full one.
"""

from collections.abc import Collection
from typing import Any, Self

from ..models import ClockNode, TimingPort, TimingSource


def short_name(value: Any) -> str:
    """Return the text of a value for a page about one domain.

    A clock is named by its device, a port and a source by the device of the clock with the interface
    or the rank. A ``PlanText`` gives its short wording, and any other value its usual text.
    """
    match value:
        case ClockNode():
            return str(value.device)
        case TimingPort():
            return f"{value.clock.device} {value.interface}"
        case TimingSource():
            return f"{value.clock.device} rank {value.rank}"
        case PlanText():
            return value.short
    return str(value)


def _named_clocks(value: Any) -> frozenset[int]:
    """Return the IDs of the clocks that the text of a value names."""
    match value:
        case ClockNode():
            return frozenset({value.pk})
        case TimingPort() | TimingSource():
            return frozenset({value.clock_id})
        case PlanText():
            return value.clock_ids
    return frozenset()


class PlanText(str):
    """A text with the full names of rows that also knows its short wording.

    Attributes:
        short: the same text, with every clock named by its device only.
        clock_ids: the IDs of the clocks that the text names.

    """

    short: str
    clock_ids: frozenset[int]

    @classmethod
    def fill(cls, template: str, **values: Any) -> Self:
        """Return a template with ``%(name)s`` places filled in with rows, texts and numbers."""
        rows = {name: value for name, value in values.items() if not isinstance(value, int)}
        text = cls(template % {**values, **{name: str(value) for name, value in rows.items()}})
        text.short = template % {**values, **{name: short_name(value) for name, value in rows.items()}}
        text.clock_ids = frozenset().union(*(_named_clocks(value) for value in rows.values()))
        return text

    @classmethod
    def list_rows(cls, values: Collection[Any]) -> Self:
        """Return rows and texts as one enumeration."""
        text = cls(", ".join(str(value) for value in values))
        text.short = ", ".join(short_name(value) for value in values)
        text.clock_ids = frozenset().union(*(_named_clocks(value) for value in values))
        return text
