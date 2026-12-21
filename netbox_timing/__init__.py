"""NetBox plugin OPL-02: Network timing: PTP and SyncE.

NetBox reads the object named ``config`` when the module is listed in ``PLUGINS``.
See https://docs.netbox.dev/en/stable/plugins/development/ for the attributes used here.
"""

from netbox.plugins import PluginConfig

__version__ = "0.1.0.dev0"


class NetboxTimingConfig(PluginConfig):
    """Plugin configuration of netbox-timing (OPL-02)."""

    name = "netbox_timing"
    verbose_name = "Network timing: PTP and SyncE"
    description = "Network timing: PTP and SyncE (OPL-02 of the OPL NetBox plugins)"
    version = __version__
    author = "David Johnnes"
    base_url = "timing"
    min_version = "4.7.0"
    max_version = "4.7.99"
    required_settings: list[str] = []
    default_settings: dict[str, object] = {}


config = NetboxTimingConfig
