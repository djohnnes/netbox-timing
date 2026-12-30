"""The plugin configuration loads in NetBox and declares the supported NetBox range."""

from django.apps import apps
from django.conf import settings
from django.test import SimpleTestCase
from netbox.plugins import PluginConfig
from netbox.registry import registry

import netbox_timing


class PluginConfigTest(SimpleTestCase):
    """NetBox has loaded netbox_timing through its PluginConfig."""

    def test_plugin_is_enabled(self) -> None:
        """The module is listed in PLUGINS and in NetBox's registry of installed plugins."""
        self.assertIn("netbox_timing", settings.PLUGINS)
        self.assertIn("netbox_timing", registry["plugins"]["installed"])

    def test_app_config_is_the_plugin_config(self) -> None:
        """Django's app registry holds the plugin's own PluginConfig class."""
        app_config = apps.get_app_config("netbox_timing")
        self.assertIsInstance(app_config, PluginConfig)
        self.assertIs(type(app_config), netbox_timing.config)

    def test_declared_attributes(self) -> None:
        """Name, version and base URL are declared as documented."""
        app_config = apps.get_app_config("netbox_timing")
        self.assertEqual(app_config.name, "netbox_timing")
        self.assertEqual(app_config.version, netbox_timing.__version__)
        self.assertEqual(app_config.base_url, "timing")

    def test_version_range(self) -> None:
        """The plugin declares the NetBox releases 4.7.0 to 4.7.99."""
        app_config = apps.get_app_config("netbox_timing")
        self.assertEqual(app_config.min_version, "4.7.0")
        self.assertEqual(app_config.max_version, "4.7.99")
