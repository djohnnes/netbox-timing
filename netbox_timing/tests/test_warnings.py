"""The warnings about a plan: when each is raised, and that none of them ever refuses a write."""

from typing import Any

from circuits.models import (
    Provider,
    ProviderNetwork,
    VirtualCircuit,
    VirtualCircuitTermination,
    VirtualCircuitType,
)
from dcim.models import Cable, FrontPort, Interface, PortMapping, RearPort
from django.apps import apps
from django.db.models import Model
from django.test import Client, TestCase
from django.urls import reverse

from netbox_timing import forms
from netbox_timing.analysis.budget import domain_budgets
from netbox_timing.analysis.warnings import TimingWarning, domain_warnings
from netbox_timing.choices import WarningChoices
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.tests.analysis import AnalysisMixin

# What a T-GM with a PRTC-A has.
PRTC_A = {
    "primary_reference": "prtc-a",
    "clock_class": 6,
    "clock_accuracy": 0x21,
    "offset_scaled_log_variance": 0x4E5D,
    "priority1": 128,
    "priority2": 128,
    "local_priority": 128,
}


class WarningsMixin(AnalysisMixin):
    """Short ways to the warnings of a domain and to a plan without any."""

    code = ""
    domain: TimingDomain
    gm: ClockNode
    bc: ClockNode
    new: ClockNode
    down: TimingPort
    up: TimingPort
    source: TimingSource

    def found(self, domain: TimingDomain, code: str | None = None) -> list[TimingWarning]:
        """Return the warnings of one kind, by default the kind this class is about."""
        wanted = code or self.code
        return [warning for warning in domain_warnings(domain, None).warnings if warning.code == wanted]

    @classmethod
    def make_quiet_plan(cls) -> None:
        """Create a T-GM and a T-BC that raise no warning, and a T-BC ``new`` without a source.

        The two are cabled, have SyncE on both ports and stay inside the budget.
        """
        cls.domain = cls.make_domain("Metro", network_limit_ns=1100, dynamic_allowance_ns=200, synce_option="option-1")
        cls.gm = cls.make_clock(cls.domain, "GM", "t-gm", **PRTC_A)
        cls.bc = cls.make_clock(cls.domain, "BC", "t-bc", performance_class="B")
        cls.new = cls.make_clock(cls.domain, "New", "t-bc", performance_class="B")
        cls.down = cls.make_port(cls.gm, "down", synce_enabled=True, synce_ql_out="prc")
        cls.up = cls.make_port(cls.bc, "up", synce_enabled=True, synce_ql_in_expected="prc")
        cls.connect(cls.down.interface, cls.up.interface)
        cls.source = cls.make_source(cls.up, cls.down, link_time_error_ns=10)

    def make_spare_port(self, clock: ClockNode, name: str, **fields: Any) -> TimingPort:
        """Create a further port with SyncE, without a cable."""
        return self.make_port(clock, name, **{"synce_enabled": True, **fields})


class AcceptedWaysMixin(WarningsMixin):
    """The condition of a warning is accepted through every way of writing that can bring it about.

    A class names the row and the values that bring the condition about in ``row`` and
    ``changes``, and the values of a new row that does so in ``creation``. Its tests call the
    helper of each way.
    """

    row: Any
    changes: dict[str, Any]
    client: Client

    def setUp(self) -> None:
        """Log an administrator in."""
        super().setUp()
        self.client = self.make_admin_client()

    def creation(self) -> tuple[type[Model], dict[str, Any]]:
        """Return the model and the REST values of a new row that brings the condition about."""
        raise NotImplementedError

    def about(self, row: Any) -> list[TimingWarning]:
        """Return the warnings of this class about a row, neutral lines left out."""
        return [warning for warning in self.found(self.domain) if row in warning.objects and not warning.neutral]

    def assert_quiet(self) -> None:
        """Assert that the row raises no such warning before the write."""
        self.assertEqual(self.about(self.row), [])

    def assert_stored_and_raised(self) -> None:
        """Assert that the new values are stored and raise the warning."""
        self.row.refresh_from_db()
        self.assertEqual({field: getattr(self.row, field) for field in self.changes}, self.changes)
        self.assertEqual(len(self.about(self.row)), 1)

    @staticmethod
    def url(row: Any, action: str) -> str:
        """Return the page of a model or, for ``edit``, of a row."""
        name = f"{'plugins:' if row._meta.app_label == 'netbox_timing' else ''}{row._meta.app_label}"
        name = f"{name}:{row._meta.model_name}_{action}"
        return reverse(name, args=[row.pk]) if action == "edit" else reverse(name)

    @staticmethod
    def rest_url(model: Any, *args: int) -> str:
        """Return the REST address of a model or a row."""
        name = f"netbox_timing-api:{model._meta.model_name}-{'detail' if args else 'list'}"
        return reverse(f"plugins-api:{name}", args=args)

    @staticmethod
    def form_data(row: Any, changes: dict[str, Any]) -> dict[str, Any]:
        """Return what the edit form of a row sends when some of its values are changed."""
        data = {}
        for field in getattr(forms, f"{type(row).__name__}Form")._meta.fields:
            if field == "tags":
                continue
            value = changes.get(field, getattr(row, field))
            data[field] = "" if value is None else value.pk if isinstance(value, Model) else str(value)
        return data

    def import_csv(self, row: Any, header: str, line: str) -> None:
        """Import one line of CSV data and assert that it is accepted."""
        data = {"data": f"{header}\n{line}", "format": "csv", "csv_delimiter": ","}
        self.assertEqual(self.client.post(self.url(row, "bulk_import"), data).status_code, 302)

    def assert_accepted_model(self) -> None:
        """Assert that the validation and the save of the model accept the condition."""
        self.assert_quiet()
        self.change(self.row, **self.changes)
        self.assert_stored_and_raised()

    def assert_accepted_form(self) -> None:
        """Assert that the edit form accepts the condition."""
        self.assert_quiet()
        response = self.client.post(self.url(self.row, "edit"), self.form_data(self.row, self.changes))
        self.assertEqual(response.status_code, 302, response.context and response.context["form"].errors)
        self.assert_stored_and_raised()

    def assert_accepted_bulk_edit(self) -> None:
        """Assert that bulk edit accepts the condition."""
        self.assert_quiet()
        data = {"pk": [self.row.pk], "_apply": "1", **{field: str(value) for field, value in self.changes.items()}}
        self.assertEqual(self.client.post(self.url(self.row, "bulk_edit"), data).status_code, 302)
        self.assert_stored_and_raised()

    def assert_accepted_csv(self) -> None:
        """Assert that the CSV import accepts the condition."""
        self.assert_quiet()
        line = ",".join(str(value) for value in (self.row.pk, *self.changes.values()))
        self.import_csv(self.row, ",".join(("id", *self.changes)), line)
        self.assert_stored_and_raised()

    def assert_accepted_rest_update(self) -> None:
        """Assert that a REST update accepts the condition."""
        self.assert_quiet()
        url = self.rest_url(type(self.row), self.row.pk)
        response = self.client.patch(url, self.changes, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assert_stored_and_raised()

    def assert_accepted_rest_create(self) -> None:
        """Assert that a REST creation accepts the condition."""
        model, values = self.creation()
        response = self.client.post(self.rest_url(model), values, content_type="application/json")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(len(self.about(model._default_manager.get(pk=response.json()["id"]))), 1)


class GeneralTest(WarningsMixin, TestCase):
    """What all warnings have in common."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a plan without warnings."""
        cls.make_quiet_plan()

    def codes(self, **kwargs: Any) -> list[str]:
        """Return the kinds of all warnings in their order."""
        return [warning.code for warning in domain_warnings(self.domain, None, **kwargs).warnings]

    def raise_all(self) -> None:
        """Bring about every condition of this domain but a moved port."""
        self.make_clock(self.domain, "GM2", "t-gm", **{**PRTC_A, "offset_scaled_log_variance": 0x4932})
        self.change(self.gm, offset_scaled_log_variance=0x4932)
        self.change(self.down, synce_ql_out="sec")
        self.change(self.source, link_time_error_ns=5000)
        self.make_source(self.make_port(self.new, "up"), self.down, rank=1, link_time_error_ns=0)

    def test_computed_on_read(self) -> None:
        """Warnings follow the data without a further save, and no table stores them."""
        self.assertEqual(self.codes(), [])
        TimingPort.objects.filter(pk=self.up.pk).update(synce_enabled=False)
        self.assertEqual(self.codes(), ["synce-missing"])
        TimingPort.objects.filter(pk=self.up.pk).update(synce_enabled=True)
        Cable.objects.all().delete()
        self.assertEqual(self.codes(), ["hop-without-ptp"])
        models = {model.__name__ for model in apps.get_app_config("netbox_timing").get_models()}
        self.assertEqual(models, {"TimingDomain", "ClockNode", "TimingPort", "TimingSource"})

    def test_never_refused(self) -> None:
        """A plan with all these conditions is stored, stays editable and can be made active."""
        self.raise_all()
        self.assertEqual(
            self.codes(),
            [
                "equal-grandmasters",
                "unusual-quality",
                "unusual-quality",
                "synce-missing",
                "hop-without-ptp",
                "quality-too-low",
                "budget-exceeded",
            ],
        )
        for row in (self.domain, self.gm, self.bc, self.new, self.up, self.down, self.source):
            self.store(row)
        self.activate(self.gm, self.bc, self.new)
        self.assertEqual(len(self.codes()), 7)

    def test_decommissioning_not_judged(self) -> None:
        """Planned and active clocks are judged; the receiving clock decides about a source."""
        self.raise_all()
        self.change(self.bc, status="decommissioning")
        self.change(self.new, status="decommissioning")
        self.assertEqual(self.codes(), ["equal-grandmasters", "unusual-quality", "unusual-quality"])
        self.change(self.gm, status="decommissioning")
        self.assertEqual(self.codes(), ["unusual-quality"])
        self.change(self.bc, status="planned")
        self.assertEqual(self.codes(), ["unusual-quality", "quality-too-low", "budget-exceeded"])

    def test_order_and_names(self) -> None:
        """Each kind has a name; a warning knows the clocks and ports it is about."""
        self.change(self.up, synce_enabled=False, synce_ql_in_expected=None)
        warning = domain_warnings(self.domain, None).warnings[0]
        self.assertEqual(warning.label, "SyncE missing")
        self.assertEqual(warning.objects, (self.bc, self.gm, self.up, self.down, self.source))
        self.assertTrue(warning.concerns([self.bc.pk]))
        self.assertTrue(warning.concerns([], [self.up.pk]))
        self.assertFalse(warning.concerns([self.new.pk], [0]))
        self.assertEqual(
            list(WarningChoices.values()),
            [
                "equal-grandmasters",
                "unusual-quality",
                "synce-missing",
                "hop-without-ptp",
                "quality-too-low",
                "budget-exceeded",
                "moved",
            ],
        )

    def test_queries_do_not_grow(self) -> None:
        """Judging more clocks, ports and cables needs no more queries.

        No port of this profile has an address, so the addresses are written past the validation.
        """
        address = self.make_address(self.up.interface, "10.0.0.1/32")
        TimingPort.objects.filter(pk=self.up.pk).update(ip_address=address)
        domain_warnings(self.domain, None)
        with self.assertNumQueries(27):
            domain_warnings(self.domain, None)
        for number in range(3):
            clock = self.make_clock(self.domain, f"More {number}", "t-bc", performance_class="B")
            port = self.make_port(clock, "up")
            self.connect(port.interface, self.make_interface(self.gm.device, f"down {number}"))
            self.make_source(port, self.down)
            address = self.make_address(port.interface, f"10.0.1.{number}/32")
            TimingPort.objects.filter(pk=port.pk).update(ip_address=address)
        with self.assertNumQueries(27):
            domain_warnings(self.domain, None)


class EqualGrandmasterTest(WarningsMixin, TestCase):
    """Equal grandmasters outside the G.8275 profiles."""

    code = "equal-grandmasters"
    values = {
        "priority1": 10,
        "clock_class": 6,
        "clock_accuracy": 0x21,
        "offset_scaled_log_variance": 0x4E5D,
        "priority2": 20,
    }

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a domain with one grandmaster."""
        cls.domain = cls.make_domain("Lab", "ieee1588-e2e")
        cls.one = cls.make_clock(cls.domain, "GM1", "grandmaster", **cls.values)

    def test_other_profiles_compare_priority1(self) -> None:
        """Five equal fields raise one warning that says only that the values prefer neither."""
        other = self.make_clock(self.domain, "GM2", "grandmaster", **self.values)
        warnings = self.found(self.domain)
        self.assertEqual([warning.clocks for warning in warnings], [(self.one, other)])
        self.assertEqual(
            warnings[0].message,
            "GM1 (Lab) and GM2 (Lab) have the same values in the fields that clocks compare (priority 1, clock class, "
            "clock accuracy, offset scaled log variance, priority 2), so these values prefer neither. "
            "The ranks of the plan are not part of that comparison.",
        )
        self.change(other, priority1=11)
        self.assertEqual(self.found(self.domain), [])

    def test_g8265_left_out(self) -> None:
        """Packet masters are never compared."""
        domain = self.make_domain("Frequency", "g8265-1")
        for name in ("PM1", "PM2"):
            self.make_clock(domain, name, "packet-master", clock_class=84, primary_reference="prtc-a")
        self.assertEqual(domain_warnings(domain, None).warnings, ())

    def test_not_raised_on_difference_or_empty(self) -> None:
        """One field that differs or is empty is enough to raise nothing, and only grandmasters count."""
        other = self.make_clock(self.domain, "GM2", "grandmaster", **self.values)
        for field, value in self.values.items():
            for changed in (value + 1, None):
                with self.subTest(field=field, value=changed):
                    self.change(other, **{field: changed})
                    self.assertEqual(self.found(self.domain), [])
            self.change(other, **{field: value})
            self.assertEqual(len(self.found(self.domain)), 1)
        # Two empty fields are not equal values either.
        self.change(self.one, clock_accuracy=None)
        self.change(other, clock_accuracy=None)
        self.assertEqual(self.found(self.domain), [])
        self.change(self.one, clock_accuracy=0x21)
        self.change(other, clock_accuracy=0x21, role="boundary")
        self.assertEqual(self.found(self.domain), [])

    def test_write_accepted(self) -> None:
        """The second grandmaster is stored with the equal values and can be active."""
        other = self.make_clock(self.domain, "GM2", "grandmaster", **self.values)
        self.activate(self.one, other)
        other.refresh_from_db()
        self.assertEqual({field: getattr(other, field) for field in self.values}, self.values)
        self.assertEqual(len(self.found(self.domain)), 1)


class EqualGmItuTest(AcceptedWaysMixin, TestCase):
    """Equal T-GMs under G.8275.1 and G.8275.2."""

    code = "equal-grandmasters"
    changes = {"priority2": 128}
    intended = "This may be intended"

    @classmethod
    def setUpTestData(cls) -> None:
        """Create two T-GMs that differ in priority2."""
        cls.domain = cls.make_domain("Metro")
        cls.gm = cls.make_clock(cls.domain, "GM1", "t-gm", **PRTC_A)
        cls.row = cls.make_clock(cls.domain, "GM2", "t-gm", **{**PRTC_A, "priority2": 129})

    def creation(self) -> tuple[type[Model], dict[str, Any]]:
        """Describe a third T-GM that is equal to the first."""
        device = self.make_device("GM3")
        return ClockNode, {"device": device.pk, "domain": self.domain.pk, "role": "t-gm", **PRTC_A}

    def test_raised(self) -> None:
        """Four equal fields raise one warning for each pair, whatever the local priorities are."""
        for profile in ("g8275-1", "g8275-2"):
            with self.subTest(profile=profile):
                domain = self.make_domain(profile, profile)
                pair = [
                    self.make_clock(domain, f"{profile} {number}", "t-gm", **{**PRTC_A, "local_priority": number})
                    for number in (1, 2)
                ]
                warnings = self.found(domain)
                self.assertEqual([warning.clocks for warning in warnings], [tuple(pair)])
                self.assertEqual(
                    warnings[0].message,
                    f"{pair[0]} and {pair[1]} have the same values in the fields that clocks compare (clock class, "
                    "clock accuracy, offset scaled log variance, priority 2), so these values prefer neither. "
                    "The ranks of the plan are not part of that comparison. This may be intended: "
                    "if the local priorities are equal too, each clock follows the nearest T-GM.",
                )
                for clock in pair:
                    self.change(clock, clock_class=140)
                message = self.found(domain)[0].message
                self.assertTrue(message.endswith("not part of that comparison."), message)
                self.make_clock(domain, f"{profile} 3", "t-gm", **{**PRTC_A, "clock_class": 140})
                self.assertEqual(len(self.found(domain)), 3)

    def test_intended_up_to_class_127(self) -> None:
        """127 is the last class for which equal values may be intended.

        No T-GM is planned with these two classes, so they are written past the validation.
        """
        self.change(self.row, **self.changes)
        for clock_class, intended in ((127, True), (128, False)):
            with self.subTest(clock_class=clock_class):
                self.domain.clocks.update(clock_class=clock_class)
                self.assertEqual(self.intended in self.found(self.domain)[0].message, intended)

    def test_not_raised(self) -> None:
        """A difference or an empty value in one of the four fields raises nothing."""
        self.change(self.row, **self.changes)
        self.assertEqual(len(self.found(self.domain)), 1)
        for field, value in (
            ("clock_class", 7),
            ("clock_accuracy", 0x22),
            ("offset_scaled_log_variance", 0x4E5E),
            ("priority2", 127),
        ):
            with self.subTest(field=field):
                before = getattr(self.row, field)
                self.change(self.row, **{field: value})
                self.assertEqual(self.found(self.domain), [])
                self.change(self.row, **{field: before})
        # With another reference an empty value stays empty.
        for field in ("clock_class", "clock_accuracy", "offset_scaled_log_variance"):
            with self.subTest(empty=field):
                for clock in (self.gm, self.row):
                    self.change(clock, **{**PRTC_A, "primary_reference": "gnss", field: None})
                self.assertEqual(self.found(self.domain), [])

    def test_accepted_model(self) -> None:
        """The model accepts a T-GM whose priority2 becomes that of its equal."""
        self.assert_accepted_model()

    def test_accepted_form(self) -> None:
        """The edit form accepts a T-GM whose priority2 becomes that of its equal."""
        self.assert_accepted_form()

    def test_accepted_bulk_edit(self) -> None:
        """Bulk edit accepts a T-GM whose priority2 becomes that of its equal."""
        self.assert_accepted_bulk_edit()

    def test_accepted_csv(self) -> None:
        """The CSV import accepts a T-GM whose priority2 becomes that of its equal."""
        self.assert_accepted_csv()

    def test_accepted_rest_update(self) -> None:
        """A REST update accepts a T-GM whose priority2 becomes that of its equal."""
        self.assert_accepted_rest_update()

    def test_accepted_rest_create(self) -> None:
        """A REST creation accepts a third T-GM equal to the first."""
        self.assert_accepted_rest_create()


class UnusualQualityTest(AcceptedWaysMixin, TestCase):
    """The accuracy or variance of a T-GM is not the one recommended for its reference."""

    code = "unusual-quality"
    changes = {"offset_scaled_log_variance": 0x4932}

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a T-GM with the recommended values."""
        cls.domain = cls.make_domain("Metro")
        cls.row = cls.make_clock(cls.domain, "GM", "t-gm", **PRTC_A)

    def creation(self) -> tuple[type[Model], dict[str, Any]]:
        """Describe a T-GM with the variance of another reference."""
        device = self.make_device("GM3")
        return ClockNode, {
            "device": device.pk,
            "domain": self.domain.pk,
            "role": "t-gm",
            **PRTC_A,
            **self.changes,
        }

    def test_raised(self) -> None:
        """One warning names every value that differs, with the recommended one."""
        self.change(self.row, **self.changes)
        self.assertEqual(
            [warning.message for warning in self.found(self.domain)],
            [
                "GM (Metro) does not have the values recommended for PRTC-A: "
                "offset scaled log variance 0x4932 instead of 0x4E5D."
            ],
        )
        self.change(self.row, primary_reference="eprtc")
        self.assertEqual(
            [warning.message for warning in self.found(self.domain)],
            [
                "GM (Metro) does not have the values recommended for ePRTC: clock accuracy 0x21 instead of 0x20, "
                "offset scaled log variance 0x4932 instead of 0x448D."
            ],
        )

    def test_not_raised(self) -> None:
        """The recommended values, another reference and another role raise nothing."""
        for reference, accuracy, variance in (
            ("prtc-a", 0x21, 0x4E5D),
            ("prtc-b", 0x21, 0x4932),
            ("eprtc", 0x20, 0x448D),
            ("gnss", 0x25, 0x1111),
            ("other", 0x25, 0x1111),
            (None, 0x25, 0x1111),
        ):
            with self.subTest(reference=reference):
                self.change(
                    self.row,
                    primary_reference=reference,
                    clock_accuracy=accuracy,
                    offset_scaled_log_variance=variance,
                )
                self.assertEqual(self.found(self.domain), [])
        boundary = {"clock_accuracy": 0xFE, "offset_scaled_log_variance": 0xFFFF, "primary_reference": "prtc-a"}
        self.make_clock(self.domain, "BC", "t-bc", **boundary)
        self.assertEqual(self.found(self.domain), [])

    def test_empty_value_raises_none(self) -> None:
        """An empty value does not differ; saving fills it, so it is emptied past the save."""
        self.domain.clocks.update(clock_accuracy=None, offset_scaled_log_variance=None)
        self.assertEqual(self.found(self.domain), [])
        self.domain.clocks.update(clock_accuracy=0x22)
        self.assertEqual(
            [warning.message for warning in self.found(self.domain)],
            ["GM (Metro) does not have the values recommended for PRTC-A: clock accuracy 0x22 instead of 0x21."],
        )

    def test_accepted_model(self) -> None:
        """The model accepts a T-GM whose variance becomes that of another reference."""
        self.assert_accepted_model()

    def test_accepted_form(self) -> None:
        """The edit form accepts a T-GM whose variance becomes that of another reference."""
        self.assert_accepted_form()

    def test_accepted_bulk_edit(self) -> None:
        """Bulk edit accepts a T-GM whose variance becomes that of another reference."""
        self.assert_accepted_bulk_edit()

    def test_accepted_csv(self) -> None:
        """The CSV import accepts a T-GM whose variance becomes that of another reference."""
        self.assert_accepted_csv()

    def test_accepted_rest_update(self) -> None:
        """A REST update accepts a T-GM whose variance becomes that of another reference."""
        self.assert_accepted_rest_update()

    def test_accepted_rest_create(self) -> None:
        """A REST creation accepts a T-GM with the variance of another reference."""
        self.assert_accepted_rest_create()


class SourceConditionMixin(AcceptedWaysMixin):
    """Conditions of a rank 1 source; the plan raises no warning at first."""

    # What the receiving port of the new source has.
    new_port: dict[str, Any] = {"synce_enabled": True}
    link_time_error_ns = 0

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a plan without warnings and choose the row that is changed."""
        cls.make_quiet_plan()
        cls.row = cls.choose_row()

    @classmethod
    def choose_row(cls) -> Any:
        """Return the row whose change brings the condition about."""
        raise NotImplementedError

    def creation(self) -> tuple[type[Model], dict[str, Any]]:
        """Describe a rank 1 source of the clock that has none."""
        port = self.make_port(self.new, "up", **self.new_port)
        # A cable that leads elsewhere.
        self.connect(port.interface, self.make_interface(self.make_device("Switch"), "eth1"))
        return TimingSource, {
            "clock": self.new.pk,
            "rank": 1,
            "port": port.pk,
            "upstream": self.down.pk,
            "link_time_error_ns": self.link_time_error_ns,
        }


class SynceMissingTest(SourceConditionMixin, TestCase):
    """SyncE is off on a port of a rank 1 source under G.8275.1."""

    code = "synce-missing"
    changes = {"synce_enabled": False}
    new_port = {"synce_enabled": False}

    @classmethod
    def choose_row(cls) -> TimingPort:
        """Take the receiving port, without a quality level, which would need SyncE."""
        cls.change(cls.up, synce_ql_in_expected=None)
        return cls.up

    def test_raised(self) -> None:
        """The receiving port, the upstream port or both raise one warning that names the ports."""
        self.change(self.down, synce_ql_out=None)
        for up, down, ports in (
            (False, True, "BC (Metro) up"),
            (True, False, "GM (Metro) down"),
            (False, False, "BC (Metro) up, GM (Metro) down"),
        ):
            with self.subTest(up=up, down=down):
                self.change(self.up, synce_enabled=up)
                self.change(self.down, synce_enabled=down)
                warnings = self.found(self.domain)
                self.assertEqual([warning.source for warning in warnings], [self.source])
                self.assertEqual(
                    warnings[0].message,
                    f"BC (Metro) rank 1: SyncE is not enabled on {ports}, "
                    "but the profile relies on physical layer frequency.",
                )

    def test_not_raised(self) -> None:
        """SyncE on both ports, a fallback, another profile and a decommissioning receiver raise nothing."""
        self.assertEqual(self.found(self.domain), [])
        self.make_source(self.make_port(self.bc, "backup"), self.down, rank=2)
        self.assertEqual(self.found(self.domain), [])
        partial = self.make_domain("Partial", "g8275-2")
        self.make_chain(partial, names=("P1", "P2"), roles=("t-gm", "t-bc-p"))
        self.assertEqual(self.found(partial), [])
        self.change(self.up, synce_enabled=False)
        self.assertEqual(len(self.found(self.domain)), 1)
        self.change(self.bc, status="decommissioning")
        self.assertEqual(self.found(self.domain), [])

    def test_accepted_model(self) -> None:
        """The model accepts SyncE switched off on the receiving port of a rank 1 source."""
        self.assert_accepted_model()

    def test_accepted_form(self) -> None:
        """The edit form accepts SyncE switched off on the receiving port of a rank 1 source."""
        self.assert_accepted_form()

    def test_accepted_bulk_edit(self) -> None:
        """Bulk edit accepts SyncE switched off on the receiving port of a rank 1 source."""
        self.assert_accepted_bulk_edit()

    def test_accepted_csv(self) -> None:
        """The CSV import accepts SyncE switched off on the receiving port of a rank 1 source."""
        self.assert_accepted_csv()

    def test_accepted_rest_update(self) -> None:
        """A REST update accepts SyncE switched off on the receiving port of a rank 1 source."""
        self.assert_accepted_rest_update()

    def test_accepted_rest_create(self) -> None:
        """A REST creation accepts a rank 1 source whose receiving port has SyncE off."""
        self.assert_accepted_rest_create()


class HopWithoutPtpTest(SourceConditionMixin, TestCase):
    """The cabling of a rank 1 source leads elsewhere."""

    code = "hop-without-ptp"
    changes = {"rank": 1}

    @classmethod
    def choose_row(cls) -> TimingSource:
        """Create a fallback whose receiving interface is cabled to a switch; it is to become rank 1."""
        clock = cls.make_clock(cls.domain, "Behind switch", "t-bc", performance_class="B")
        port = cls.make_port(clock, "up", synce_enabled=True)
        cls.connect(port.interface, cls.make_interface(cls.make_device("Switch 2"), "eth1"))
        return cls.make_source(port, cls.down, rank=2)

    def test_raised(self) -> None:
        """A cable to another interface raises a warning; no cable gives a neutral line."""
        self.change(self.row, rank=1)
        warnings = self.found(self.domain)
        self.assertEqual([(warning.source, warning.neutral) for warning in warnings], [(self.row, False)])
        self.assertEqual(
            warnings[0].message,
            "Behind switch (Metro) rank 1: the cabling in NetBox does not connect Behind switch (Metro) up to "
            "GM (Metro) down, so something between them is not in the timing plan.",
        )
        Cable.objects.all().delete()
        warnings = self.found(self.domain)
        self.assertEqual([warning.neutral for warning in warnings], [True, True])
        self.assertEqual(
            warnings[0].message,
            "BC (Metro) rank 1: not judged, because NetBox has no complete cable path from BC (Metro) up.",
        )

    def test_not_raised(self) -> None:
        """A direct cable, a path through patch panels, a fallback and another profile raise nothing."""
        self.assertEqual(self.found(self.domain), [])
        port = self.make_port(self.new, "up", synce_enabled=True)
        upstream = self.make_spare_port(self.gm, "patched")
        near = self.make_panel("Panel 1")
        far = self.make_panel("Panel 2")
        self.connect(port.interface, near[0])
        self.connect(near[1], far[1])
        self.connect(far[0], upstream.interface)
        self.make_source(port, upstream)
        self.assertEqual(self.found(self.domain), [])
        partial = self.make_domain("Partial", "g8275-2")
        self.make_chain(partial, names=("P1", "P2"), roles=("t-gm", "t-bc-p"))
        self.assertEqual(self.found(partial), [])

    def make_panel(self, name: str) -> tuple[FrontPort, RearPort]:
        """Create a patch panel with one front port that leads to one rear port."""
        return make_panel(self.make_device(name))

    def test_accepted_model(self) -> None:
        """The model accepts a source that becomes rank 1 while cabled to a switch."""
        self.assert_accepted_model()

    def test_accepted_form(self) -> None:
        """The edit form accepts a source that becomes rank 1 while cabled to a switch."""
        self.assert_accepted_form()

    def test_accepted_bulk_edit(self) -> None:
        """Bulk edit accepts a source that becomes rank 1 while cabled to a switch."""
        self.assert_accepted_bulk_edit()

    def test_accepted_csv(self) -> None:
        """The CSV import accepts a source that becomes rank 1 while cabled to a switch."""
        self.assert_accepted_csv()

    def test_accepted_rest_update(self) -> None:
        """A REST update accepts a source that becomes rank 1 while cabled to a switch."""
        self.assert_accepted_rest_update()

    def test_accepted_rest_create(self) -> None:
        """A REST creation accepts a rank 1 source whose interface is cabled to a switch."""
        self.assert_accepted_rest_create()


def make_panel(device: Any) -> tuple[FrontPort, RearPort]:
    """Create one front port that leads to one rear port on a device."""
    rear = RearPort.objects.create(device=device, name="rear", type="lc")
    front = FrontPort.objects.create(device=device, name="front", type="lc")
    PortMapping.objects.create(front_port=front, front_port_position=1, rear_port=rear, rear_port_position=1)
    return front, rear


class HopTest(WarningsMixin, TestCase):
    """What counts as a connected endpoint."""

    code = "hop-without-ptp"

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a plan without warnings, and a second port of the T-GM."""
        cls.make_quiet_plan()
        cls.other = cls.make_interface(cls.gm.device, "other")

    def assert_like_netbox(self) -> None:
        """Assert that the result is the one of ``Interface.connected_endpoints``."""
        ends = list(Interface.objects.get(pk=self.up.interface_id).connected_endpoints)
        warnings = self.found(self.domain)
        self.assertEqual([warning.neutral for warning in warnings], [] if self.down.interface in ends else [not ends])

    def test_one_of_several_endpoints(self) -> None:
        """One of several endpoints is enough."""
        Cable.objects.all().delete()
        cable = Cable(a_terminations=[self.up.interface], b_terminations=[self.other, self.down.interface])
        cable.save()
        self.assertEqual(len(Interface.objects.get(pk=self.up.interface_id).connected_endpoints), 2)
        self.assertEqual(self.found(self.domain), [])
        self.assert_like_netbox()

    def test_incomplete_path_not_judged(self) -> None:
        """A path that ends at a patch panel has no endpoint and gives a neutral line."""
        Cable.objects.all().delete()
        front, _rear = make_panel(self.make_device("Panel"))
        self.connect(self.up.interface, front)
        self.assertIsNotNone(Interface.objects.get(pk=self.up.interface_id).path)
        self.assertEqual([warning.neutral for warning in self.found(self.domain)], [True])
        self.assert_like_netbox()

    def test_virtual_circuit(self) -> None:
        """The other end of a virtual circuit is not the upstream interface; a circuit without one is not judged."""
        Cable.objects.all().delete()
        Interface.objects.filter(pk__in=[self.up.interface_id, self.down.interface_id]).update(type="virtual")
        provider = Provider.objects.create(name="Provider", slug="provider")
        circuit = VirtualCircuit.objects.create(
            cid="VC 1",
            provider_network=ProviderNetwork.objects.create(name="Network", provider=provider),
            type=VirtualCircuitType.objects.create(name="Type", slug="type"),
        )
        for roles, neutral in ((("peer", "peer"), False), (("hub", "spoke"), False), (("spoke", "spoke"), True)):
            with self.subTest(roles=roles):
                circuit.terminations.all().delete()
                near = VirtualCircuitTermination.objects.create(
                    virtual_circuit=circuit, interface=self.up.interface, role=roles[0]
                )
                self.assertEqual([warning.neutral for warning in self.found(self.domain)], [True])
                VirtualCircuitTermination.objects.create(
                    virtual_circuit=circuit, interface=self.down.interface, role=roles[1]
                )
                self.assertEqual([warning.neutral for warning in self.found(self.domain)], [neutral])
                self.assertEqual(bool(near.peer_terminations), not neutral)
                self.assert_like_netbox()


class QualityTooLowTest(SourceConditionMixin, TestCase):
    """The upstream port sends a worse quality level than the receiving port expects."""

    code = "quality-too-low"
    changes = {"synce_ql_out": "sec"}
    new_port = {"synce_enabled": True, "synce_ql_in_expected": "prtc"}

    @classmethod
    def choose_row(cls) -> TimingPort:
        """Take the upstream port."""
        return cls.down

    def test_raised(self) -> None:
        """A level that stands later in the order of the option raises a warning."""
        self.change(self.down, synce_ql_out="ssu-a")
        warnings = self.found(self.domain)
        self.assertEqual([warning.source for warning in warnings], [self.source])
        self.assertEqual(
            warnings[0].message,
            "BC (Metro) rank 1: GM (Metro) down sends the quality level SSU-A, which is worse than PRC, "
            "the lowest that BC (Metro) up accepts.",
        )

    def make_option_2_pair(self) -> tuple[TimingPort, TimingPort]:
        """Create a rank 1 source in a domain of another profile with networking option 2."""
        domain = self.make_domain("Two", "ieee1588-e2e", synce_option="option-2")
        upstream = self.make_port(self.make_clock(domain, "T1", "grandmaster"), "eth1", synce_enabled=True)
        port = self.make_port(self.make_clock(domain, "T2", "boundary"), "eth1", synce_enabled=True)
        self.make_source(port, upstream)
        return port, upstream

    def test_order_of_the_option(self) -> None:
        """The order is that of the domain's option, under every profile."""
        port, upstream = self.make_option_2_pair()
        for sent, expected, raised in (("st3", "esec", 1), ("esec", "st3", 0), ("tnc", "st2", 1), ("dus", "smc", 1)):
            with self.subTest(sent=sent, expected=expected):
                self.change(port, synce_ql_in_expected=expected)
                self.change(upstream, synce_ql_out=sent)
                self.assertEqual(len(self.found(port.clock.domain)), raised)

    def test_not_raised(self) -> None:
        """An equal or better level, an empty one, PROV, SyncE on one port and a fallback raise nothing."""
        for sent, expected in (("prc", "prc"), ("eprtc", "prc"), (None, "prc"), ("dnu", None)):
            with self.subTest(sent=sent, expected=expected):
                self.change(self.down, synce_ql_out=sent)
                self.change(self.up, synce_ql_in_expected=expected)
                self.assertEqual(self.found(self.domain), [])
        port, upstream = self.make_option_2_pair()
        for sent, expected in (("prov", "eprtc"), ("dus", "prov")):
            with self.subTest(sent=sent, expected=expected):
                self.change(port, synce_ql_in_expected=expected)
                self.change(upstream, synce_ql_out=sent)
                self.assertEqual(self.found(port.clock.domain), [])
        self.change(self.down, synce_ql_out="dnu")
        self.change(self.up, synce_enabled=False, synce_ql_in_expected=None)
        self.assertEqual(self.found(self.domain), [])
        backup = self.make_spare_port(self.bc, "backup", synce_ql_in_expected="prc")
        self.make_source(backup, self.down, rank=2)
        self.assertEqual(self.found(self.domain), [])

    def test_needs_synce_on_both_ports(self) -> None:
        """Levels on a port without SyncE, which only a write past the validation leaves, are not judged."""
        self.change(self.down, synce_ql_out="sec")
        for port in (self.up, self.down):
            with self.subTest(port=port):
                TimingPort.objects.filter(pk=port.pk).update(synce_enabled=False)
                self.assertEqual(self.found(self.domain), [])
                TimingPort.objects.filter(pk=port.pk).update(synce_enabled=True)
                self.assertEqual(len(self.found(self.domain)), 1)

    def test_receiving_clock_decides(self) -> None:
        """The status of the upstream clock does not matter, that of the receiving clock does."""
        self.change(self.down, synce_ql_out="sec")
        self.change(self.gm, status="decommissioning")
        self.assertEqual(len(self.found(self.domain)), 1)
        self.change(self.bc, status="decommissioning")
        self.assertEqual(self.found(self.domain), [])

    def test_accepted_model(self) -> None:
        """The model accepts an upstream port that sends a worse level than expected."""
        self.assert_accepted_model()

    def test_accepted_form(self) -> None:
        """The edit form accepts an upstream port that sends a worse level than expected."""
        self.assert_accepted_form()

    def test_accepted_bulk_edit(self) -> None:
        """Bulk edit accepts an upstream port that sends a worse level than expected."""
        self.assert_accepted_bulk_edit()

    def test_accepted_csv(self) -> None:
        """The CSV import accepts an upstream port that sends a worse level than expected."""
        self.assert_accepted_csv()

    def test_accepted_rest_update(self) -> None:
        """A REST update accepts an upstream port that sends a worse level than expected."""
        self.assert_accepted_rest_update()

    def test_accepted_rest_create(self) -> None:
        """A REST creation accepts a rank 1 source whose upstream port sends a worse level than expected."""
        self.assert_accepted_rest_create()


class BudgetExceededTest(SourceConditionMixin, TestCase):
    """A clock is over its time-error budget."""

    code = "budget-exceeded"
    changes = {"link_time_error_ns": 1000}
    link_time_error_ns = 1000

    @classmethod
    def choose_row(cls) -> TimingSource:
        """Take the source, whose link error counts."""
        return cls.source

    def about(self, row: Any) -> list[TimingWarning]:
        """Return the warnings about the receiving clock of a source; a budget is that of a clock."""
        return super().about(row.clock)

    def test_raised(self) -> None:
        """Each clock over budget raises one warning with its figures."""
        self.change(self.source, link_time_error_ns=781)
        warnings = self.found(self.domain)
        self.assertEqual([warning.clocks for warning in warnings], [(self.bc,)])
        self.assertEqual(warnings[0].message, "BC (Metro) is over its budget: the sum is 901 ns, 1 ns too much.")
        given = domain_warnings(self.domain, None, budgets=domain_budgets(self.domain, None))
        self.assertEqual(list(given.warnings), warnings)

    def test_not_raised(self) -> None:
        """A sum at the limit, a clock that is not judged and a domain without limits raise nothing."""
        self.change(self.source, link_time_error_ns=780)
        self.assertEqual(self.found(self.domain), [])
        self.change(self.source, link_time_error_ns=5000)
        self.change(self.bc, performance_class=None)
        self.assertEqual(self.found(self.domain), [])
        self.change(self.bc, performance_class="B")
        self.assertEqual(len(self.found(self.domain)), 1)
        self.change(self.domain, network_limit_ns=None, dynamic_allowance_ns=None)
        self.assertEqual(self.found(self.domain), [])

    def test_accepted_model(self) -> None:
        """The model accepts a link time error that takes the receiving clock over its budget."""
        self.assert_accepted_model()

    def test_accepted_form(self) -> None:
        """The edit form accepts a link time error that takes the receiving clock over its budget."""
        self.assert_accepted_form()

    def test_accepted_bulk_edit(self) -> None:
        """Bulk edit accepts a link time error that takes the receiving clock over its budget."""
        self.assert_accepted_bulk_edit()

    def test_accepted_csv(self) -> None:
        """The CSV import accepts a link time error that takes the receiving clock over its budget."""
        self.assert_accepted_csv()

    def test_accepted_rest_update(self) -> None:
        """A REST update accepts a link time error that takes the receiving clock over its budget."""
        self.assert_accepted_rest_update()

    def test_accepted_rest_create(self) -> None:
        """A REST creation accepts a source whose link time error takes its clock over the budget."""
        self.assert_accepted_rest_create()


class MovedTest(AcceptedWaysMixin, TestCase):
    """The interface or the address of a port was moved in NetBox."""

    code = "moved"

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a clock with one port on another chassis member and one port with an address."""
        cls.domain = cls.make_domain("Partial", "g8275-2")
        cls.master, cls.member = cls.make_device("Master"), cls.make_device("Member")
        cls.make_chassis("Stack", cls.master, cls.member)
        cls.clock = cls.make_clock(cls.domain, cls.master, "t-bc-p")
        cls.on_member = cls.make_port(cls.clock, cls.make_interface(cls.member, "xe-1"))
        interface = cls.make_interface(cls.master, "xe-0")
        cls.address = cls.make_address(interface, "10.0.0.1/32")
        cls.port = cls.make_port(cls.clock, interface, ip_address=cls.address)
        cls.elsewhere = cls.make_interface(cls.make_device("Elsewhere"), "eth1")
        cls.row = cls.port

    def assert_raised_and_unchanged(self) -> None:
        """Assert that the port still has its interface and address, and that the warning names it."""
        stored = TimingPort.objects.get(pk=self.port.pk)
        self.assertEqual((stored.interface, stored.ip_address), (self.port.interface, self.address))
        self.address.refresh_from_db()
        self.assertEqual(self.address.assigned_object, self.elsewhere)
        self.assertEqual([warning.ports for warning in self.found(self.domain)], [(self.port,)])

    def leave_chassis(self) -> None:
        """Take the second member out of the virtual chassis."""
        self.member.virtual_chassis = None
        self.member.vc_position = None
        self.store(self.member)

    def test_raised(self) -> None:
        """A member that left, and an address that was reassigned, released or renumbered, raise a warning."""
        self.leave_chassis()
        warnings = self.found(self.domain)
        self.assertEqual(
            [(warning.clocks, warning.ports) for warning in warnings], [((self.clock,), (self.on_member,))]
        )
        self.assertTrue(
            warnings[0].message.startswith("Master (Partial) xe-1 no longer fits its clock. The interface ")
        )
        self.change(self.member, virtual_chassis=self.master.virtual_chassis, vc_position=2)
        self.assertEqual(self.found(self.domain), [])
        interface = self.port.interface
        for values in (
            {"assigned_object": self.elsewhere, "address": "10.0.0.1/32"},
            {"assigned_object": None, "address": "10.0.0.1/32"},
            {"assigned_object": interface, "address": "2001:db8::1/128"},
        ):
            with self.subTest(**values):
                self.change(self.address, **values)
                self.assertEqual([warning.ports for warning in self.found(self.domain)], [(self.port,)])

    def test_not_raised(self) -> None:
        """Ports in place, and an address on another member of the chassis, raise nothing."""
        self.assertEqual(self.found(self.domain), [])
        self.change(self.address, assigned_object=self.on_member.interface)
        self.assertEqual(self.found(self.domain), [])
        self.change(self.address, assigned_object=self.elsewhere)
        self.change(self.clock, status="decommissioning")
        self.assertEqual(self.found(self.domain), [])

    def test_accepted_model(self) -> None:
        """NetBox moves the address although a port uses it, and the port stays as it is."""
        self.assert_quiet()
        self.change(self.address, assigned_object=self.elsewhere)
        self.assert_raised_and_unchanged()

    def test_accepted_form(self) -> None:
        """The form of the address accepts the move."""
        self.assert_quiet()
        data = {"address": "10.0.0.1/32", "status": "active", "interface": self.elsewhere.pk}
        self.assertEqual(self.client.post(self.url(self.address, "edit"), data).status_code, 302)
        self.assert_raised_and_unchanged()

    def test_accepted_csv(self) -> None:
        """The CSV import of addresses accepts the move."""
        self.assert_quiet()
        self.import_csv(self.address, "id,device,interface", f"{self.address.pk},Elsewhere,eth1")
        self.assert_raised_and_unchanged()

    def test_accepted_rest_update(self) -> None:
        """The REST API accepts the move."""
        self.assert_quiet()
        response = self.client.patch(
            reverse("ipam-api:ipaddress-detail", args=[self.address.pk]),
            {"assigned_object_type": "dcim.interface", "assigned_object_id": self.elsewhere.pk},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assert_raised_and_unchanged()

    def test_accepted_bulk_edit(self) -> None:
        """The clock of a moved port can still be changed in a bulk edit; no bulk edit moves an address."""
        self.change(self.address, assigned_object=self.elsewhere)
        data = {"pk": [self.clock.pk], "_apply": "1", "holdover_spec": "1.5 µs for 4 h"}
        self.assertEqual(self.client.post(self.url(self.clock, "bulk_edit"), data).status_code, 302)
        self.clock.refresh_from_db()
        self.assertEqual(self.clock.holdover_spec, "1.5 µs for 4 h")
        self.assert_raised_and_unchanged()

    def creation(self) -> tuple[type[Model], dict[str, Any]]:
        """Move the address, then describe a source that receives on the port that uses it."""
        self.change(self.address, assigned_object=self.elsewhere)
        upstream = self.make_port(self.make_clock(self.domain, "GM", "t-gm", **PRTC_A), "eth1")
        return TimingSource, {"clock": self.clock.pk, "rank": 1, "port": self.port.pk, "upstream": upstream.pk}

    def test_accepted_rest_create(self) -> None:
        """A source on a moved port is accepted."""
        model, values = self.creation()
        response = self.client.post(self.rest_url(model), values, content_type="application/json")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertTrue(TimingSource.objects.filter(pk=response.json()["id"], port=self.port).exists())
        self.assert_raised_and_unchanged()


class WarningsHiddenRowsTest(WarningsMixin, TestCase):
    """A warning is shown only to a user who may view every row it names."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a plan without warnings and a slave clock below it."""
        cls.make_quiet_plan()
        cls.tsc = cls.make_clock(cls.domain, "TSC", "t-tsc", performance_class="B")
        port = cls.make_port(cls.tsc, "up", synce_enabled=True)
        upstream = cls.make_port(cls.bc, "down", synce_enabled=True)
        cls.connect(port.interface, upstream.interface)
        cls.last = cls.make_source(port, upstream, link_time_error_ns=0)

    def test_nothing_left_out(self) -> None:
        """Hidden rows without a warning do not count as a warning left out."""
        report = domain_warnings(self.domain, self.make_viewer_without(self.gm))
        self.assertEqual((report.warnings, report.hidden), ((), False))

    def test_each_named_row_counts(self) -> None:
        """One hidden row among those of a source hides the warning and says so."""
        self.change(self.down, synce_ql_out="sec")
        self.assertEqual(len(self.found(self.domain, "quality-too-low")), 1)
        for row in (self.bc, self.gm, self.up, self.down, self.source):
            with self.subTest(row=row):
                report = domain_warnings(self.domain, self.make_viewer_without(row))
                self.assertEqual((report.warnings, report.hidden), ((), True))
        report = domain_warnings(self.domain, self.make_viewer_without(self.tsc))
        self.assertEqual([warning.code for warning in report.warnings], ["quality-too-low"])
        self.assertFalse(report.hidden)

    def test_budget_over_a_hidden_chain(self) -> None:
        """A clock over budget because of a hidden row is not named with its figures, but something is said to be."""
        self.change(self.last, link_time_error_ns=5000)
        user = self.make_viewer_without(self.gm)
        for budgets in (None, domain_budgets(self.domain, user)):
            report = domain_warnings(self.domain, user, budgets=budgets)
            self.assertEqual((report.warnings, report.hidden), ((), True))
        report = domain_warnings(self.domain, self.make_viewer_without(self.new))
        self.assertEqual([warning.clocks for warning in report.warnings], [(self.tsc,)])
        self.assertFalse(report.hidden)


class PlacesTest(WarningsMixin, TestCase):
    """The places that show the warnings."""

    code = "equal-grandmasters"

    @classmethod
    def setUpTestData(cls) -> None:
        """Create two equal T-GMs."""
        cls.domain = cls.make_domain("Metro")
        cls.clocks = [cls.make_clock(cls.domain, name, "t-gm", **PRTC_A) for name in ("GM1", "GM2")]

    def assert_shown(self, url: str, short: bool = True) -> None:
        """Assert that a page shows the message of the only warning; a page of one domain has short names."""
        (warning,) = self.found(self.domain)
        self.assertTrue(warning.message.startswith("GM1 (Metro) and GM2 (Metro) have"), warning.message)
        text = warning.message.replace(" (Metro)", "") if short else warning.message
        self.assertContains(self.make_admin_client().get(url), text)

    def test_domain_page(self) -> None:
        """The page of the domain shows them."""
        self.assert_shown(reverse("plugins:netbox_timing:timingdomain", args=[self.domain.pk]))

    def test_tree(self) -> None:
        """The timing tree shows them."""
        self.assert_shown(reverse("plugins:netbox_timing:timingdomain_tree", args=[self.domain.pk]))

    def test_device_tab(self) -> None:
        """The tab of a device shows those about its clocks."""
        self.assert_shown(reverse("dcim:device_timing", args=[self.clocks[0].device_id]), short=False)

    def test_tree_action(self) -> None:
        """The REST action returns them with the rows they name."""
        response = self.make_admin_client().get(f"/api/plugins/timing/domains/{self.domain.pk}/tree/")
        self.assertEqual(response.status_code, 200)
        (warning,) = self.found(self.domain)
        self.assertEqual(
            response.json()["warnings"],
            [
                {
                    "code": "equal-grandmasters",
                    "message": warning.message,
                    "objects": [{"id": clock.pk, "display": str(clock)} for clock in self.clocks],
                }
            ],
        )
