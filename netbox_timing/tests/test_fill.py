"""Empty values are filled with those the profile prescribes, and given values are kept."""

from typing import Any

from django.db import IntegrityError, transaction
from django.test import TestCase

from netbox_timing.models import ClockNode, TimingPort
from netbox_timing.tests.base import TimingObjectsMixin
from netbox_timing.tests.client import RequestsMixin, refusals

ATTRIBUTES = (
    "clock_class",
    "clock_accuracy",
    "offset_scaled_log_variance",
    "priority1",
    "priority2",
    "local_priority",
)
NOTHING = (None,) * 6
T_GM_PRTC_A = (6, 0x21, 0x4E5D, 128, 128, 128)
T_BC = (248, 0xFE, 0xFFFF, 128, 128, 128)
T_TSC = (255, 0xFE, 0xFFFF, 128, 255, 128)


def attributes(clock: ClockNode) -> tuple[int | None, ...]:
    """Return the six stored attributes of a clock."""
    return ClockNode.objects.values_list(*ATTRIBUTES).get(pk=clock.pk)


class FillTableTest(TimingObjectsMixin, TestCase):
    """The table of the values that are filled in."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a domain of each profile and one device."""
        cls.domains = cls.make_domain_per_profile()
        cls.device = cls.make_device("Device")

    def assert_filled(self, profile: str, role: str, expected: tuple[int | None, ...], **fields: Any) -> None:
        """Assert what ``save()`` alone stores for empty attributes, and that validation judges the same values."""
        with self.subTest(profile=profile, role=role, **fields):
            clock = ClockNode(domain=self.domains[profile], device=self.device, role=role, **fields)
            clock.save()
            self.assertEqual(attributes(clock), expected)
            clock.delete()
            judged = ClockNode(domain=self.domains[profile], device=self.device, role=role, **fields)
            self.assertEqual(refusals(judged), {})
            self.assertEqual(tuple(getattr(judged, name) for name in ATTRIBUTES), expected)

    def test_tgm_prtc_a(self) -> None:
        """A T-GM with PRTC-A."""
        for profile in ("g8275-1", "g8275-2"):
            self.assert_filled(profile, "t-gm", T_GM_PRTC_A, primary_reference="prtc-a")

    def test_tgm_prtc_b(self) -> None:
        """A T-GM with PRTC-B."""
        for profile in ("g8275-1", "g8275-2"):
            self.assert_filled(profile, "t-gm", (6, 0x21, 0x4932, 128, 128, 128), primary_reference="prtc-b")

    def test_tgm_eprtc(self) -> None:
        """A T-GM with ePRTC."""
        for profile in ("g8275-1", "g8275-2"):
            self.assert_filled(profile, "t-gm", (6, 0x20, 0x448D, 128, 128, 128), primary_reference="eprtc")

    def test_tgm_other_or_none(self) -> None:
        """A T-GM with another reference or none gets its priorities only."""
        for profile in ("g8275-1", "g8275-2"):
            for reference in ("gnss", "other", None):
                expected = (None, None, None, 128, 128, 128)
                self.assert_filled(profile, "t-gm", expected, primary_reference=reference)

    def test_boundary_roles(self) -> None:
        """The three telecom boundary clocks, whatever their reference is."""
        self.assert_filled("g8275-1", "t-bc", T_BC)
        self.assert_filled("g8275-1", "t-bc", T_BC, primary_reference="prtc-a")
        self.assert_filled("g8275-2", "t-bc-p", T_BC)
        self.assert_filled("g8275-2", "t-bc-a", T_BC)

    def test_tsc_roles(self) -> None:
        """The three telecom slave clocks."""
        self.assert_filled("g8275-1", "t-tsc", T_TSC)
        self.assert_filled("g8275-2", "t-tsc-p", T_TSC)
        self.assert_filled("g8275-2", "t-tsc-a", T_TSC)

    def test_packet_slave_master_ttc(self) -> None:
        """A packet slave gets its class; a packet master and a T-TC get nothing."""
        self.assert_filled("g8265-1", "packet-slave", (255, None, None, None, None, None))
        self.assert_filled("g8265-1", "packet-master", NOTHING)
        self.assert_filled("g8265-1", "packet-master", NOTHING, primary_reference="prtc-a")
        self.assert_filled("g8275-1", "t-tc", NOTHING)

    def test_other_profiles_not_filled(self) -> None:
        """Under the seven other profiles nothing is filled for any role."""
        others = set(self.domains) - {"g8275-1", "g8275-2", "g8265-1"}
        self.assertEqual(len(others), 7)
        for profile in sorted(others):
            for role in ("grandmaster", "ordinary", "boundary", "transparent"):
                self.assert_filled(profile, role, NOTHING)
            self.assert_filled(profile, "grandmaster", NOTHING, primary_reference="prtc-a")


class FillWithoutValidationTest(TimingObjectsMixin, TestCase):
    """``save()`` alone fills nothing for rows that validation would refuse."""

    def test_role_of_another_profile(self) -> None:
        """A role that the profile does not have gets no values."""
        clock = ClockNode(domain=self.make_domain(profile="g8275-2"), device=self.make_device("Device"), role="t-bc")
        clock.save()
        self.assertEqual(attributes(clock), NOTHING)

    def test_missing_related_rows(self) -> None:
        """A clock without a domain and a port without a clock are refused by the database, not by the filling."""
        device = self.make_device("Device")
        interface = self.make_interface(device, "eth1")
        for row in (ClockNode(device=device, role="t-bc"), TimingPort(interface=interface, master_only=False)):
            with self.subTest(model=type(row)), self.assertRaises(IntegrityError), transaction.atomic():
                row.save()


class FillWaysTest(RequestsMixin, TimingObjectsMixin, TestCase):
    """Every way of writing a clock fills the same values and keeps the given ones."""

    # Each differs from what the table has for a T-BC-P and is allowed there.
    GIVEN = (165, 0x22, 0x4E5D, 128, 7, 9)

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a domain and devices."""
        cls.domain = cls.make_domain("Metro")
        cls.partial = cls.make_domain("Partial", "g8275-2")
        cls.device = cls.make_device("Device")
        cls.second = cls.make_device("Device 2")

    def setUp(self) -> None:
        """Let a superuser send the requests."""
        self.login_admin()

    def test_given_value_kept(self) -> None:
        """A value that is not empty stays, also zero and after a change of role or reference."""
        given = dict(zip(ATTRIBUTES, self.GIVEN, strict=True))
        clock = self.make_clock(self.partial, self.device, "t-bc-p", **given)
        self.assertEqual(attributes(clock), self.GIVEN)
        zeros = self.make_clock(
            self.partial, self.second, "t-bc-p", clock_accuracy=0, offset_scaled_log_variance=0, priority2=0
        )
        self.assertEqual(attributes(zeros), (248, 0, 0, 128, 0, 128))

        # A change of reference and of role overwrites nothing; only emptied fields are filled again.
        gm = self.make_clock(self.domain, self.device, "t-gm", primary_reference="prtc-a")
        gm.primary_reference = "eprtc"
        self.store(gm)
        self.assertEqual(attributes(gm), T_GM_PRTC_A)
        gm.clock_accuracy = None
        self.store(gm)
        self.assertEqual(attributes(gm), (6, 0x20, 0x4E5D, 128, 128, 128))
        clock.role = "t-bc-a"
        self.store(clock)
        self.assertEqual(attributes(clock), self.GIVEN)
        for name in ATTRIBUTES:
            setattr(clock, name, None)
        clock.role = "t-tsc-p"
        self.store(clock)
        self.assertEqual(attributes(clock), T_TSC)

        # A save that is limited to one field stores the filled ones as well.
        gm.offset_scaled_log_variance = None
        gm.description = "not stored"
        gm.save(update_fields=["priority2"])
        self.assertEqual(attributes(gm), (6, 0x20, 0x448D, 128, 128, 128))
        self.assertEqual(ClockNode.objects.get(pk=gm.pk).description, "")

    def test_form(self) -> None:
        """The add form fills empty fields and keeps given ones; the edit form fills emptied fields again."""
        data: dict[str, Any] = {
            "device": self.device.pk,
            "domain": self.domain.pk,
            "status": "planned",
            "role": "t-gm",
            "primary_reference": "prtc-a",
            "priority2": 5,
        }
        response = self.client.post(self.page_url(ClockNode, "add"), data)
        self.assertEqual(response.status_code, 302)
        clock = ClockNode.objects.get()
        self.assertEqual(attributes(clock), (6, 0x21, 0x4E5D, 128, 5, 128))
        # The other fields are sent as they are stored, the class and the priority emptied.
        data |= {"clock_accuracy": 0x22, "offset_scaled_log_variance": 0x4E5D, "priority1": 128, "local_priority": 3}
        data["priority2"] = ""
        response = self.client.post(self.page_url(ClockNode, "edit", clock.pk), data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(attributes(clock), (6, 0x22, 0x4E5D, 128, 128, 3))

    def test_csv(self) -> None:
        """An import fills empty cells and missing columns, and an update fills an emptied cell."""
        messages = self.import_csv(
            ClockNode,
            "domain,device,status,role,primary_reference,clock_class,priority2",
            "Metro,Device,planned,t-gm,prtc-a,,5",
        )
        self.assertEqual(messages, [])
        clock = ClockNode.objects.get()
        self.assertEqual(attributes(clock), (6, 0x21, 0x4E5D, 128, 5, 128))
        self.assertEqual(self.import_csv(ClockNode, "id,priority2,local_priority", f"{clock.pk},,3"), [])
        self.assertEqual(attributes(clock), (6, 0x21, 0x4E5D, 128, 128, 3))

    def test_rest_create(self) -> None:
        """A REST create fills missing and null attributes, and the answer shows them."""
        response = self.rest(
            "post",
            ClockNode,
            {
                "device": self.device.pk,
                "domain": self.domain.pk,
                "role": "t-gm",
                "primary_reference": "prtc-a",
                "clock_class": None,
                "priority2": 5,
            },
        )
        self.assertEqual(response.status_code, 201, response.content)
        expected = (6, 0x21, 0x4E5D, 128, 5, 128)
        self.assertEqual(attributes(ClockNode.objects.get()), expected)
        self.assertEqual(tuple(response.json()[name] for name in ATTRIBUTES), expected)

    def test_rest_update_null(self) -> None:
        """A REST update with null fills the value again and leaves the others."""
        clock = self.make_clock(
            self.domain, self.device, "t-gm", primary_reference="prtc-a", priority2=5, clock_class=7
        )
        response = self.rest("patch", ClockNode, {"clock_class": None}, clock.pk)
        self.assertEqual(response.status_code, 200, response.content)
        expected = (6, 0x21, 0x4E5D, 128, 5, 128)
        self.assertEqual(attributes(clock), expected)
        self.assertEqual(tuple(response.json()[name] for name in ATTRIBUTES), expected)


class PortFillTest(TimingObjectsMixin, TestCase):
    """The empty message intervals of a port are filled where the profile has one value."""

    INTERVALS = (
        "log_announce_interval",
        "log_sync_interval",
        "log_min_delay_req_interval",
        "log_min_pdelay_req_interval",
    )

    def intervals(self, port: TimingPort) -> tuple[int | None, ...]:
        """Return the stored intervals of a port."""
        return TimingPort.objects.values_list(*self.INTERVALS).get(pk=port.pk)

    def test_intervals_filled_on_save(self) -> None:
        """Under G.8275.1 three intervals are filled, emptied ones again; other profiles fill none."""
        for profile, domain in self.make_domain_per_profile().items():
            role = {
                "g8275-1": "t-tc",
                "g8275-2": "t-bc-p",
                "g8265-1": "packet-slave",
            }.get(profile, "boundary")
            clock = self.make_clock(domain, f"Clock {profile}", role)
            interface = self.make_interface(clock.device, "eth1")
            port = TimingPort(clock=clock, interface=interface, master_only=False)
            port.save()
            with self.subTest(profile=profile):
                expected = (-3, -4, -4, None) if profile == "g8275-1" else (None,) * 4
                self.assertEqual(self.intervals(port), expected)
                priority = 128 if profile in ("g8275-1", "g8275-2") else None
                self.assertEqual(TimingPort.objects.get(pk=port.pk).local_priority, priority)
                port.log_sync_interval = None
                port.save(update_fields=["log_announce_interval"])
                self.assertEqual(self.intervals(port), expected)

    def test_given_interval_kept(self) -> None:
        """``save()`` overwrites no interval that is given; validation judges it."""
        clock = self.make_clock(self.make_domain(), "Clock", "t-bc")
        port = TimingPort(
            clock=clock, interface=self.make_interface(clock.device, "eth1"), master_only=False, log_sync_interval=0
        )
        port.save()
        self.assertEqual(self.intervals(port), (-3, 0, -4, None))
