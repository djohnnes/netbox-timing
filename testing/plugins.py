"""NetBox settings that enable the plugin in testing/compose.yaml (development and CI only)."""

PLUGINS = ["netbox_timing"]

PLUGINS_CONFIG: dict[str, dict[str, object]] = {"netbox_timing": {}}
