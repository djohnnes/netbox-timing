"""Details of the rules and of the search by name: full messages, returned values and rows that are not complete."""

from typing import Any

from dcim.models import Device
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase
from utilities.exceptions import AbortRequest

from netbox_timing import lookup
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.rules import active, filling, is_complete, port, source
from netbox_timing.rules.clock import _describe, check_role_change
from netbox_timing.rules.domain import check_synce_option
from netbox_timing.tests.base import TimingObjectsMixin
from netbox_timing.tests.test_growth import queries
from netbox_timing.utils import format_hex


class WordsTest(SimpleTestCase):
    """How allowed values and numbers are written in messages."""

    def test_allowed_values(self) -> None:
        """Three or more consecutive values are a range, two are not, and digits are given for hexadecimal fields."""
        cases: tuple[tuple[set[int], int | None, str], ...] = (
            ({128}, None, "128"),
            ({7, 6}, None, "6, 7"),
            ({6, 7, 8}, None, "6 to 8"),
            ({9, 1, 3, 4, 5}, None, "1, 3 to 5, 9"),
            ({1, 2, 10, 11, 12, 13}, None, "1, 2, 10 to 13"),
            ({0x20, 0x21}, 2, "0x20, 0x21"),
            ({1, 2, 3}, 4, "0x0001 to 0x0003"),
        )
        for allowed, digits, text in cases:
            with self.subTest(allowed=allowed):
                self.assertEqual(_describe(frozenset(allowed), digits), text)

    def test_hexadecimal(self) -> None:
        """Zero is a number like any other; only a missing number gives no text."""
        self.assertEqual([format_hex(value, 2) for value in (None, 0, 0xFE, 0x4E5D)], ["", "0x00", "0xFE", "0x4E5D"])


class FillingTest(TimingObjectsMixin, TestCase):
    """The functions that fill empty values say what they filled."""

    def test_clock(self) -> None:
        """Only empty values are filled and named, and a row without a domain or role is left alone."""
        domain = self.make_domain()
        clock = ClockNode(domain=domain, role="t-gm", primary_reference="prtc-a", clock_class=7, priority2=1)
        filled = filling.fill_clock(clock)
        self.assertCountEqual(filled, ["priority1", "clock_accuracy", "offset_scaled_log_variance", "local_priority"])
        self.assertEqual((clock.clock_class, clock.priority2, clock.clock_accuracy), (7, 1, 0x21))
        self.assertEqual(filling.fill_clock(clock), [])
        for incomplete in (ClockNode(role="t-gm"), ClockNode(domain=domain), ClockNode(domain=domain, role="boundary")):
            self.assertEqual(filling.fill_clock(incomplete), [])
            self.assertIsNone(incomplete.priority1)

    def test_role_the_profile_does_not_know(self) -> None:
        """Nothing is filled under a profile that fills nothing or for a role the profile does not know."""
        for profile, role in (("g8275-1", "t-bc-p"), ("g8275-2", "t-bc"), ("ieee1588-e2e", "t-bc")):
            with self.subTest(profile=profile, role=role):
                clock = ClockNode(domain=self.make_domain(profile, profile), role=role)
                self.assertEqual(filling.fill_clock(clock), [])

    def test_port(self) -> None:
        """A port without a clock is left alone, and a filled one is not filled again."""
        self.assertEqual(filling.fill_port(TimingPort()), [])
        clock = self.make_clock(self.make_domain(), "BC", "t-bc")
        row = TimingPort(clock=clock, log_sync_interval=-3)
        self.assertCountEqual(
            filling.fill_port(row), ["local_priority", "log_announce_interval", "log_min_delay_req_interval"]
        )
        self.assertEqual((row.local_priority, row.log_sync_interval, row.log_announce_interval), (128, -3, -3))
        self.assertEqual(filling.fill_port(row), [])


class RuleAnswerTest(TimingObjectsMixin, TestCase):
    """What single checks answer about rows that are new, incomplete or without fault."""

    def test_rows_that_are_not_stored(self) -> None:
        """A new clock has no rank 1 source, and a row without its clock or domain is left to the field validation."""
        self.assertIsNone(active.rank1_source(ClockNode()))
        active.refuse_clock_on_save(ClockNode())
        port.refuse_on_save(TimingPort())
        self.assertIs(is_complete(ClockNode(role=""), "role"), False)

    def test_no_problem(self) -> None:
        """A source that closes no loop and a port in its place have no problem to report."""
        plan = self.make_chain(self.make_domain())
        first = plan.sources[2, 1]
        self.assertIsNone(source.loop_problem(first))
        self.assertIsNone(port.interface_problem(first.port))
        self.assertIsNone(port.ip_address_problem(first.port))
        self.assertEqual(active.active_problems(plan.gm, None), [])

    def test_backup_source_of_an_active_clock(self) -> None:
        """A backup source is not judged by the rule for the supply of an active clock; a lost primary one is."""
        plan = self.make_chain(self.make_domain(), active=True)
        bc, first = plan.clocks[2], plan.sources[3, 1]
        planned = self.make_clock(plan.domain, "Spare", "t-bc")
        backup = TimingSource(clock=bc, port=first.port, upstream=self.make_port(planned, "down"), rank=2)
        self.store(backup)
        first.rank = 3
        self.assert_refused(first, "The clock of this source is active and has to stay supplied.")
        self.assert_refused(first, "An active clock needs a primary reference or a rank 1 source.")


class StoredMeanwhileTest(TimingObjectsMixin, TestCase):
    """What is judged again when a row is stored, because another change can have come between."""

    def test_domain_of_the_clock_changed(self) -> None:
        """A port is refused when a fixed value of its domain is another one than when the port was filled."""
        domain = self.make_domain("E2E", "ieee1588-e2e")
        stored = self.make_port(self.make_clock(domain, "BC", "boundary"))
        port.refuse_on_save(stored)
        for name, value in (("transport", "udp-ipv4"), ("delay_mechanism", "p2p"), ("profile", "enterprise")):
            with self.subTest(name=name):
                before = getattr(domain, name)
                self.assertNotEqual(before, value)
                TimingDomain.objects.filter(pk=domain.pk).update(**{name: value})
                with self.assertRaisesMessage(AbortRequest, "The clock of the port was moved at the same time."):
                    port.refuse_on_save(stored)
                TimingDomain.objects.filter(pk=domain.pk).update(**{name: before})

    def test_clock_that_got_ports(self) -> None:
        """A clock cannot move, and takes no role its ports do not allow, when the ports came after the validation."""
        domain, other = self.make_domain(), self.make_domain("Other")
        clock = self.make_clock(domain, "BC", "t-bc")
        for name in ("eth1", "eth2"):
            self.make_port(clock, name)
        cases: tuple[tuple[str, Any, str], ...] = (
            ("domain", other, "The domain cannot change while the clock has ports."),
            ("device", self.make_device("Else"), "The device cannot change while the clock has ports."),
            ("role", "t-tsc", "Such a clock has one port only, but this clock has several."),
        )
        for name, value, message in cases:
            with self.subTest(name=name):
                changed = ClockNode.objects.get(pk=clock.pk)
                setattr(changed, name, value)
                with self.assertRaisesMessage(AbortRequest, message):
                    active.refuse_clock_on_save(changed)

    def test_unchanged_role_is_not_judged(self) -> None:
        """A clock whose ports do not fit its role, however that came about, can still be edited."""
        clock = self.make_clock(self.make_domain(), "TSC", "t-tsc")
        self.make_port(clock)
        clock.ports.update(master_only=True)
        check_role_change(clock)

    def test_port_that_keeps_its_interface(self) -> None:
        """A port that goes to another clock of the domain on the same interface is not in its own way."""
        members = [self.make_device(name) for name in ("M1", "M2")]
        self.make_chassis("Stack", *members)
        domain = self.make_domain()
        one, two = (self.make_clock(domain, member, "t-bc") for member in members)
        moved = self.make_port(one)
        moved.clock = two
        self.store(moved)
        self.assertEqual(TimingPort.objects.get(pk=moved.pk).clock, two)


class FirstRowDecidesTest(TimingObjectsMixin, TestCase):
    """A rule that asks whether there is any such row does not read all of them."""

    def rows_read(self, check: Any, row: Any, message: str) -> list[int]:
        """Return the number of rows each query of a check found, which refuses the row with this message."""

        def call() -> None:
            """Run the check."""
            with self.assertRaisesMessage(ValidationError, message):
                check(row)

        return [rows for _sql, rows in queries(call)]

    def test_any_row(self) -> None:
        """More ports with a quality level, and more clocks below a clock, are not read."""
        domain = self.make_domain(synce_option="option-1")
        clock = self.make_clock(domain, "BC", "t-bc")
        down = self.make_port(clock, "down")

        def add(number: int) -> None:
            """Create a clock that follows the first one through a port with a quality level."""
            lower = self.make_clock(domain, f"Lower {number}", "t-bc")
            self.make_source(self.make_port(lower, "up", synce_enabled=True, synce_ql_out="prc"), down)

        add(0)
        changed_domain = TimingDomain.objects.get(pk=domain.pk)
        changed_clock = ClockNode.objects.select_related("domain").get(pk=clock.pk)
        changed_domain.synce_option, changed_clock.role = "option-2", "t-tsc"
        cases = (
            (check_synce_option, changed_domain, "The SyncE option cannot change while a port of the domain has"),
            (check_role_change, changed_clock, "Such a clock is never an upstream, but another clock has this one"),
        )
        before = [self.rows_read(*case) for case in cases]
        for number in (1, 2, 3):
            add(number)
        for case, rows in zip(cases, before, strict=True):
            with self.subTest(check=case[0].__name__):
                self.assertEqual(self.rows_read(*case), rows)


class LookupMessageTest(TimingObjectsMixin, TestCase):
    """The messages of the search by name, for callers that show them as they are."""

    def test_messages(self) -> None:
        """Each message names what was looked for and where."""
        domain = self.make_domain("Metro")
        members = [self.make_device(name) for name in ("One", "Two", "Three")]
        self.make_chassis("Stack", *members)
        clock = self.make_clock(domain, members[0], "t-bc")
        for member in members[1:]:
            self.make_port(clock, self.make_interface(member, "eth1"))
        site = members[0].site.__class__.objects.create(name="Site 2", slug="site-2")
        for _number in range(2):
            twin = self.make_device("Twin", site=site)
            self.make_clock(domain, twin, "t-bc")
            site = members[0].site
        no_name = "A device without a name cannot be named here."
        several = "Several members of the virtual chassis of One have an interface named eth1."
        cases = (
            (lambda: lookup.find_device(""), lookup.NameNotFound, no_name),
            (lambda: lookup.find_device("X"), lookup.NameNotFound, "No device is named X."),
            (lambda: lookup.find_device("Twin"), lookup.NameAmbiguous, "Several devices are named Twin."),
            (lambda: lookup.find_clock(domain, ""), lookup.NameNotFound, no_name),
            (
                lambda: lookup.find_clock(domain, "Two"),
                lookup.NameNotFound,
                "Domain Metro has no clock on a device named Two.",
            ),
            (
                lambda: lookup.find_clock(domain, "Twin"),
                lookup.NameAmbiguous,
                "Domain Metro has several clocks on devices named Twin.",
            ),
            (
                lambda: lookup.find_interface(members[0], "eth9"),
                lookup.NameNotFound,
                "Neither One nor its virtual chassis has an interface named eth9.",
            ),
            (lambda: lookup.find_interface(members[0], "eth1"), lookup.NameAmbiguous, several),
            (
                lambda: lookup.find_port(clock, "eth9"),
                lookup.NameNotFound,
                "Clock One (Metro) has no port on interface eth9.",
            ),
            (lambda: lookup.find_port(clock, "eth1"), lookup.NameAmbiguous, several),
        )
        for call, kind, message in cases:
            with self.subTest(message=message):
                with self.assertRaises(kind) as caught:
                    call()
                self.assertEqual(caught.exception.messages, [message])
        self.assertIs(lookup.on_same_chassis(members[0], twin), False)

    def test_only_the_given_rows_count(self) -> None:
        """A device that may not be viewed is not found, and a device outside a chassis stands for itself alone."""
        one, other = self.make_device("One"), self.make_device("Other")
        self.assertEqual(lookup.find_device("One"), one)
        with self.assertRaises(lookup.NameNotFound):
            lookup.find_device("One", Device.objects.filter(pk=other.pk))
        self.assertEqual(list(lookup.chassis_devices(one)), [one])
