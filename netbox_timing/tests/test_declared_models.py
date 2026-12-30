"""What the four models declare beyond their fields: bounds, copied fields, order, constraints and relations."""

from typing import Any

from core.models import ObjectType
from django.db import transaction
from django.db.models import Deferrable, UniqueConstraint
from django.test import SimpleTestCase, TestCase
from extras.choices import CustomFieldTypeChoices
from extras.models import CustomField
from utilities.exceptions import AbortRequest

from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.tests.base import TimingObjectsMixin

INT32_MAX = 2147483647
# Number field -> lowest and highest value it accepts.
BOUNDS: dict[Any, dict[str, tuple[int, int]]] = {
    TimingDomain: {
        "domain_number": (0, 255),
        "network_limit_ns": (1, INT32_MAX),
        "dynamic_allowance_ns": (1, INT32_MAX),
    },
    ClockNode: {
        "clock_class": (0, 255),
        "clock_accuracy": (0, 255),
        "offset_scaled_log_variance": (0, 65535),
        "priority1": (0, 255),
        "priority2": (0, 255),
        "local_priority": (1, 255),
    },
    TimingPort: {
        "local_priority": (1, 255),
        "log_announce_interval": (-128, 127),
        "log_sync_interval": (-128, 127),
        "log_min_delay_req_interval": (-128, 127),
        "log_min_pdelay_req_interval": (-128, 127),
        "delay_asymmetry_ns": (-2147483648, INT32_MAX),
    },
    TimingSource: {"rank": (1, INT32_MAX), "link_time_error_ns": (0, INT32_MAX)},
}
# The fields NetBox copies when a user clones a row.
CLONED: dict[Any, tuple[str, ...]] = {
    TimingDomain: (
        "tenant",
        "profile",
        "domain_number",
        "transport",
        "delay_mechanism",
        "network_limit_ns",
        "dynamic_allowance_ns",
        "synce_option",
    ),
    ClockNode: (
        "domain",
        "role",
        "slave_only",
        "primary_reference",
        "clock_class",
        "clock_accuracy",
        "offset_scaled_log_variance",
        "priority1",
        "priority2",
        "local_priority",
        "performance_class",
        "holdover_spec",
    ),
    TimingPort: (
        "clock",
        "master_only",
        "local_priority",
        "multicast_address",
        "log_announce_interval",
        "log_sync_interval",
        "log_min_delay_req_interval",
        "log_min_pdelay_req_interval",
        "delay_asymmetry_ns",
        "synce_enabled",
        "synce_ql_out",
        "synce_ql_in_expected",
    ),
    TimingSource: ("clock", "port", "upstream"),
}
# The models of which a list without rows says that a row is needed first.
NEEDED_FIRST: dict[Any, tuple[str, ...]] = {
    TimingDomain: (),
    ClockNode: ("netbox_timing.TimingDomain", "dcim.Device"),
    TimingPort: ("netbox_timing.ClockNode", "dcim.Interface"),
    TimingSource: ("netbox_timing.TimingPort",),
}
ORDER: dict[Any, tuple[str, ...]] = {
    TimingDomain: ("name",),
    ClockNode: ("domain", "device", "pk"),
    TimingPort: ("clock", "interface", "pk"),
    TimingSource: ("clock", "rank", "pk"),
}
# Constraint -> its fields and whether it is checked at the end of the transaction.
UNIQUE: dict[Any, dict[str, tuple[tuple[str, ...], Any]]] = {
    TimingDomain: {},
    ClockNode: {"netbox_timing_clocknode_unique_device_domain": (("device", "domain"), None)},
    TimingPort: {"netbox_timing_timingport_unique_clock_interface": (("clock", "interface"), None)},
    TimingSource: {"netbox_timing_timingsource_unique_clock_rank": (("clock", "rank"), Deferrable.DEFERRED)},
}
# Foreign key -> name under which the related row lists the rows that point at it.
RELATED_NAMES: dict[Any, dict[str, str]] = {
    TimingDomain: {"tenant": "timing_domains"},
    ClockNode: {"device": "timing_clocks", "domain": "clocks"},
    TimingPort: {"clock": "ports", "interface": "timing_ports", "ip_address": "timing_ports"},
    TimingSource: {"clock": "sources", "port": "sources", "upstream": "downstream_sources"},
}


class DeclaredModelsTest(SimpleTestCase):
    """What NetBox and the database read from the model classes."""

    def test_bounds_of_numbers(self) -> None:
        """Every number field accepts its lowest and highest value and names no other limit."""
        for model, bounds in BOUNDS.items():
            for name, expected in bounds.items():
                with self.subTest(model=model.__name__, field=name):
                    limits = [(rule.code, rule.limit_value) for rule in model._meta.get_field(name).validators]
                    self.assertCountEqual(limits, [("min_value", expected[0]), ("max_value", expected[1])])

    def test_cloned_fields_and_needed_models(self) -> None:
        """A clone copies the planned values, and an empty list names the models that are needed first."""
        for model, expected in CLONED.items():
            with self.subTest(model=model.__name__):
                self.assertEqual(model.clone_fields, expected)
                self.assertEqual(tuple(getattr(model, "prerequisite_models", ())), NEEDED_FIRST[model])

    def test_order_and_constraints(self) -> None:
        """Rows have a fixed order, and the database keeps the three pairs unique under stable names."""
        for model, expected in ORDER.items():
            with self.subTest(model=model.__name__):
                self.assertEqual(tuple(model._meta.ordering), expected)
                unique = {
                    rule.name: (rule.fields, rule.deferrable)
                    for rule in model._meta.constraints
                    if isinstance(rule, UniqueConstraint)
                }
                self.assertEqual(unique, UNIQUE[model])

    def test_names_of_domains_are_unique(self) -> None:
        """The name of a domain is declared as unique."""
        self.assertIs(TimingDomain._meta.get_field("name").unique, True)

    def test_names_of_relations(self) -> None:
        """Rows are reached from the row they point at under the documented names."""
        for model, expected in RELATED_NAMES.items():
            with self.subTest(model=model.__name__):
                found = {name: model._meta.get_field(name).remote_field.related_name for name in expected}
                self.assertEqual(found, expected)


class SavedFieldsTest(TimingObjectsMixin, TestCase):
    """What ``save()`` and ``delete()`` hand on and give back."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a domain with a clock and its port."""
        cls.domain = cls.make_domain("Metro")
        cls.clock = cls.make_clock(cls.domain, "Cellar", "t-bc")
        cls.port = cls.make_port(cls.clock, "up")

    def test_only_named_and_filled_fields_are_stored(self) -> None:
        """With ``update_fields``, the named fields and the values filled in are stored, and nothing else."""
        clock_fields = {"clock_class": None, "holdover_spec": "4 h"}
        port_fields = {"local_priority": None, "delay_asymmetry_ns": 5}
        for row, changes, named, stored in (
            (self.clock, clock_fields, "description", {"clock_class": 248, "holdover_spec": ""}),
            (self.port, port_fields, "master_only", {"local_priority": 128, "delay_asymmetry_ns": None}),
        ):
            with self.subTest(model=type(row).__name__):
                # The filled field is empty in the database too, as on a row from an earlier time.
                filled = next(iter(changes))
                type(row)._default_manager.filter(pk=row.pk).update(**{filled: None})
                for name, value in changes.items():
                    setattr(row, name, value)
                row.save(update_fields=[named])
                row.refresh_from_db()
                self.assertEqual({name: getattr(row, name) for name in stored}, stored)

    def test_every_field_is_stored_without_a_choice(self) -> None:
        """Without ``update_fields``, every changed field is stored."""
        self.clock.holdover_spec = "4 h"
        self.clock.save()
        self.port.delay_asymmetry_ns = 5
        self.port.save()
        self.clock.refresh_from_db()
        self.port.refresh_from_db()
        self.assertEqual((self.clock.holdover_spec, self.port.delay_asymmetry_ns), ("4 h", 5))

    def test_delete_tells_what_was_deleted(self) -> None:
        """Deleting a row returns the number of deleted rows by model, as Django does."""
        for row, label in (
            (self.port, "netbox_timing.TimingPort"),
            (self.clock, "netbox_timing.ClockNode"),
            (self.domain, "netbox_timing.TimingDomain"),
        ):
            with self.subTest(model=label):
                count, by_model = row.delete()
                self.assertGreaterEqual(count, 1)
                self.assertEqual(by_model[label], 1)

    def test_missing_required_value_is_reported_by_its_field(self) -> None:
        """A row without a required value is refused with a message at that field, not with an error of a rule."""
        chain = self.make_chain(self.make_domain("Ring"), ("Roof", "Attic"), ("t-gm", "t-bc"))
        rows: dict[Any, tuple[str, ...]] = {
            self.domain: ("profile", "domain_number", "transport", "delay_mechanism"),
            self.clock: ("device", "domain", "status", "role"),
            self.port: ("clock", "interface", "master_only"),
            chain.sources[2, 1]: ("clock", "rank", "port", "upstream"),
        }
        for row, names in rows.items():
            for name in names:
                with self.subTest(model=type(row).__name__, field=name):
                    empty = type(row).objects.get(pk=row.pk)
                    setattr(empty, name, None)
                    yes_or_no = name == "master_only"
                    self.assert_refused(empty, "must be either True or False" if yes_or_no else "cannot be null", name)

    def test_empty_values_are_filled_before_they_are_judged(self) -> None:
        """``full_clean()`` alone fills the empty values, so that a form shows and judges what will be stored."""
        self.clock.clock_class = None
        self.clock.full_clean()
        self.assertEqual(self.clock.clock_class, 248)
        self.port.local_priority = self.port.log_sync_interval = None
        self.port.full_clean()
        self.assertEqual((self.port.local_priority, self.port.log_sync_interval), (128, -4))


class RefusedOnSaveTest(TimingObjectsMixin, TestCase):
    """What the models refuse beside the rules that ``full_clean()`` checks."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a planned chain of three clocks and an active one of two."""
        cls.planned = cls.make_chain(cls.make_domain("Metro"), ("Roof", "Cellar", "Attic"), ("t-gm", "t-bc", "t-bc"))
        cls.active = cls.make_chain(cls.make_domain("Ring"), ("Tower", "Vault"), ("t-gm", "t-bc"), active=True)

    def test_wrong_value_of_a_custom_field(self) -> None:
        """NetBox's own checks are made for every model, such as the one for the values of custom fields."""
        source = self.planned.sources[2, 1]
        floor = CustomField.objects.create(name="floor", type=CustomFieldTypeChoices.TYPE_INTEGER)
        floor.object_types.set(ObjectType.objects.get_for_model(model) for model in ORDER)
        for row in (self.planned.domain, source.clock, source.port, source):
            with self.subTest(model=type(row).__name__):
                row.custom_field_data = {"floor": "cellar"}
                self.assert_refused(row, "Invalid value for custom field 'floor'")

    def test_save_judges_again(self) -> None:
        """A row that is saved without ``full_clean()`` is refused when it breaks a rule that reads other rows."""
        first, second = self.planned.sources[2, 1], self.planned.sources[3, 1]
        supplied = self.active.sources[2, 1]
        back = self.make_port(second.clock, "back")
        cases: tuple[tuple[Any, str, Any, str], ...] = (
            (self.planned.domain, "profile", "g8275-2", "The profile cannot change while the domain has clocks."),
            (first.clock, "status", "active", "upstream"),
            (first.port, "master_only", True, "source"),
            (first, "upstream", back, "loop"),
            (supplied, "rank", 2, "The clock of this source is active and has to stay supplied."),
        )
        for original, name, value, text in cases:
            with self.subTest(model=type(original).__name__, field=name):
                row = type(original).objects.get(pk=original.pk)
                stored = getattr(row, name)
                setattr(row, name, value)
                with self.assertRaises(AbortRequest) as caught:
                    row.save()
                self.assertIn(text, str(caught.exception))
                self.assertEqual(getattr(type(row).objects.get(pk=row.pk), name), stored)

    def test_primary_source_of_an_active_clock_is_kept(self) -> None:
        """The rank 1 source of an active clock without a reference cannot be deleted; that of a planned one can."""
        with self.assertRaises(AbortRequest), transaction.atomic():
            self.active.sources[2, 1].delete()
        self.assertTrue(TimingSource.objects.filter(pk=self.active.sources[2, 1].pk).exists())
        self.planned.sources[3, 1].delete()
        self.assertFalse(TimingSource.objects.filter(clock=self.planned.clocks[2]).exists())
