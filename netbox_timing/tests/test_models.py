"""The four data models: fields, bounds, display texts, uniqueness, and the pages and interfaces each model has."""

from collections.abc import Callable
from typing import Any

from dcim.models import Device
from django.apps import apps
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, connection, models, transaction
from django.db.models import Model
from django.test import SimpleTestCase, TestCase
from extras.models import CustomField
from netbox.models import NetBoxModel, PrimaryModel
from tenancy.models import Tenant
from users.models import Owner

from netbox_timing import choices, forms, tables
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.profiles import QUALITY_LEVELS
from netbox_timing.tests.base import TimingObjectsMixin
from netbox_timing.tests.client import RequestsMixin, refusals, rule_refusals
from netbox_timing.tests.pages import attributes, without_token

MODELS: tuple[type[Model], ...] = (TimingDomain, ClockNode, TimingPort, TimingSource)
INT32_MAX = 2147483647
LAB = "ieee1588-ha"  # A profile that checks neither numbers nor attributes.

# The columns of the CSV import of each model.
IMPORT_COLUMNS: dict[type[Model], tuple[str, ...]] = {
    TimingDomain: (
        "name",
        "tenant",
        "profile",
        "domain_number",
        "transport",
        "delay_mechanism",
        "network_limit_ns",
        "dynamic_allowance_ns",
        "synce_option",
        "description",
        "comments",
        "owner",
        "tags",
    ),
    ClockNode: (
        "domain",
        "device",
        "status",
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
        "description",
        "comments",
        "owner",
        "tags",
    ),
    TimingPort: (
        "domain",
        "device",
        "interface",
        "master_only",
        "local_priority",
        "ip_address",
        "multicast_address",
        "log_announce_interval",
        "log_sync_interval",
        "log_min_delay_req_interval",
        "log_min_pdelay_req_interval",
        "delay_asymmetry_ns",
        "synce_enabled",
        "synce_ql_out",
        "synce_ql_in_expected",
        "tags",
    ),
    TimingSource: (
        "domain",
        "device",
        "rank",
        "interface",
        "upstream_device",
        "upstream_interface",
        "link_time_error_ns",
        "tags",
    ),
}


def field_names(model: type[Model]) -> set[str]:
    """Return the names of the fields a model stores."""
    return {field.name for field in model._meta.concrete_fields}


def number_fields(model: type[Model]) -> dict[str, Any]:
    """Return the number fields of a model by name, without its key."""
    return {
        field.name: field
        for field in model._meta.concrete_fields
        if isinstance(field, models.IntegerField) and not field.primary_key
    }


class FieldTestMixin(RequestsMixin, TimingObjectsMixin):
    """Asserts for single fields."""

    def assert_field(self, instance: Any, field: str, accepted: tuple[Any, ...], refused: tuple[Any, ...]) -> None:
        """Assert which values of a field are accepted, stored as given, or refused at that field.

        The instance is stored and gets each value in turn.
        """
        model = type(instance)
        for value in accepted:
            with self.subTest(field=field, accepted=value):  # type: ignore[attr-defined]
                row = model.objects.get(pk=instance.pk)
                setattr(row, field, value)
                self.store(row)
                self.assertEqual(getattr(model.objects.get(pk=row.pk), field), value)  # type: ignore[attr-defined]
        for value in refused:
            with self.subTest(field=field, refused=value):  # type: ignore[attr-defined]
                row = model.objects.get(pk=instance.pk)
                setattr(row, field, value)
                self.assertEqual(set(refusals(row)), {field})  # type: ignore[attr-defined]

    def assert_required(self, model: type[Model], *fields: str) -> None:
        """Assert that an empty new row is refused at exactly these fields."""
        errors = refusals(model())
        self.assertEqual(set(errors), set(fields))  # type: ignore[attr-defined]
        for messages in errors.values():
            self.assertEqual(len(messages), 1)  # type: ignore[attr-defined]


class GeneralTest(FieldTestMixin, TestCase):
    """What the four models have in common."""

    free_rows: dict[type[Model], Any]

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a chain whose last clock can be deleted, and a domain without clocks."""
        cls.domain = cls.make_domain("Metro", description="Core", comments="Ring 1")
        cls.chain = cls.make_chain(cls.domain)
        cls.free_domain = cls.make_domain("Free")
        # Rows that no protected key keeps, so that their delete page opens.
        cls.free_rows = {
            TimingDomain: cls.free_domain,
            ClockNode: cls.chain.clocks[-1],
            TimingPort: cls.chain.sources[4, 1].port,
            TimingSource: cls.chain.sources[4, 1],
        }

    def test_four_models(self) -> None:
        """The plugin has four models and no other."""
        self.assertEqual(set(apps.get_app_config("netbox_timing").get_models()), set(MODELS))
        self.assertEqual(
            {model.__name__ for model in MODELS}, {"TimingDomain", "ClockNode", "TimingPort", "TimingSource"}
        )

    def test_base_classes(self) -> None:
        """Domain and clock are primary models with description, comments and owner; port and source are not."""
        primary = {"description", "comments", "owner"}
        for model in (TimingDomain, ClockNode):
            with self.subTest(model=model):
                self.assertTrue(issubclass(model, PrimaryModel))
                self.assertLessEqual(primary, field_names(model))
        for model in (TimingPort, TimingSource):
            with self.subTest(model=model):
                self.assertTrue(issubclass(model, NetBoxModel))
                self.assertFalse(issubclass(model, PrimaryModel))
                self.assertFalse(primary & field_names(model))

    def test_no_missing_migration(self) -> None:
        """The migrations hold every change of the models."""
        try:
            call_command("makemigrations", "netbox_timing", check_changes=True, dry_run=True, verbosity=0)
        except SystemExit:
            self.fail("A change of the models has no migration.")

    def test_synce_fields_only_on_ports(self) -> None:
        """SyncE is recorded on ports; a domain has only the networking option."""
        found = {(model, name) for model in MODELS for name in field_names(model) if "synce" in name}
        self.assertEqual(
            found,
            {
                (TimingDomain, "synce_option"),
                (TimingPort, "synce_enabled"),
                (TimingPort, "synce_ql_out"),
                (TimingPort, "synce_ql_in_expected"),
            },
        )

    def test_optional_fields_empty_by_default(self) -> None:
        """Every field is optional and empty, except the required ones and those with a default."""
        required: dict[type[Model], set[str]] = {
            TimingDomain: {"name", "profile", "domain_number", "transport", "delay_mechanism"},
            ClockNode: {"device", "domain", "role"},
            TimingPort: {"clock", "interface", "master_only"},
            TimingSource: {"clock", "rank", "port", "upstream"},
        }
        defaults: dict[type[Model], dict[str, Any]] = {
            TimingDomain: {},
            ClockNode: {"status": "planned", "slave_only": False},
            TimingPort: {"synce_enabled": False},
            TimingSource: {},
        }
        of_netbox = {"id", "created", "last_updated", "custom_field_data"}
        for model in MODELS:
            row = model()
            self.assertEqual({name: getattr(row, name) for name in defaults[model]}, defaults[model])
            self.assertEqual(set(refusals(row)), required[model])
            for name in field_names(model) - of_netbox - set(defaults[model]):
                with self.subTest(model=model, field=name):
                    field = model._meta.get_field(name)
                    self.assertEqual(field.blank, name not in required[model])
                    self.assertIn(getattr(row, field.attname), (None, ""))

    def test_names_master_only_and_roles(self) -> None:
        """The port field is named master_only and the telecom clocks have their short names."""
        self.assertEqual({name for name in field_names(TimingPort) if "only" in name}, {"master_only"})
        roles = dict(choices.RoleChoices)
        self.assertEqual(
            {value: str(roles[value]) for value in ("t-gm", "t-bc", "t-tsc", "t-tc")},
            {"t-gm": "T-GM", "t-bc": "T-BC", "t-tsc": "T-TSC", "t-tc": "T-TC"},
        )

    def test_primary_model_fields_everywhere(self) -> None:
        """Description, comments and owner of domain and clock are on the forms, in REST and in GraphQL."""
        self.login_admin()
        owner = Owner.objects.create(name="Timing team")
        rows = {"timing_domain": self.free_domain, "clock_node": self.chain.gm}
        for name, row in rows.items():
            model = type(row)
            with self.subTest(model=model):
                row.description, row.comments, row.owner = "Short text", "Long text", owner
                self.store(row)
                for form in ("Form", "ImportForm", "BulkEditForm"):
                    fields = getattr(forms, model.__name__ + form).base_fields
                    self.assertLessEqual({"description", "comments", "owner"}, set(fields), form)

                data = self.rest("get", model, pk=row.pk).json()
                self.assertEqual(
                    (data["description"], data["comments"], data["owner"]["name"]),
                    ("Short text", "Long text", "Timing team"),
                )
                answer = self.rest("patch", model, {"description": "New", "comments": "", "owner": None}, row.pk)
                self.assertEqual(answer.status_code, 200, answer.content)
                stored = model.objects.values_list("description", "comments", "owner").get(pk=row.pk)
                self.assertEqual(stored, ("New", "", None))

                self.store(row)
                answer = self.graphql(f"{{ {name}(id: {row.pk}) {{ description comments owner {{ name }} }} }}")
                self.assertEqual(
                    answer.get("data"),
                    {name: {"description": "Short text", "comments": "Long text", "owner": {"name": "Timing team"}}},
                    answer,
                )

    def test_port_and_source_display(self) -> None:
        """A port is shown by clock and interface, a source by clock and rank."""
        source = self.chain.sources[2, 1]
        self.assertEqual(str(source.port), "BC1 (Metro) up")
        self.assertEqual(str(source.upstream), "GM (Metro) down")
        self.assertEqual(str(source), "BC1 (Metro) rank 1")
        source.rank = 12
        self.assertEqual(str(source), "BC1 (Metro) rank 12")

    def test_domain_and_clock_display(self) -> None:
        """A domain is shown by its name, a clock by device and domain."""
        self.assertEqual(str(self.domain), "Metro")
        self.assertEqual(str(self.chain.gm), "GM (Metro)")

    def test_every_model_has_every_view(self) -> None:
        """Each model has all pages, the two exports, a REST address and two GraphQL queries."""
        self.login_admin()
        names = {
            TimingDomain: "timing_domain",
            ClockNode: "clock_node",
            TimingPort: "timing_port",
            TimingSource: "timing_source",
        }
        for model, row in self.free_rows.items():
            for page in ("list", "add", "bulk_import"):
                with self.subTest(model=model, page=page):
                    self.assertEqual(self.client.get(self.page_url(model, page)).status_code, 200)
            for page in ("", "edit", "delete"):
                with self.subTest(model=model, page=page or "detail"):
                    self.assertEqual(self.client.get(self.page_url(model, page, row.pk)).status_code, 200)
            for page in ("bulk_edit", "bulk_delete"):
                with self.subTest(model=model, page=page):
                    response = self.client.post(self.page_url(model, page), {"pk": [row.pk]})
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual([listed.pk for listed in response.context["table"].data], [row.pk])
            for export in ("", "import"):
                with self.subTest(model=model, export=export):
                    self.assertEqual(len(self.export_csv(model, export)[1]), model.objects.count())
            with self.subTest(model=model, interface="REST"):
                self.assertEqual(self.rest("get", model).json()["count"], model.objects.count())
                self.assertEqual(self.rest("get", model, pk=row.pk).json()["display"], str(row))
            with self.subTest(model=model, interface="GraphQL"):
                name = names[model]
                answer = self.graphql(f"{{ {name}(id: {row.pk}) {{ id }} {name}_list {{ id }} }}")
                self.assertNotIn("errors", answer)
                self.assertEqual(answer["data"][name], {"id": str(row.pk)})
                self.assertCountEqual(
                    [found["id"] for found in answer["data"][f"{name}_list"]],
                    [str(pk) for pk in model.objects.values_list("pk", flat=True)],
                )

    def test_every_model_export_for_import_columns(self) -> None:
        """The export for import has the columns of the import, custom fields included, and no ID."""
        self.login_admin()
        field = CustomField.objects.create(name="rack_note", type="text")
        field.object_types.set([apps.get_model("core", "ObjectType").objects.get_for_model(model) for model in MODELS])
        for model in MODELS:
            with self.subTest(model=model):
                columns = [*IMPORT_COLUMNS[model], "cf_rack_note"]
                self.assertCountEqual(self.export_csv(model, "import")[0], columns)
                accepted = getattr(forms, f"{model.__name__}ImportForm")().fields
                self.assertLessEqual(set(columns), set(accepted))
                # Nothing that the import reads is missing: what is left does not describe the row.
                self.assertLessEqual(
                    set(accepted) - set(columns), {"id", "changelog_message", "last_updated", "_init_time"}
                )

    def test_every_field_is_a_column(self) -> None:
        """Every stored field and the tags can be chosen as a column of the list."""
        for model in MODELS:
            with self.subTest(model=model):
                table = getattr(tables, f"{model.__name__}Table")
                wanted = (field_names(model) - {"custom_field_data"}) | {"tags"}
                self.assertLessEqual(wanted, set(table.base_columns))
                self.assertLessEqual(wanted, set(table._meta.fields))

    def test_every_model_export_for_import_keeps_every_row(self) -> None:
        """No row is left out, also when its device has no name."""
        self.login_admin()
        nameless = self.make_clock(self.domain, self.make_device(None), "t-bc")
        self.make_source(self.make_port(nameless), self.make_port(self.chain.gm, "spare"))
        for model in MODELS:
            with self.subTest(model=model):
                rows = self.export_csv(model, "import")[1]
                self.assertEqual(len(rows), model.objects.count())
                if model is not TimingDomain:
                    self.assertEqual(sum(row["device"] == "" for row in rows), 1)

    def test_default_columns_link_no_budget(self) -> None:
        """The columns shown at first lead to the row, and no column has a budget result."""
        self.login_admin()
        for model, row in self.free_rows.items():
            with self.subTest(model=model):
                table = getattr(tables, f"{model.__name__}Table")
                self.assertLessEqual(set(table.Meta.default_columns), set(table.base_columns))
                self.assertFalse([name for name in table.base_columns if "budget" in name])
                response = self.client.get(self.page_url(model, "list"))
                self.assertContains(response, f'href="{row.get_absolute_url()}"')


class DomainFieldTest(FieldTestMixin, TestCase):
    """The fields of a timing domain."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a domain whose profile checks nothing, and one with a budget."""
        cls.domain = cls.make_domain("Lab", LAB)
        cls.metro = cls.make_domain("Metro")

    def new(self, profile: str = LAB, **fields: Any) -> TimingDomain:
        """Return a valid domain that is not stored, with these values instead of the usual ones."""
        return TimingDomain(**{"name": "New", **self.domain_fields(profile), **fields})

    def test_name_required(self) -> None:
        """A name has one to a hundred characters."""
        self.assert_field(self.domain, "name", ("N", "N" * 100), ("", "N" * 101, None))
        self.assertEqual(str(self.new(name="Metro north")), "Metro north")

    def test_name_unique(self) -> None:
        """An equal name is refused; one that differs only in case is another name."""
        self.assertEqual(refusals(self.new(name="Lab")), {"name": ["Timing domain with this Name already exists."]})
        for name in ("lab", "LAB"):
            with self.subTest(name=name):
                self.store(self.new(name=name))
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.new(name="Lab").save()
        self.assertEqual(TimingDomain.objects.filter(name__iexact="lab").count(), 3)

    def test_tenant_optional_fk(self) -> None:
        """A domain has no tenant unless one is given."""
        self.assertIsNone(TimingDomain().tenant)
        self.assertIsNone(self.domain.tenant)
        self.assertIs(TimingDomain._meta.get_field("tenant").related_model, Tenant)
        self.assert_field(self.domain, "tenant", (Tenant.objects.create(name="Tenant", slug="tenant"), None), ())

    def test_profile_required(self) -> None:
        """A new domain has no profile and is refused without one."""
        self.assertEqual(TimingDomain().profile, "")
        for value, text in (("", "This field cannot be blank."), (None, "This field cannot be null.")):
            with self.subTest(value=value):
                domain = self.new()
                domain.profile = value
                self.assertEqual(refusals(domain), {"profile": [text]})

    def test_profile_ten_choices(self) -> None:
        """Exactly ten profiles are accepted."""
        profiles = [
            "g8275-1",
            "g8275-2",
            "g8265-1",
            "enterprise",
            "ieee1588-e2e",
            "ieee1588-p2p",
            "ieee1588-ha",
            "smpte-2059-2",
            "ieee-c37-238",
            "ieee-802-1as",
        ]
        self.assertEqual([value for value, _ in TimingDomain._meta.get_field("profile").flatchoices], profiles)
        for profile in profiles:
            with self.subTest(profile=profile):
                self.assertEqual(refusals(self.new(profile)), {})
        for value in ("g8275", "G8275-1", "ieee1588"):
            with self.subTest(refused=value):
                domain = self.new()
                domain.profile = value
                self.assertEqual(refusals(domain), {"profile": [f"Value '{value}' is not a valid choice."]})

    def test_domain_number_bounds(self) -> None:
        """A number is 0 to 255."""
        self.assert_field(self.domain, "domain_number", (0, 255), (-1, 256))

    def test_domain_number_required(self) -> None:
        """A new domain has no number, whatever its profile is, and is refused without one."""
        self.assertIsNone(TimingDomain(profile="g8275-1").domain_number)
        for profile in (LAB, "g8275-1"):
            with self.subTest(profile=profile):
                self.assertEqual(
                    refusals(self.new(profile, domain_number=None)), {"domain_number": ["This field cannot be null."]}
                )

    def test_domain_number_not_unique(self) -> None:
        """Two domains of the same profile can have one number."""
        self.store(self.new("g8275-1", name="Second", domain_number=self.metro.domain_number))
        self.assertEqual(TimingDomain.objects.filter(domain_number=24, profile="g8275-1").count(), 2)

    def test_transport_required_choices(self) -> None:
        """A transport is one of three and has no default."""
        self.assertEqual(TimingDomain().transport, "")
        self.assert_field(
            self.domain, "transport", ("ethernet", "udp-ipv4", "udp-ipv6"), ("", None, "udp", "Ethernet", "otn")
        )

    def test_delay_mechanism_required_choices(self) -> None:
        """A delay mechanism is one of two and has no default."""
        self.assertEqual(TimingDomain().delay_mechanism, "")
        self.assert_field(self.domain, "delay_mechanism", ("e2e", "p2p"), ("", None, "E2E", "none"))

    def assert_limits_stored(self, limit: int, allowance: int) -> None:
        """Assert that a pair of limits is accepted and read back unchanged."""
        self.metro.network_limit_ns, self.metro.dynamic_allowance_ns = limit, allowance
        self.store(self.metro)
        stored = TimingDomain.objects.values_list("network_limit_ns", "dynamic_allowance_ns").get(pk=self.metro.pk)
        self.assertEqual(stored, (limit, allowance))

    def test_budget_limits_smallest_pair(self) -> None:
        """The smallest pair is 2 and 1."""
        self.assert_limits_stored(2, 1)

    def test_budget_limits_largest_pair(self) -> None:
        """The largest pair is the largest 32-bit integer and one less."""
        self.assert_limits_stored(INT32_MAX, INT32_MAX - 1)

    def test_budget_limits_zero_negative_and_too_large_refused(self) -> None:
        """Each of the two limits is refused outside 1 to 2147483647 with a message of its own."""
        low = "Ensure this value is greater than or equal to 1."
        high = f"Ensure this value is less than or equal to {INT32_MAX}."
        pairs = {"network_limit_ns": 1100, "dynamic_allowance_ns": 200}
        for field in pairs:
            for value, text in ((0, low), (-1, low), (INT32_MAX + 1, high)):
                with self.subTest(field=field, value=value):
                    errors = refusals(self.new("g8275-1", **{**pairs, field: value}))
                    self.assertIn(text, errors[field])

    def test_synce_option_choices(self) -> None:
        """The SyncE option is empty or one of two."""
        self.assertIsNone(TimingDomain().synce_option)
        self.assert_field(self.domain, "synce_option", ("option-1", "option-2", None), ("option-3", "1"))

    def test_no_encapsulation_or_one_way_field(self) -> None:
        """No model has a field for the encapsulation of a link or for one-way use, nor any other than these."""
        common = {"id", "created", "last_updated", "custom_field_data"}
        primary = common | {"description", "comments", "owner"}
        self.assertEqual(
            field_names(TimingDomain),
            primary | (set(IMPORT_COLUMNS[TimingDomain]) - {"tags"}),
        )
        self.assertEqual(field_names(ClockNode), primary | (set(IMPORT_COLUMNS[ClockNode]) - {"tags"}))
        self.assertEqual(
            field_names(TimingPort),
            common | {"clock"} | (set(IMPORT_COLUMNS[TimingPort]) - {"domain", "device", "tags"}),
        )
        self.assertEqual(
            field_names(TimingSource), common | {"clock", "rank", "port", "upstream", "link_time_error_ns"}
        )
        self.assertEqual(refusals(self.new("g8275-1", transport="ethernet")), {})


class ClockFieldTest(FieldTestMixin, TestCase):
    """The fields of a clock."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create one clock whose profile checks no attribute and one under G.8275.1."""
        cls.lab = cls.make_domain("Lab", LAB)
        cls.metro = cls.make_domain("Metro")
        cls.device = cls.make_device("Device")
        cls.clock = cls.make_clock(cls.lab, cls.device, "boundary")
        cls.telecom = cls.make_clock(cls.metro, cls.device, "t-bc")

    def test_device_domain_required(self) -> None:
        """A clock needs a device, a domain and a role."""
        self.assert_required(ClockNode, "device", "domain", "role")

    def test_one_clock_per_device_and_domain(self) -> None:
        """A device has one clock in each of several domains, and a domain clocks on several devices."""
        text = "The device already has a clock in this domain."
        self.assertEqual(refusals(ClockNode(device=self.device, domain=self.lab, role="ordinary")), {"device": [text]})
        self.make_clock(self.make_domain("Third", LAB), self.device, "ordinary")
        self.make_clock(self.lab, "Device 2", "ordinary")
        self.assertEqual((self.device.timing_clocks.count(), self.lab.clocks.count()), (3, 2))

    def test_str(self) -> None:
        """A clock is shown by its device and domain."""
        self.assertEqual(str(self.clock), "Device (Lab)")
        self.assertEqual(self.rest_display(self.clock), "Device (Lab)")

    def rest_display(self, clock: ClockNode) -> str:
        """Return the display text of a clock in the REST API."""
        self.login_admin()
        return self.rest("get", ClockNode, pk=clock.pk).json()["display"]

    def test_status(self) -> None:
        """A new clock is planned; three states exist."""
        self.assertEqual(ClockNode().status, "planned")
        clock = self.make_clock(self.lab, "Free running", "grandmaster")
        self.assert_field(clock, "status", ("active", "decommissioning", "planned"), ("", None, "offline"))

    def test_role_required_choices(self) -> None:
        """A role is one of fourteen and has no default."""
        self.assertEqual(ClockNode().role, "")
        self.assertEqual(
            [value for value, _ in ClockNode._meta.get_field("role").flatchoices],
            [
                "t-gm",
                "t-bc",
                "t-tsc",
                "t-tc",
                "t-bc-p",
                "t-bc-a",
                "t-tsc-p",
                "t-tsc-a",
                "packet-master",
                "packet-slave",
                "grandmaster",
                "ordinary",
                "boundary",
                "transparent",
            ],
        )
        self.assert_field(self.clock, "role", ("ordinary", "boundary"), ("", None, "T-GM", "master"))

    def test_slave_only_default(self) -> None:
        """A new clock is not slave only."""
        self.assertIs(ClockNode().slave_only, False)
        self.assertIs(self.clock.slave_only, False)

    def test_slave_only_only_ordinary(self) -> None:
        """Only an ordinary clock can be slave only."""
        text = "Only a clock with the role Ordinary can be set to slave only."
        roles = {
            "g8275-1": ("t-gm", "t-bc", "t-tsc", "t-tc"),
            "g8275-2": ("t-bc-p", "t-bc-a", "t-tsc-p", "t-tsc-a"),
            "g8265-1": ("packet-master", "packet-slave"),
            LAB: ("grandmaster", "ordinary", "boundary", "transparent"),
        }
        self.assertEqual(sum(len(names) for names in roles.values()), 14)
        device = self.make_device("Another")
        for profile, names in roles.items():
            domain = self.make_domain(f"Slave {profile}", profile)
            for role in names:
                with self.subTest(role=role):
                    clock = ClockNode(device=device, domain=domain, role=role, slave_only=True)
                    self.assertEqual(refusals(clock), {} if role == "ordinary" else {"slave_only": [text]})
                    clock.slave_only = False
                    self.assertEqual(refusals(clock), {})

    def test_primary_reference_choices(self) -> None:
        """A reference is empty or one of five."""
        self.assertIsNone(ClockNode().primary_reference)
        self.assert_field(
            self.clock,
            "primary_reference",
            ("prtc-a", "prtc-b", "eprtc", "gnss", "other", None),
            ("prtc", "PRTC-A", "gps"),
        )

    def test_quality_bounds(self) -> None:
        """Class and accuracy are 0 to 255, the variance is 0 to 65535, and each can be empty."""
        self.assert_field(self.clock, "clock_class", (0, 255, None), (-1, 256))
        self.assert_field(self.clock, "clock_accuracy", (0, 255, None), (-1, 256))
        self.assert_field(self.clock, "offset_scaled_log_variance", (0, 65535, None), (-1, 65536))

    def store_quality(self) -> ClockNode:
        """Store a clock with an accuracy and a variance that need their leading digits."""
        self.clock.clock_accuracy, self.clock.offset_scaled_log_variance = 0x0A, 0x0B5D
        return self.store(self.clock)

    def test_hex_display(self) -> None:
        """The table and the detail page show accuracy and variance in hexadecimal with all their digits."""
        self.login_admin()
        clock = self.store_quality()
        self.assertEqual((clock.clock_accuracy_hex, clock.offset_scaled_log_variance_hex), ("0x0A", "0x0B5D"))
        empty = self.make_clock(self.lab, "Empty", "boundary")
        self.assertEqual((empty.clock_accuracy_hex, empty.offset_scaled_log_variance_hex), ("", ""))
        row = tables.ClockNodeTable(ClockNode.objects.filter(pk=clock.pk)).rows[0]
        self.assertIn("0x0A", str(row.get_cell("clock_accuracy")))
        self.assertIn("0x0B5D", str(row.get_cell("offset_scaled_log_variance")))
        response = self.client.get(self.page_url(ClockNode, "", clock.pk))
        self.assertIn("0x0A", without_token(response))
        self.assertContains(response, "0x0B5D")

    def test_priority_bounds(self) -> None:
        """The priorities are 0 to 255, the local priority is 1 to 255."""
        self.assert_field(self.clock, "priority1", (0, 255, None), (-1, 256))
        self.assert_field(self.clock, "priority2", (0, 255, None), (-1, 256))
        self.assert_field(self.telecom, "local_priority", (1, 255), (0, 256))
        self.telecom.local_priority = None
        self.assertEqual(refusals(self.telecom), {})

    def test_performance_class_choices(self) -> None:
        """A performance class is empty or one of four letters."""
        self.assertIsNone(ClockNode().performance_class)
        self.assert_field(self.telecom, "performance_class", ("A", "B", "C", "D", None), ("E", "a"))

    def test_holdover_spec_text(self) -> None:
        """The holdover specification is free text of up to 200 characters and kept as written."""
        self.assertEqual(ClockNode().holdover_spec, "")
        self.assert_field(self.clock, "holdover_spec", ("1.5 µs for 4 h", "x" * 200, ""), ("x" * 201,))

    def test_no_holdover_class_field(self) -> None:
        """One field holds a clock class, and the only field about holdover is a text."""
        names = field_names(ClockNode)
        self.assertEqual({name for name in names if "clock_class" in name}, {"clock_class"})
        self.assertEqual({name for name in names if "holdover" in name}, {"holdover_spec"})
        self.assertIsInstance(ClockNode._meta.get_field("holdover_spec"), models.CharField)

    def test_unnamed_device_display(self) -> None:
        """A clock of a device without a name shows the text NetBox shows for the device."""
        device = self.make_device(None)
        clock = self.make_clock(self.lab, device, "boundary")
        text = str(Device.objects.get(pk=device.pk))
        self.assertIn("Device Type 1", text)
        self.assertEqual(str(clock), f"{text} (Lab)")
        self.assertEqual(self.rest_display(clock), f"{text} (Lab)")

    def test_hex_input(self) -> None:
        """The form and the CSV import read decimal and hexadecimal numbers."""
        self.login_admin()
        fields = {"device": self.device.pk, "domain": self.lab.pk, "status": "planned", "role": "boundary"}
        for accuracy, variance, expected in (
            ("0x21", "0x4E5D", (0x21, 0x4E5D)),
            ("0X2a", "0xffff", (0x2A, 0xFFFF)),
            ("33", "20061", (33, 20061)),
        ):
            with self.subTest(way="form", accuracy=accuracy):
                data = {**fields, "clock_accuracy": accuracy, "offset_scaled_log_variance": variance}
                response = self.client.post(self.page_url(ClockNode, "edit", self.clock.pk), data)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(self.quality(), expected)
            ClockNode.objects.filter(pk=self.clock.pk).update(clock_accuracy=None, offset_scaled_log_variance=None)
            with self.subTest(way="CSV", accuracy=accuracy):
                messages = self.import_csv(
                    ClockNode,
                    "id,clock_accuracy,offset_scaled_log_variance",
                    f"{self.clock.pk},{accuracy},{variance}",
                )
                self.assertEqual(messages, [])
                self.assertEqual(self.quality(), expected)
        for accuracy in ("0x100", "21h", "0xZZ"):
            with self.subTest(refused=accuracy):
                messages = self.import_csv(ClockNode, "id,clock_accuracy", f"{self.clock.pk},{accuracy}")
                self.assertTrue(messages[0].startswith("Record 1 clock_accuracy: "), messages)
                self.assertEqual(self.quality(), (33, 20061))

    def quality(self) -> tuple[int | None, int | None]:
        """Return the stored accuracy and variance of the clock."""
        return ClockNode.objects.values_list("clock_accuracy", "offset_scaled_log_variance").get(pk=self.clock.pk)

    def test_hex_output(self) -> None:
        """The CSV exports write hexadecimal numbers, the REST API integers."""
        self.login_admin()
        clock = self.store_quality()
        data = self.rest("get", ClockNode, pk=clock.pk).json()
        self.assertEqual((data["clock_accuracy"], data["offset_scaled_log_variance"]), (0x0A, 0x0B5D))
        row = next(row for row in self.export_csv(ClockNode)[1] if row["ID"] == str(clock.pk))
        self.assertEqual((row["Clock accuracy"], row["Offset scaled log variance"]), ("0x0A", "0x0B5D"))
        row = next(row for row in self.export_csv(ClockNode, "import")[1] if row["domain"] == "Lab")
        self.assertEqual((row["clock_accuracy"], row["offset_scaled_log_variance"]), ("0x0A", "0x0B5D"))

    def test_stored_classes(self) -> None:
        """The performance classes are stored as single capital letters."""
        self.assertEqual(choices.PerformanceClassChoices.values(), ["A", "B", "C", "D"])
        self.login_admin()
        response = self.rest("patch", ClockNode, {"performance_class": "C"}, self.telecom.pk)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(ClockNode.objects.values_list("performance_class", flat=True).get(pk=self.telecom.pk), "C")

    def test_device_domain_refused(self) -> None:
        """A second clock is refused by the rule itself, by REST with a message, and by the database."""
        clock = ClockNode(device=self.device, domain=self.lab, role="ordinary")
        text = "The device already has a clock in this domain."
        self.assertEqual(rule_refusals(clock), {"device": [text]})
        self.login_admin()
        response = self.rest("post", ClockNode, {"device": self.device.pk, "domain": self.lab.pk, "role": "ordinary"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"device": [text]})
        with self.assertRaises(IntegrityError), transaction.atomic():
            clock.save()
        self.assertEqual(ClockNode.objects.count(), 2)

    def test_csv_update_without_other_column(self) -> None:
        """An update by ID with the domain alone or the device alone is refused with a message."""
        self.login_admin()
        third = self.make_clock(self.make_domain("Third", LAB), self.device, "boundary")
        second = self.make_clock(self.lab, "Device 2", "boundary")
        text = "The device already has a clock in this domain."
        for clock, column, value in ((third, "domain", "Lab"), (second, "device", "Device")):
            with self.subTest(column=column):
                messages = self.import_csv(ClockNode, f"id,{column}", f"{clock.pk},{value}")
                self.assertEqual(len(messages), 1)
                self.assertTrue(messages[0].startswith("Record 1 "), messages)
                self.assertTrue(messages[0].endswith(f"device: {text}"), messages)
                self.assertEqual(getattr(ClockNode.objects.get(pk=clock.pk), column), getattr(clock, column))


class PortFieldTest(FieldTestMixin, TestCase):
    """The fields of a timing port."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a port in a domain that checks nothing and one under G.8275.1, on one interface."""
        cls.lab = cls.make_domain("Lab", LAB, synce_option="option-1")
        cls.metro = cls.make_domain("Metro")
        cls.device = cls.make_device("Device")
        cls.interface = cls.make_interface(cls.device, "eth1")
        cls.clock = cls.make_clock(cls.lab, cls.device, "boundary")
        cls.telecom = cls.make_clock(cls.metro, cls.device, "t-bc")
        cls.port = cls.make_port(cls.clock, cls.interface)

    def test_required(self) -> None:
        """A port needs a clock, an interface and a yes or no for master only."""
        self.assert_required(TimingPort, "clock", "interface", "master_only")

    def test_unique_together(self) -> None:
        """A clock has one port on an interface and others on other interfaces."""
        self.assertTrue(refusals(TimingPort(clock=self.clock, interface=self.interface, master_only=False)))
        self.make_port(self.clock, "eth2")
        self.assertEqual(self.clock.ports.count(), 2)

    def test_interface_shared_between_domains(self) -> None:
        """Clocks of two domains have ports on one interface."""
        self.make_port(self.telecom, self.interface)
        self.assertCountEqual([port.clock for port in self.interface.timing_ports.all()], [self.clock, self.telecom])

    def test_cascade_with_clock(self) -> None:
        """A deleted clock takes its ports along and no others."""
        kept = self.make_port(self.telecom, self.interface)
        self.make_port(self.clock, "eth2")
        self.clock.delete()
        self.assertEqual(list(TimingPort.objects.all()), [kept])

    def test_master_only_required_rest(self) -> None:
        """A REST create without master only is refused at that field."""
        self.login_admin()
        data: dict[str, Any] = {"clock": self.telecom.pk, "interface": self.interface.pk}
        response = self.rest("post", TimingPort, data)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"master_only": ["This field is required."]})
        for value in (True, False):
            with self.subTest(value=value):
                response = self.rest("post", TimingPort, {**data, "master_only": value})
                self.assertEqual(response.status_code, 201, response.content)
                port = TimingPort.objects.get(clock=self.telecom)
                self.assertIs(port.master_only, value)
                port.delete()

    def test_master_only_required_csv(self) -> None:
        """A CSV row without the column or with an empty cell is refused at that field."""
        self.login_admin()
        for lines in (
            ("domain,device,interface", "Metro,Device,eth1"),
            ("domain,device,interface,master_only", "Metro,Device,eth1,"),
        ):
            with self.subTest(header=lines[0]):
                messages = self.import_csv(TimingPort, *lines)
                self.assertEqual(len(messages), 1)
                self.assertTrue(messages[0].startswith("Record 1 "), messages)
                self.assertIn("master_only: ", messages[0])
                self.assertFalse(self.telecom.ports.exists())
        for word, value in (("true", True), ("false", False)):
            with self.subTest(value=word):
                header = "domain,device,interface,master_only"
                self.assertEqual(self.import_csv(TimingPort, header, f"Metro,Device,eth1,{word}"), [])
                port = self.telecom.ports.get()
                self.assertIs(port.master_only, value)
                port.delete()

    def test_no_model_default(self) -> None:
        """A new port has neither yes nor no, and neither validation nor the database takes that."""
        self.assertFalse(TimingPort._meta.get_field("master_only").has_default())
        port = TimingPort(clock=self.telecom, interface=self.interface)
        self.assertIsNone(port.master_only)
        self.assertEqual(set(refusals(port)), {"master_only"})
        with self.assertRaises(IntegrityError), transaction.atomic():
            port.save()

    def test_local_priority_profiles(self) -> None:
        """A local priority of 1 to 255 is accepted under G.8275.1 and G.8275.2 only."""
        roles = {"g8275-1": "t-bc", "g8275-2": "t-bc-p", "g8265-1": "packet-slave"}
        for profile, domain in self.make_domain_per_profile().items():
            clock = self.make_clock(domain, f"Clock {profile}", roles.get(profile, "boundary"))
            port = self.make_port(clock)
            if profile in ("g8275-1", "g8275-2"):
                self.assert_field(port, "local_priority", (1, 128, 255), (0, 256))
            else:
                self.assert_field(port, "local_priority", (None,), (1, 128, 255))

    def test_local_priority_filled(self) -> None:
        """An empty local priority is 128 after a save, also for a T-TC; a given one stays."""
        partial = self.make_domain("Partial", "g8275-2")
        for number, (domain, role) in enumerate(
            ((self.metro, "t-gm"), (self.metro, "t-tc"), (partial, "t-gm"), (partial, "t-tsc-p"))
        ):
            clock = self.make_clock(domain, f"Clock {number}", role)
            interface = self.make_interface(clock.device, "eth1")
            for given, expected in ((None, 128), (7, 7), (128, 128)):
                with self.subTest(profile=domain.profile, role=role, given=given):
                    master_only = domain is partial and role == "t-gm"
                    port = TimingPort(clock=clock, interface=interface, master_only=master_only, local_priority=given)
                    port.save()
                    self.assertEqual(TimingPort.objects.get(pk=port.pk).local_priority, expected)
                    port.delete()
        port = self.make_port(self.clock, "eth2")
        self.assertIsNone(TimingPort.objects.get(pk=port.pk).local_priority)

    def test_ip_only_udp(self) -> None:
        """An address is optional and accepted with the two UDP transports only."""
        self.assertIsNone(TimingPort().ip_address)
        addresses = {
            "udp-ipv4": self.make_address(self.interface, "192.0.2.1/32"),
            "udp-ipv6": self.make_address(self.interface, "2001:db8::1/128"),
        }
        for transport, address in addresses.items():
            clock = self.make_clock(self.make_domain(transport, LAB, transport=transport), self.device, "boundary")
            self.assert_field(self.make_port(clock, self.interface), "ip_address", (address, None), ())
        self.assertEqual(self.lab.transport, "ethernet")
        self.assert_field(self.port, "ip_address", (None,), tuple(addresses.values()))

    def test_multicast_choices_profile(self) -> None:
        """One of two addresses, written with hyphens, under G.8275.1 only; none is the default."""
        both = ("01-80-C2-00-00-0E", "01-1B-19-00-00-00")
        self.assertIsNone(TimingPort().multicast_address)
        port = self.make_port(self.telecom, self.interface)
        self.assertIsNone(TimingPort.objects.get(pk=port.pk).multicast_address)
        self.assert_field(
            port, "multicast_address", (*both, None), ("01:80:C2:00:00:0E", "01-80-c2-00-00-0e", "01-00-5E-00-01-81")
        )
        self.assert_field(self.port, "multicast_address", (None,), both)
        partial = self.make_clock(self.make_domain("Partial", "g8275-2"), self.device, "t-bc-p")
        self.assert_field(self.make_port(partial, self.interface), "multicast_address", (None,), both)

    def test_log_interval_bounds(self) -> None:
        """Each of the four intervals is empty or -128 to 127."""
        peer = self.make_clock(self.make_domain("Peer", LAB, delay_mechanism="p2p"), self.device, "boundary")
        peer_port = self.make_port(peer, self.interface)
        for port, field in (
            (self.port, "log_announce_interval"),
            (self.port, "log_sync_interval"),
            (self.port, "log_min_delay_req_interval"),
            (peer_port, "log_min_pdelay_req_interval"),
        ):
            self.assertIsNone(getattr(port, field))
            self.assert_field(port, field, (-128, 0, 127, None), (-129, 128))

    def test_asymmetry_signed_and_help(self) -> None:
        """The asymmetry is a signed 32-bit integer, and its help text says which sign means what."""
        self.assert_field(
            self.port,
            "delay_asymmetry_ns",
            (-INT32_MAX - 1, -1, 0, INT32_MAX, None),
            (-INT32_MAX - 2, INT32_MAX + 1),
        )
        self.assertIn(
            "positive when the path from the timeTransmitter to the timeReceiver is the longer one",
            str(TimingPort._meta.get_field("delay_asymmetry_ns").help_text),
        )

    def test_synce_defaults(self) -> None:
        """SyncE is off and both levels are empty on a new port."""
        port = TimingPort()
        self.assertIs(port.synce_enabled, False)
        self.assertEqual((port.synce_ql_out, port.synce_ql_in_expected), (None, None))
        self.port.synce_enabled = True
        self.store(self.port)
        for field in ("synce_ql_out", "synce_ql_in_expected"):
            self.assert_field(self.port, field, ("prc", "dnu", None), ("st4", "PRC"))

    def test_any_interface_type(self) -> None:
        """A port stands on an interface of any type."""
        for type_name in ("1000base-t", "virtual", "bridge", "lag", "ieee802.11ax", "other"):
            with self.subTest(type=type_name):
                interface = self.make_interface(self.device, f"if-{type_name}", type_name)
                self.assertEqual(self.make_port(self.clock, interface).interface.type, type_name)

    def test_clock_interface_refused(self) -> None:
        """A second port is refused by the rule itself, by REST with a message, and by the database."""
        port = TimingPort(clock=self.clock, interface=self.interface, master_only=True)
        self.assertTrue(rule_refusals(port))
        self.login_admin()
        data = {"clock": self.clock.pk, "interface": self.interface.pk, "master_only": True}
        response = self.rest("post", TimingPort, data)
        self.assertEqual(response.status_code, 400)
        self.assertTrue(response.json())
        with self.assertRaises(IntegrityError), transaction.atomic():
            port.save()
        self.assertEqual(TimingPort.objects.count(), 1)

    def test_csv_update_without_other_column(self) -> None:
        """An update by ID with the interface alone, or the clock's device alone, is refused with a message."""
        self.login_admin()
        second = self.make_port(self.clock, "eth2")
        # A clock on another member of the chassis whose port stands on an interface of the first member.
        member = self.make_device("Member")
        self.make_chassis("Chassis", self.device, member)
        distant = self.make_port(self.make_clock(self.lab, member, "boundary"), self.make_interface(member, "eth3"))
        self.make_port(self.clock, "eth4")
        for port, column, value in ((second, "interface", "eth1"), (distant, "interface", "eth4")):
            with self.subTest(port=str(port)):
                messages = self.import_csv(TimingPort, f"id,{column}", f"{port.pk},{value}")
                self.assertEqual(len(messages), 1)
                self.assertTrue(messages[0].startswith("Record 1 "), messages)
                self.assertNotIn("Unrecognized header", messages[0])
                self.assertEqual(TimingPort.objects.get(pk=port.pk).interface, port.interface)


class QualityLevelTest(SimpleTestCase):
    """The SyncE quality levels of the two networking options."""

    LABELS = {value: str(label) for value, label in choices.QualityLevelChoices.CHOICES}

    def test_option_1_order(self) -> None:
        """Option 1 has nine levels, best first."""
        values = ("eprtc", "prtc", "eprc", "prc", "ssu-a", "ssu-b", "esec", "sec", "dnu")
        self.assertEqual(QUALITY_LEVELS["option-1"], values)
        self.assertEqual(
            [self.LABELS[value] for value in values],
            ["ePRTC", "PRTC", "ePRC", "PRC", "SSU-A", "SSU-B", "eSEC", "SEC", "DNU"],
        )

    def test_option_2_order(self) -> None:
        """Option 2 has thirteen levels, best first."""
        values = (
            "eprtc",
            "prtc",
            "eprc",
            "prs",
            "stu",
            "st2",
            "tnc",
            "st3e",
            "esec",
            "st3",
            "smc",
            "prov",
            "dus",
        )
        self.assertEqual(QUALITY_LEVELS["option-2"], values)
        self.assertEqual(
            [self.LABELS[value] for value in values],
            ["ePRTC", "PRTC", "ePRC", "PRS", "STU", "ST2", "TNC", "ST3E", "eSEC", "ST3", "SMC", "PROV", "DUS"],
        )

    def test_no_st4_no_ssm(self) -> None:
        """There is no ST4, no third option, and no field for the code on the wire."""
        self.assertEqual(set(QUALITY_LEVELS), {"option-1", "option-2"})
        self.assertEqual(choices.SynceOptionChoices.values(), ["option-1", "option-2"])
        self.assertEqual(len(self.LABELS), 18)
        self.assertEqual(set(self.LABELS), {level for levels in QUALITY_LEVELS.values() for level in levels})
        self.assertNotIn("st4", self.LABELS)
        self.assertFalse([name for model in MODELS for name in field_names(model) if "ssm" in name])


class SourceFieldTest(FieldTestMixin, TestCase):
    """The fields of a timing source."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a clock with the ranks 1 and 2 and its upstream."""
        cls.domain = cls.make_domain("Lab", LAB)
        cls.upstream = cls.make_clock(cls.domain, "Upstream", "boundary")
        cls.clock = cls.make_clock(cls.domain, "Clock", "boundary")
        cls.sending = cls.make_port(cls.upstream)
        cls.receiving = cls.make_port(cls.clock)
        cls.first = cls.make_source(cls.receiving, cls.sending, rank=1)
        cls.second = cls.make_source(cls.receiving, cls.sending, rank=2)

    def ranks(self) -> tuple[int, ...]:
        """Return the stored ranks of the first and the second source."""
        return tuple(TimingSource.objects.get(pk=row.pk).rank for row in (self.first, self.second))

    def test_required(self) -> None:
        """A source needs its clock, a rank and both ports."""
        self.assert_required(TimingSource, "clock", "rank", "port", "upstream")

    def test_cascade_clock(self) -> None:
        """A deleted clock takes its sources along; the upstream clock stays."""
        self.clock.delete()
        self.assertEqual(TimingSource.objects.count(), 0)
        self.assertEqual(list(TimingPort.objects.all()), [self.sending])

    def test_cascade_port(self) -> None:
        """A deleted receiving port takes the sources on it along and no others."""
        other = self.make_source(self.make_port(self.clock, "eth2"), self.sending, rank=3)
        self.receiving.delete()
        self.assertEqual(list(TimingSource.objects.all()), [other])
        self.assertTrue(ClockNode.objects.filter(pk=self.clock.pk).exists())

    def test_rank_minimum(self) -> None:
        """A rank is 1 or higher."""
        self.assert_field(self.second, "rank", (2, 3), (0, -1, None))
        self.first.delete()
        self.assert_field(self.second, "rank", (1,), (0,))

    def test_rank_unique(self) -> None:
        """A rank is used once for a clock; another clock has its own."""
        self.assertTrue(refusals(self.source(rank=2)))
        self.assertEqual(refusals(self.source(rank=3)), {})
        third = self.make_port(self.make_clock(self.domain, "Third", "boundary"))
        self.assertEqual(self.make_source(third, self.sending, rank=1).rank, 1)

    def source(self, **fields: Any) -> TimingSource:
        """Return a source of the clock that is not stored."""
        return TimingSource(clock=self.clock, port=self.receiving, upstream=self.sending, **fields)

    @staticmethod
    def check_constraints() -> None:
        """Let the database check deferred constraints now, as it does at the end of a transaction."""
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
            cursor.execute("SET CONSTRAINTS ALL DEFERRED")

    def test_rank_exchange_in_transaction(self) -> None:
        """The database lets two ranks be exchanged and refuses an equal rank that is left at the end."""
        with transaction.atomic():
            TimingSource.objects.filter(pk=self.first.pk).update(rank=2)
            TimingSource.objects.filter(pk=self.second.pk).update(rank=1)
            self.check_constraints()
        self.assertEqual(self.ranks(), (2, 1))
        with self.assertRaises(IntegrityError), transaction.atomic():
            TimingSource.objects.filter(pk=self.first.pk).update(rank=1)
            self.check_constraints()
        self.assertEqual(self.ranks(), (2, 1))

    def test_bulk_update_swap_refused(self) -> None:
        """A REST bulk update that exchanges two ranks is refused and changes nothing."""
        self.login_admin()
        swap = [{"id": self.first.pk, "rank": 2}, {"id": self.second.pk, "rank": 1}]
        response = self.rest("patch", TimingSource, swap)
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(self.ranks(), (1, 2))
        # The same request with ranks that are free is accepted.
        response = self.rest("patch", TimingSource, [{"id": self.second.pk, "rank": 7}])
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.ranks(), (1, 7))

    def test_csv_update_swap_refused(self) -> None:
        """An import by ID that exchanges two ranks is refused at its first record and changes nothing."""
        self.login_admin()
        messages = self.import_csv(TimingSource, "id,rank", f"{self.first.pk},2", f"{self.second.pk},1")
        self.assertEqual(len(messages), 1)
        self.assertTrue(messages[0].startswith("Record 1 "), messages)
        self.assertEqual(self.ranks(), (1, 2))

    def test_rank_upper_bound(self) -> None:
        """The highest rank is 2147483647; one more is refused with a message in every way in."""
        self.assert_field(self.second, "rank", (INT32_MAX,), (INT32_MAX + 1,))
        self.login_admin()
        response = self.rest("patch", TimingSource, {"rank": INT32_MAX + 1}, self.first.pk)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(set(response.json()), {"rank"})
        messages = self.import_csv(TimingSource, "id,rank", f"{self.first.pk},{INT32_MAX + 1}")
        self.assertTrue(messages[0].startswith("Record 1 rank: "), messages)
        self.assertEqual(self.ranks(), (1, INT32_MAX))

    def test_upstream_required(self) -> None:
        """The upstream is a timing port and is needed."""
        self.assertIs(TimingSource._meta.get_field("upstream").related_model, TimingPort)
        source = TimingSource(clock=self.clock, port=self.receiving, rank=3)
        self.assertEqual(refusals(source), {"upstream": ["This field cannot be null."]})
        source.upstream = self.sending
        self.assertEqual(refusals(source), {})

    def test_transparent_hop(self) -> None:
        """A transparent clock is an upstream and has a source of its own, under both kinds of profile."""
        lab: dict[str, Any] = {"reference": None, "performance_class": None}
        for domain, roles, options in (
            (self.make_domain("Metro"), ("t-gm", "t-tc", "t-tsc"), {}),
            (self.domain, ("grandmaster", "transparent", "ordinary"), lab),
        ):
            with self.subTest(profile=domain.profile):
                names = tuple(f"{role} hop" for role in roles)
                plan = self.make_chain(domain, names=names, roles=roles, **options)
                hop = plan.clocks[1]
                self.assertEqual(hop.sources.get().upstream.clock, plan.gm)
                self.assertEqual(plan.sources[3, 1].upstream.clock, hop)

    def test_link_error(self) -> None:
        """The link error is empty, which means not known, or zero and more."""
        self.assertIsNone(TimingSource().link_time_error_ns)
        self.assert_field(self.first, "link_time_error_ns", (0, 1, None), (-1,))

    def test_link_error_32_bit(self) -> None:
        """The link error is at most 2147483647."""
        self.assert_field(self.first, "link_time_error_ns", (INT32_MAX,), (INT32_MAX + 1,))

    def test_same_port_and_upstream_twice(self) -> None:
        """Two sources of a clock name the same two ports."""
        self.assertEqual(
            list(self.clock.sources.values_list("rank", "port", "upstream")),
            [(rank, self.receiving.pk, self.sending.pk) for rank in (1, 2)],
        )

    def test_used_rank_refused(self) -> None:
        """A rank in use is refused by the rule itself, by REST with a message, and by the database."""
        self.assertTrue(rule_refusals(self.source(rank=2)))
        self.login_admin()
        data = {"clock": self.clock.pk, "port": self.receiving.pk, "upstream": self.sending.pk, "rank": 2}
        response = self.rest("post", TimingSource, data)
        self.assertEqual(response.status_code, 400)
        self.assertTrue(response.json())
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.source(rank=2).save()
            self.check_constraints()
        self.assertEqual(TimingSource.objects.count(), 2)

    def test_csv_update_without_clock_column(self) -> None:
        """An update by ID with the rank alone is refused when the rank is in use, and accepted when it is free."""
        self.login_admin()
        messages = self.import_csv(TimingSource, "id,rank", f"{self.second.pk},1")
        self.assertEqual(len(messages), 1)
        self.assertTrue(messages[0].startswith("Record 1 "), messages)
        self.assertEqual(self.ranks(), (1, 2))
        self.assertEqual(self.import_csv(TimingSource, "id,rank", f"{self.second.pk},5"), [])
        self.assertEqual(self.ranks(), (1, 5))

    def test_csv_rank_exchange_refused(self) -> None:
        """An exchange is refused as a whole, also when an earlier record alone could be stored."""
        self.login_admin()
        third = self.make_source(self.receiving, self.sending, rank=3)
        messages = self.import_csv(
            TimingSource,
            "id,rank,link_time_error_ns",
            f"{third.pk},4,10",
            f"{self.second.pk},1,10",
            f"{self.first.pk},2,10",
        )
        self.assertEqual(len(messages), 1)
        self.assertTrue(messages[0].startswith("Record 2 "), messages)
        self.assertEqual(self.ranks(), (1, 2))
        stored = TimingSource.objects.values_list("rank", "link_time_error_ns").get(pk=third.pk)
        self.assertEqual(stored, (3, None))


class CleanTest(TimingObjectsMixin, TestCase):
    """The rules sit in ``clean()`` of the models."""

    def assert_change_refused(self, rule: str, instance: Any, change: Callable[[Any], None]) -> None:
        """Assert that a row is valid, and that the rules alone refuse it after one change."""
        with self.subTest(rule=rule):
            row = instance if instance.pk is None else type(instance).objects.get(pk=instance.pk)
            self.assertEqual(refusals(row), {})
            change(row)
            row.clean_fields()
            with self.assertRaises(ValidationError):
                row.clean()
            self.assertTrue(refusals(row))

    def test_each_rule_refused_by_full_clean(self) -> None:
        """One change of a valid row breaks each of the rules 1 to 13."""
        domain = self.make_domain("Metro", synce_option="option-1")
        plan = self.make_chain(domain, active=True)
        gm, first, _, last = plan.clocks
        planned_gm = self.make_clock(domain, "Planned GM", "t-gm", primary_reference="gnss")
        # Two planned clocks: "left" follows "right" at rank 1, "right" may follow "left" at rank 2 only.
        left, right, third = (self.make_clock(domain, name, "t-bc") for name in ("Left", "Right", "Third"))
        forth = self.make_source(self.make_port(left, "up"), self.make_port(right, "down"), rank=1)
        back = self.make_source(self.make_port(right, "up"), self.make_port(left, "down"), rank=2)
        idle = self.make_port(left, "idle")
        third_port = self.make_port(third, "up")

        def values(**fields: Any) -> Callable[[Any], None]:
            """Return a change that sets these fields."""

            def change(row: Any) -> None:
                """Set the fields of one row."""
                for name, value in fields.items():
                    setattr(row, name, value)

            return change

        for rule, instance, change in (
            ("1", domain, values(domain_number=44)),
            ("2 role", last, values(role="packet-slave")),
            ("2 ports", left, values(device=self.make_device("Free"))),
            ("3", last, values(priority2=128)),
            ("4", gm, values(performance_class="A")),
            ("5", last, values(primary_reference="gnss")),
            ("6 interface", idle, values(interface=self.make_interface(gm.device, "foreign"))),
            ("6 master only", plan.sources[4, 1].port, values(master_only=True)),
            ("7", idle, values(log_announce_interval=0)),
            ("8", idle, values(synce_ql_out="prc")),
            ("9", forth, values(upstream=idle)),
            ("10", back, values(rank=1)),
            ("11 port", forth.port, values(interface=self.make_interface(left.device, "free"))),
            ("11 source", forth, values(clock=third, port=third_port)),
            ("12 clock", planned_gm, values(status="active")),
            ("12 source", plan.sources[2, 1], values(upstream=self.make_port(planned_gm, "down"))),
            ("13", gm, values(status="planned")),
        ):
            self.assert_change_refused(rule, instance, change)
        self.assertEqual(first.sources.get().upstream.clock, gm)


class LabelTest(FieldTestMixin, TestCase):
    """Choices have fixed names, and files have the stored values."""

    rows: tuple[Any, ...]
    LABELS: dict[Any, dict[str, str]] = {
        choices.ProfileChoices: {
            "g8275-1": "G.8275.1",
            "g8275-2": "G.8275.2",
            "g8265-1": "G.8265.1",
            "enterprise": "Enterprise (RFC 9760)",
            "ieee1588-e2e": "IEEE 1588 end-to-end",
            "ieee1588-p2p": "IEEE 1588 peer-to-peer",
            "ieee1588-ha": "IEEE 1588 high accuracy",
            "smpte-2059-2": "SMPTE ST 2059-2",
            "ieee-c37-238": "IEEE C37.238",
            "ieee-802-1as": "IEEE 802.1AS",
        },
        choices.TransportChoices: {
            "ethernet": "Ethernet",
            "udp-ipv4": "UDP over IPv4",
            "udp-ipv6": "UDP over IPv6",
        },
        choices.DelayMechanismChoices: {"e2e": "E2E", "p2p": "P2P"},
        choices.RoleChoices: {
            "t-gm": "T-GM",
            "t-bc": "T-BC",
            "t-tsc": "T-TSC",
            "t-tc": "T-TC",
            "t-bc-p": "T-BC-P",
            "t-bc-a": "T-BC-A",
            "t-tsc-p": "T-TSC-P",
            "t-tsc-a": "T-TSC-A",
            "packet-master": "Packet master",
            "packet-slave": "Packet slave",
            "grandmaster": "Grandmaster",
            "ordinary": "Ordinary",
            "boundary": "Boundary",
            "transparent": "Transparent",
        },
        choices.ClockStatusChoices: {
            "planned": "Planned",
            "active": "Active",
            "decommissioning": "Decommissioning",
        },
        choices.PrimaryReferenceChoices: {
            "prtc-a": "PRTC-A",
            "prtc-b": "PRTC-B",
            "eprtc": "ePRTC",
            "gnss": "GNSS",
            "other": "Other",
        },
        choices.SynceOptionChoices: {"option-1": "Option 1", "option-2": "Option 2"},
        choices.PerformanceClassChoices: {"A": "A", "B": "B", "C": "C", "D": "D"},
        choices.MulticastAddressChoices: {
            "01-80-C2-00-00-0E": "01-80-C2-00-00-0E",
            "01-1B-19-00-00-00": "01-1B-19-00-00-00",
        },
        choices.QualityLevelChoices: {
            "eprtc": "ePRTC",
            "prtc": "PRTC",
            "eprc": "ePRC",
            "prc": "PRC",
            "ssu-a": "SSU-A",
            "ssu-b": "SSU-B",
            "esec": "eSEC",
            "sec": "SEC",
            "dnu": "DNU",
            "prs": "PRS",
            "stu": "STU",
            "st2": "ST2",
            "tnc": "TNC",
            "st3e": "ST3E",
            "st3": "ST3",
            "smc": "SMC",
            "prov": "PROV",
            "dus": "DUS",
        },
    }
    # The fields of each model that hold a choice.
    CHOICE_FIELDS = {
        TimingDomain: {
            "profile": choices.ProfileChoices,
            "transport": choices.TransportChoices,
            "delay_mechanism": choices.DelayMechanismChoices,
            "synce_option": choices.SynceOptionChoices,
        },
        ClockNode: {
            "status": choices.ClockStatusChoices,
            "role": choices.RoleChoices,
            "primary_reference": choices.PrimaryReferenceChoices,
            "performance_class": choices.PerformanceClassChoices,
        },
        TimingPort: {
            "multicast_address": choices.MulticastAddressChoices,
            "synce_ql_out": choices.QualityLevelChoices,
            "synce_ql_in_expected": choices.QualityLevelChoices,
        },
    }

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a domain, a clock and a port in which every choice field has a value."""
        cls.domain = cls.make_domain("Metro", synce_option="option-1")
        cls.clock = cls.make_clock(cls.domain, "Clock", "t-bc", primary_reference="prtc-b", performance_class="C")
        cls.port = cls.make_port(
            cls.clock,
            multicast_address="01-1B-19-00-00-00",
            synce_enabled=True,
            synce_ql_out="ssu-a",
            synce_ql_in_expected="esec",
        )
        cls.rows = (cls.domain, cls.clock, cls.port)

    def test_labels_and_colours(self) -> None:
        """Forms, tables and detail pages show the names; the statuses have their colours."""
        for choice_set, labels in self.LABELS.items():
            with self.subTest(choices=choice_set.__name__):
                self.assertEqual({value: str(label) for value, label in choice_set}, labels)
        self.assertEqual(
            choices.ClockStatusChoices.colors, {"planned": "cyan", "active": "green", "decommissioning": "yellow"}
        )
        for status, colour in choices.ClockStatusChoices.colors.items():
            self.assertEqual(ClockNode(status=status).get_status_color(), colour)

        self.login_admin()
        for row in self.rows:
            model = type(row)
            form = getattr(forms, f"{model.__name__}Form")()
            table = getattr(tables, f"{model.__name__}Table")(model.objects.all())
            detail = self.client.get(self.page_url(model, "", row.pk))
            for field, choice_set in self.CHOICE_FIELDS[model].items():
                with self.subTest(model=model, field=field):
                    labels = self.LABELS[choice_set]
                    offered = {value: str(label) for value, label in form.fields[field].choices if value}
                    self.assertEqual(offered, labels)
                    label = labels[getattr(row, field)]
                    self.assertIn(label, str(table.rows[0].get_cell(field)))
                    self.assertIn(label, attributes(detail).values())

    def test_export_for_import_writes_stored_values(self) -> None:
        """The export for import has the stored values and not the names."""
        self.login_admin()
        for row in self.rows:
            model = type(row)
            exported = self.export_csv(model, "import")[1]
            self.assertEqual(len(exported), 1)
            for field in self.CHOICE_FIELDS[model]:
                with self.subTest(model=model, field=field):
                    self.assertEqual(exported[0][field], getattr(row, field))


class UniquenessTest(FieldTestMixin, TestCase):
    """The four pairs of fields that no two rows share."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create two clocks of a chassis, with ports and sources whose pairs differ."""
        cls.domain = cls.make_domain("Lab", LAB)
        cls.one, cls.two = cls.make_device("One"), cls.make_device("Two")
        cls.make_chassis("Chassis", cls.one, cls.two)
        cls.clock = cls.make_clock(cls.domain, cls.one, "boundary")
        cls.other = cls.make_clock(cls.domain, cls.two, "boundary")
        cls.port = cls.make_port(cls.clock, "one-1")
        cls.second = cls.make_port(cls.clock, "one-2")
        cls.distant = cls.make_port(cls.other, "two-1")
        cls.first_source = cls.make_source(cls.port, cls.distant, rank=1)
        cls.second_source = cls.make_source(cls.port, cls.distant, rank=2)

    @staticmethod
    def copy_with(row: Any, field: str, value: Any) -> Any:
        """Return a new row with the values of a stored one and one other value."""
        copy = type(row)()
        for copied in row._meta.concrete_fields:
            if not copied.primary_key:
                setattr(copy, copied.attname, getattr(row, copied.attname))
        setattr(copy, field, value)
        return copy

    def test_all_four_refused_by_full_clean(self) -> None:
        """Each pair is refused by a query of the rule, without the check NetBox makes of a constraint."""
        free_device = self.make_device("Free")
        free_interface = self.make_interface(self.one, "one-3")
        for name, row, field, used, free in (
            ("device and domain", self.other, "device", self.one, free_device),
            ("clock and interface", self.second, "interface", self.port.interface, free_interface),
            ("interface and domain", self.distant, "interface", self.port.interface, free_interface),
            ("clock and rank", self.second_source, "rank", 1, 3),
        ):
            with self.subTest(pair=name):
                self.assertEqual(refusals(self.copy_with(row, field, free)), {})
                for errors in (
                    rule_refusals(self.copy_with(row, field, used)),
                    refusals(self.copy_with(row, field, used)),
                ):
                    messages = [message for found in errors.values() for message in found]
                    self.assertTrue(messages)
                    self.assertTrue(all(messages))

    def test_all_four_csv_update_without_other_column(self) -> None:
        """Each pair is refused with a message when an update by ID has one of the two columns only."""
        self.login_admin()
        lone = self.make_clock(self.domain, "Lone", "boundary")
        unused = self.make_port(self.other, "two-2")
        for name, row, column, value in (
            ("device and domain", lone, "device", "One"),
            ("clock and interface", self.second, "interface", "one-1"),
            ("interface and domain", unused, "interface", "one-1"),
            ("clock and rank", self.second_source, "rank", "1"),
        ):
            with self.subTest(pair=name):
                messages = self.import_csv(type(row), f"id,{column}", f"{row.pk},{value}")
                self.assertEqual(len(messages), 1)
                self.assertTrue(messages[0].startswith("Record 1 "), messages)
                self.assertNotIn("Unrecognized header", messages[0])
                stored = type(row).objects.get(pk=row.pk)
                self.assertEqual(getattr(stored, column), getattr(row, column))

    def test_database_constraints_exist(self) -> None:
        """The database guards three of the four pairs; the fourth needs the domain of the clock."""
        for model, columns in (
            (ClockNode, ["device_id", "domain_id"]),
            (TimingPort, ["clock_id", "interface_id"]),
            (TimingSource, ["clock_id", "rank"]),
        ):
            with self.subTest(model=model), connection.cursor() as cursor:
                found = connection.introspection.get_constraints(cursor, model._meta.db_table)
                unique = [entry["columns"] for entry in found.values() if entry["unique"] and not entry["primary_key"]]
                self.assertEqual(unique, [columns])


class NumberRangeTest(TimingObjectsMixin, TestCase):
    """The database holds every number that validation accepts."""

    RANGES = {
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
            "delay_asymmetry_ns": (-INT32_MAX - 1, INT32_MAX),
        },
        TimingSource: {"rank": (1, INT32_MAX), "link_time_error_ns": (0, INT32_MAX)},
    }

    def test_every_number_field_holds_its_range(self) -> None:
        """The lowest and the highest value of each field are read back unchanged, and the next ones are refused."""
        self.make_chain(self.make_domain(), names=("GM", "TSC"), roles=("t-gm", "t-tsc"))
        for model in MODELS:
            fields = number_fields(model)
            self.assertEqual(set(fields), set(self.RANGES[model]))
            row = model.objects.first()
            for name, (lowest, highest) in self.RANGES[model].items():
                with self.subTest(model=model, field=name):
                    for value in (lowest, highest):
                        fields[name].run_validators(value)
                        with transaction.atomic():
                            model.objects.filter(pk=row.pk).update(**{name: value})
                        self.assertEqual(getattr(model.objects.get(pk=row.pk), name), value)
                    for value in (lowest - 1, highest + 1):
                        with self.assertRaises(ValidationError):
                            fields[name].run_validators(value)
