"""The menu of netbox-timing; NetBox reads ``menu``."""

from django.utils.translation import gettext_lazy as _
from netbox.plugins import PluginMenu, PluginMenuButton, PluginMenuItem


def _entry(model: str, text: str) -> PluginMenuItem:
    """Return the entry that leads to the list of a model, with buttons to add and to import rows."""
    permission = f"netbox_timing.add_{model}"
    return PluginMenuItem(
        link=f"plugins:netbox_timing:{model}_list",
        link_text=text,
        permissions=[f"netbox_timing.view_{model}"],
        buttons=(
            PluginMenuButton(
                link=f"plugins:netbox_timing:{model}_add",
                title=_("Add"),
                icon_class="mdi mdi-plus-thick",
                permissions=[permission],
            ),
            PluginMenuButton(
                link=f"plugins:netbox_timing:{model}_bulk_import",
                title=_("Import"),
                icon_class="mdi mdi-upload",
                permissions=[permission],
            ),
        ),
    )


menu = PluginMenu(
    label=_("Network timing"),
    groups=(
        (
            _("Timing plan"),
            (
                _entry("timingdomain", _("Timing domains")),
                _entry("clocknode", _("Clocks")),
                _entry("timingport", _("Ports")),
                _entry("timingsource", _("Sources")),
            ),
        ),
    ),
    icon_class="mdi mdi-clock-outline",
)
