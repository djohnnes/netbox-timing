"""NetBox plugin for network timing: PTP and SyncE.

NetBox reads the object named ``config`` when the module is listed in ``PLUGINS``.
See https://docs.netbox.dev/en/stable/plugins/development/ for the attributes used here.
"""

from netbox.plugins import PluginConfig

__version__ = "0.1.0.dev0"

# The page that describes the models; the Help button of their forms opens the section of the model.
MODEL_DOCS_URL = "https://github.com/djohnnes/netbox-timing/blob/main/docs/models.md"


class NetboxTimingConfig(PluginConfig):
    """Plugin configuration of netbox-timing."""

    name = "netbox_timing"
    verbose_name = "Network timing: PTP and SyncE"
    description = "Network timing: PTP and SyncE"
    version = __version__
    author = "David Johnnes"
    base_url = "timing"
    min_version = "4.7.0"
    max_version = "4.7.99"
    required_settings: list[str] = []
    default_settings: dict[str, object] = {}

    def ready(self) -> None:
        """Register the parts of the plugin with NetBox and connect the receiver that protects primary sources."""
        super().ready()

        from django.db.models.signals import pre_delete

        from .models import TimingSource
        from .signals import protect_primary_source

        pre_delete.connect(
            protect_primary_source, sender=TimingSource, dispatch_uid="netbox_timing.protect_primary_source"
        )


config = NetboxTimingConfig
