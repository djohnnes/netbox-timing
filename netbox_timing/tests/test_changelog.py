"""Every change of a row of the plugin is written to the change log of NetBox."""

from typing import Any

from core.choices import ObjectChangeActionChoices
from core.models import ObjectChange, ObjectType
from django.urls import reverse
from utilities.testing import post_data

from netbox_timing.choices import RoleChoices
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.tests.pages import PageTestCase


class ChangeLogCase(PageTestCase):
    """Create, change and delete a row on its pages, as a user does."""

    def setUp(self) -> None:
        """Let the user do everything."""
        super().setUp()
        self.allow_all()

    def go_through(
        self, model: Any, data: dict[str, Any], changed: dict[str, Any], filled: dict[str, Any] | None = None
    ) -> None:
        """Create a row, change it and delete it, and assert the three records with the values before and after.

        ``filled`` holds values that the plugin itself fills in when the row is created.
        """
        prefix = f"plugins:netbox_timing:{model._meta.model_name}"
        sent = post_data(data)
        self.send(reverse(f"{prefix}_add"), sent, 302)
        row = model.objects.latest("pk")
        self.send(reverse(f"{prefix}_edit", args=[row.pk]), {**sent, **post_data(changed)}, 302)
        self.send(reverse(f"{prefix}_delete", args=[row.pk]), {"confirm": True}, 302)
        self.assertFalse(model.objects.filter(pk=row.pk).exists())
        records = ObjectChange.objects.filter(
            changed_object_type=ObjectType.objects.get_for_model(model), changed_object_id=row.pk
        ).order_by("pk")
        actions = ObjectChangeActionChoices
        self.assertEqual(
            [record.action for record in records],
            [actions.ACTION_CREATE, actions.ACTION_UPDATE, actions.ACTION_DELETE],
        )
        created, updated, deleted = records
        for record in records:
            self.assertEqual(record.user, self.user)
        stored = {name: getattr(value, "pk", value) for name, value in {**data, **(filled or {})}.items()}
        before = {name: value for name, value in stored.items() if name not in changed}
        self.assertIsNone(created.prechange_data)
        self.assertEqual({name: created.postchange_data[name] for name in stored}, stored)
        self.assertEqual({name: updated.prechange_data[name] for name in stored}, stored)
        after = {**before, **changed}
        self.assertEqual({name: updated.postchange_data[name] for name in after}, after)
        self.assertEqual({name: deleted.prechange_data[name] for name in after}, after)
        self.assertIsNone(deleted.postchange_data)


class TimingDomainChangeLogTest(ChangeLogCase):
    """The change log of a domain."""

    def test_create_update_delete(self) -> None:
        """Creating, changing and deleting a domain each write a record."""
        self.go_through(
            TimingDomain,
            {"name": "Metro", **self.domain_fields(), "description": "First"},
            {"description": "Second", "domain_number": 25},
        )


class ClockNodeChangeLogTest(ChangeLogCase):
    """The change log of a clock."""

    def test_create_update_delete(self) -> None:
        """Creating, changing and deleting a clock each write a record, with the values the plugin fills in."""
        self.go_through(
            ClockNode,
            {
                "device": self.make_device("BC"),
                "domain": self.make_domain(),
                "status": "planned",
                "role": RoleChoices.T_BC,
            },
            {"performance_class": "B"},
            {
                "clock_class": 248,
                "clock_accuracy": 0xFE,
                "offset_scaled_log_variance": 0xFFFF,
                "priority1": 128,
                "priority2": 128,
                "local_priority": 128,
            },
        )


class TimingPortChangeLogTest(ChangeLogCase):
    """The change log of a port."""

    def test_create_update_delete(self) -> None:
        """Creating, changing and deleting a port each write a record, with the values the plugin fills in."""
        clock = self.make_clock(self.make_domain(), "BC", RoleChoices.T_BC)
        self.go_through(
            TimingPort,
            {"clock": clock, "interface": self.make_interface(clock.device, "eth1"), "master_only": False},
            {"delay_asymmetry_ns": -5},
            {
                "local_priority": 128,
                "log_announce_interval": -3,
                "log_sync_interval": -4,
                "log_min_delay_req_interval": -4,
            },
        )


class TimingSourceChangeLogTest(ChangeLogCase):
    """The change log of a source."""

    def test_create_update_delete(self) -> None:
        """Creating, changing and deleting a source each write a record."""
        domain = self.make_domain()
        gm = self.make_clock(domain, "GM", RoleChoices.T_GM)
        clock = self.make_clock(domain, "BC", RoleChoices.T_BC)
        self.go_through(
            TimingSource,
            {
                "clock": clock,
                "rank": 1,
                "port": self.make_port(clock),
                "upstream": self.make_port(gm),
                "link_time_error_ns": 0,
            },
            {"rank": 2, "link_time_error_ns": 7},
        )
