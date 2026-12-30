"""How the pages of netbox-timing name rows, and when they offer the button Activate."""

import re
from typing import Any

from django import template
from django.db.models import Model
from django.template.context import Context
from django.utils.html import conditional_escape, format_html
from django.utils.safestring import SafeString, mark_safe
from django.utils.translation import gettext as _

from ..analysis.warnings import TimingWarning
from ..analysis.wording import PlanText, short_name
from ..choices import ClockStatusChoices
from ..models import ClockNode, TimingDomain, TimingPort

register = template.Library()

# The cell with the name of a column in the table "Field Options" of NetBox's import page.
_COLUMN_CELL = re.compile(r'(<td class="font-monospace[^"]*">)([^<]*)(</td>)')


@register.filter
def breakable(value: Any) -> SafeString:
    """Return a name as HTML that a browser may break after an underscore or a slash.

    By itself it breaks a line only at spaces and hyphens. The name is escaped unless it is safe already.
    """
    return mark_safe(re.sub(r"([_/]+)(?=[^_/])", r"\1<wbr>", conditional_escape(value)))  # noqa: S308


@register.filter
def breakable_columns(html: SafeString) -> SafeString:
    """Return the content of NetBox's import page with breakable names in the table of the columns."""
    return mark_safe(  # noqa: S308
        _COLUMN_CELL.sub(lambda cell: f"{cell[1]}{breakable(mark_safe(cell[2]))}{cell[3]}", html)  # noqa: S308
    )


@register.filter
def short(value: Any) -> str:
    """Return a row or a text of the analyses with every clock named by its device only."""
    return short_name(value)


@register.filter
def short_link(row: Model | None) -> str | SafeString:
    """Return a link to a row whose text names the clock by its device only, or an empty text without a row."""
    if row is None:
        return ""
    return format_html('<a href="{}">{}</a>', row.get_absolute_url(), short_name(row))


@register.filter
def concerned_rows(warning: TimingWarning) -> list[dict[str, Any]]:
    """Return the rows a warning is about, each with a label and the part of its name the message leaves out.

    A source comes with the ports at its two ends and not with their clocks. The device of a port is
    given only when the message does not name its clock.
    """
    message = warning.message
    named = message.clock_ids if isinstance(message, PlanText) else frozenset()

    def port_line(label: str, port: TimingPort) -> dict[str, Any]:
        """Return the line of one port."""
        text = str(port.interface) if port.clock_id in named else short_name(port)
        return {"label": label, "text": text, "row": port}

    if warning.source is not None:
        source = warning.source
        rank = _("rank %(rank)d") % {"rank": source.rank}
        return [
            {"label": _("Source"), "text": rank, "row": source},
            port_line(_("Receiving port"), source.port),
            port_line(_("Upstream port"), source.upstream),
        ]
    if warning.ports:
        return [port_line(_("Port"), port) for port in warning.ports]
    return [{"label": _("Clock"), "text": short_name(clock), "row": clock} for clock in warning.clocks]


@register.simple_tag(takes_context=True)
def offers_activate(context: Context, domain: TimingDomain) -> bool:
    """Return True when the domain has a planned clock that the user may view, and the user may change clocks."""
    user = context["request"].user
    if not user.has_perms(("netbox_timing.view_clocknode", "netbox_timing.change_clocknode")):
        return False
    planned = ClockNode.objects.restrict(user, "view").filter(domain=domain, status=ClockStatusChoices.PLANNED)
    return planned.exists()
