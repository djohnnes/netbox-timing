"""Rules 2 to 5: role, PTP attributes, performance class and reference of a clock."""

from collections.abc import Iterable
from typing import Any

from dcim.models import Device
from django.test import TestCase

from netbox_timing.choices import ProfileChoices, RoleChoices
from netbox_timing.models import ClockNode, TimingDomain, TimingPort
from netbox_timing.tests.base import TimingObjectsMixin
from netbox_timing.tests.client import refusals

IEEE_ROLES = {"grandmaster", "ordinary", "boundary", "transparent"}
# The roles a clock can have under each profile.
ROLE_TABLE = {
    "g8275-1": {"t-gm", "t-bc", "t-tsc", "t-tc"},
    "g8275-2": {"t-gm", "t-bc-p", "t-bc-a", "t-tsc-p", "t-tsc-a"},
    "g8265-1": {"packet-master", "packet-slave"},
    "enterprise": IEEE_ROLES,
    "ieee1588-e2e": IEEE_ROLES,
    "ieee1588-p2p": IEEE_ROLES,
    "ieee1588-ha": IEEE_ROLES,
    "smpte-2059-2": IEEE_ROLES,
    "ieee-c37-238": IEEE_ROLES,
    "ieee-802-1as": IEEE_ROLES,
}
IEEE_PROFILES = [profile for profile, roles in ROLE_TABLE.items() if roles is IEEE_ROLES]
# Each role once, with a profile that has it.
PAIRS = [
    *(("g8275-1", role) for role in ("t-gm", "t-bc", "t-tsc", "t-tc")),
    *(("g8275-2", role) for role in ("t-bc-p", "t-bc-a", "t-tsc-p", "t-tsc-a")),
    *(("g8265-1", role) for role in ("packet-master", "packet-slave")),
    *(("ieee1588-ha", role) for role in sorted(IEEE_ROLES)),
]
PROFILE_LABELS = dict(ProfileChoices)
ROLE_LABELS = dict(RoleChoices)
ATTRIBUTES = (
    "clock_class",
    "clock_accuracy",
    "offset_scaled_log_variance",
    "priority1",
    "priority2",
    "local_priority",
)


class ClockRulesMixin(TimingObjectsMixin):
    """One domain of each profile and one device for clocks that are judged and not stored."""

    domains: dict[str, TimingDomain]
    device: Device

    @classmethod
    def setUpTestData(cls) -> None:
        """Create the domains and the device."""
        cls.domains = cls.make_domain_per_profile()
        cls.device = cls.make_device("Device")

    def clock(self, profile: str, role: str, **fields: Any) -> ClockNode:
        """Return a clock that is not stored."""
        return ClockNode(domain=self.domains[profile], device=self.device, role=role, **fields)


class RoleProfileTest(ClockRulesMixin, TestCase):
    """The role belongs to the profile of the domain."""

    def test_every_profile_role_pair(self) -> None:
        """Each of the ten profiles accepts exactly its own roles among all fourteen."""
        self.assertEqual(set(ROLE_TABLE), set(ProfileChoices.values()))
        self.assertEqual(len(RoleChoices.values()), 14)
        for profile, roles in ROLE_TABLE.items():
            for role in RoleChoices.values():
                text = f"The profile {PROFILE_LABELS[profile]} does not have the role {ROLE_LABELS[role]}."
                with self.subTest(profile=profile, role=role):
                    expected = {} if role in roles else {"role": [text]}
                    self.assertEqual(refusals(self.clock(profile, role)), expected)


class FrozenTest(TimingObjectsMixin, TestCase):
    """Domain and device stay while the clock has ports."""

    def test_domain_device(self) -> None:
        """Both are refused with a port and accepted when the port is gone."""
        clock = self.make_clock(self.make_domain("One"), "Device 1", RoleChoices.T_BC)
        domain, device = self.make_domain("Two"), self.make_device("Device 2")
        port = self.make_port(clock)
        texts = {
            "domain": "The domain cannot change while the clock has ports.",
            "device": "The device cannot change while the clock has ports.",
        }
        for changes in ({"domain": domain}, {"device": device}, {"domain": domain, "device": device}):
            with self.subTest(changes=list(changes)):
                changed = ClockNode.objects.get(pk=clock.pk)
                for field, value in changes.items():
                    setattr(changed, field, value)
                self.assertEqual(refusals(changed), {field: [texts[field]] for field in changes})
        port.delete()
        for field, value in (("domain", domain), ("device", device)):
            with self.subTest(accepted=field):
                changed = ClockNode.objects.get(pk=clock.pk)
                setattr(changed, field, value)
                self.store(changed)
                self.assertEqual(getattr(ClockNode.objects.get(pk=clock.pk), field), value)


class RoleChangeTest(TimingObjectsMixin, TestCase):
    """A role or ``slave_only`` changes only when the ports and sources that exist still fit."""

    NO_MASTER_PORT = "No port of such a clock is master only, but a port of this clock is."
    MASTER_PORTS = "Every port of such a clock is master only, but a port of this clock is not."
    ONE_PORT = "Such a clock has one port only, but this clock has several."
    NO_SOURCES = "Such a clock has no sources, but this clock has."
    NO_UPSTREAM = "Such a clock is never an upstream, but another clock has this one as a source."

    def changed(self, clock: ClockNode, **fields: Any) -> ClockNode:
        """Return the stored clock with other values and empty PTP attributes, so that only ports and sources count."""
        clock = ClockNode.objects.get(pk=clock.pk)
        for name in ATTRIBUTES:
            setattr(clock, name, None)
        for name, value in fields.items():
            setattr(clock, name, value)
        return clock

    def assert_stored(self, clock: ClockNode, **fields: Any) -> None:
        """Assert that a change is accepted and stored."""
        self.store(self.changed(clock, **fields))
        self.assertEqual(ClockNode.objects.values(*fields).get(pk=clock.pk), fields)

    def test_second_port_vs_tsc(self) -> None:
        """A T-BC with two ports cannot become a T-TSC; with one port it can."""
        clock = self.make_clock(self.make_domain(), "Clock", RoleChoices.T_BC)
        self.make_port(clock, "eth1")
        second = self.make_port(clock, "eth2")
        self.assertEqual(refusals(self.changed(clock, role="t-tsc")), {"role": [self.ONE_PORT]})
        second.delete()
        self.assert_stored(clock, role="t-tsc")

    def test_upstream_vs_tsc(self) -> None:
        """A T-BC that another clock follows cannot become a T-TSC."""
        domain = self.make_domain()
        clock = self.make_clock(domain, "Upstream", RoleChoices.T_BC)
        receiver = self.make_clock(domain, "Receiver", RoleChoices.T_BC)
        source = self.make_source(self.make_port(receiver), self.make_port(clock), rank=2)
        self.assertEqual(refusals(self.changed(clock, role="t-tsc")), {"role": [self.NO_UPSTREAM]})
        source.delete()
        self.assert_stored(clock, role="t-tsc")

    def test_sources_vs_gm(self) -> None:
        """A T-BC with a source cannot become a T-GM."""
        plan = self.make_chain(self.make_domain(), names=("GM", "BC"), roles=("t-gm", "t-bc"), performance_class=None)
        change = {"role": "t-gm", "primary_reference": "prtc-a"}
        self.assertEqual(refusals(self.changed(plan.clocks[1], **change)), {"role": [self.NO_SOURCES]})
        plan.sources[2, 1].delete()
        self.assert_stored(plan.clocks[1], **change)

    def test_slave_only_upstream(self) -> None:
        """An ordinary clock that another clock follows cannot become slave only."""
        domain = self.make_domain(profile=ProfileChoices.IEEE1588_HA)
        clock = self.make_clock(domain, "Upstream", RoleChoices.ORDINARY)
        receiver = self.make_clock(domain, "Receiver", RoleChoices.BOUNDARY)
        source = self.make_source(self.make_port(receiver), self.make_port(clock))
        self.assertEqual(refusals(self.changed(clock, slave_only=True)), {"slave_only": [self.NO_UPSTREAM]})
        # A boundary clock that becomes ordinary and slave only at once is judged in the same way.
        clock = self.changed(clock, role="boundary")
        self.store(clock)
        change = {"role": "ordinary", "slave_only": True}
        self.assertEqual(refusals(self.changed(clock, **change)), {"slave_only": [self.NO_UPSTREAM]})
        source.delete()
        self.assert_stored(clock, **change)

    def test_accepted(self) -> None:
        """A change that breaks neither rule 6 nor rule 9 is stored, whatever ports and sources there are."""
        plan = self.make_chain(self.make_domain(), names=("GM", "BC", "TSC"), roles=("t-gm", "t-bc", "t-tsc"))
        # Two ports, a source and a user below: a transparent clock may have them all, and so may a T-BC.
        self.assert_stored(plan.clocks[1], role="t-tc")
        self.assert_stored(plan.clocks[1], role="t-bc")
        # One port that receives.
        self.assert_stored(plan.clocks[2], role="t-bc")

        domain = self.make_domain("Lab", ProfileChoices.IEEE1588_HA)
        lab = self.make_chain(
            domain,
            names=("L1", "L2"),
            roles=("grandmaster", "boundary"),
            reference=None,
            performance_class=None,
        )
        self.make_port(lab.clocks[1], "second")
        self.assert_stored(lab.clocks[1], role="ordinary", slave_only=True)
        self.assert_stored(lab.clocks[1], role="boundary", slave_only=False)

    def test_master_port_vs_slave_only(self) -> None:
        """A master-only port keeps an ordinary clock from becoming slave only."""
        clock = self.make_clock(self.make_domain(profile=ProfileChoices.IEEE1588_HA), "Clock", RoleChoices.ORDINARY)
        self.make_port(clock, "eth1")
        port = self.make_port(clock, "eth2", master_only=True)
        self.assertEqual(refusals(self.changed(clock, slave_only=True)), {"slave_only": [self.NO_MASTER_PORT]})
        port.master_only = False
        self.store(port)
        self.assert_stored(clock, slave_only=True)

    def test_master_port_vs_transparent(self) -> None:
        """A master-only port keeps a clock from becoming transparent, under both kinds of profile."""
        for profile, role, transparent in (
            (ProfileChoices.IEEE1588_HA, "boundary", "transparent"),
            (ProfileChoices.G8275_1, "t-bc", "t-tc"),
        ):
            with self.subTest(profile=profile):
                clock = self.make_clock(self.make_domain(profile, profile), f"Clock {profile}", role)
                port = self.make_port(clock, master_only=True)
                self.assertEqual(refusals(self.changed(clock, role=transparent)), {"role": [self.NO_MASTER_PORT]})
                port.master_only = False
                self.store(port)
                self.assert_stored(clock, role=transparent)

    def test_opposite_master_only(self) -> None:
        """Between roles that ask for opposite values the ports are deleted first."""
        partial = self.make_domain("Partial", ProfileChoices.G8275_2)
        packet = self.make_domain("Packet", ProfileChoices.G8265_1)
        for number, (domain, role, other, text) in enumerate(
            (
                (partial, "t-gm", "t-tsc-p", self.NO_MASTER_PORT),
                (partial, "t-tsc-p", "t-gm", self.MASTER_PORTS),
                (packet, "packet-master", "packet-slave", self.NO_MASTER_PORT),
                (packet, "packet-slave", "packet-master", self.MASTER_PORTS),
            )
        ):
            with self.subTest(role=role, other=other):
                clock = self.make_clock(domain, f"Clock {number}", role)
                self.make_port(clock)
                self.assertEqual(refusals(self.changed(clock, role=other)), {"role": [text]})
                TimingPort.objects.filter(clock=clock).delete()
                self.assert_stored(clock, role=other)


class AttributeTest(ClockRulesMixin, TestCase):
    """The six PTP attributes match the profile and the role."""

    def assert_values(
        self, profile: str, role: str, field: str, accepted: Iterable[int], refused: Iterable[int], allowed: str
    ) -> None:
        """Assert which values of one attribute are accepted, and the message for the others.

        ``allowed`` is the list the message names; an empty text stands for a field that has to be empty.
        """
        names = {"profile": PROFILE_LABELS[profile], "role": ROLE_LABELS[role]}
        if allowed:
            text = f"Under the profile {names['profile']}, the role {names['role']} allows only: {allowed}."
        else:
            text = f"Under the profile {names['profile']}, this field has to be empty for the role {names['role']}."
        for value in accepted:
            with self.subTest(profile=profile, role=role, field=field, accepted=value):
                clock = self.clock(profile, role, **{field: value})
                self.assertEqual(refusals(clock), {})
                self.assertEqual(getattr(clock, field), value)
        for value in refused:
            with self.subTest(profile=profile, role=role, field=field, refused=value):
                self.assertEqual(refusals(self.clock(profile, role, **{field: value})), {field: [text]})

    def test_priority1_128(self) -> None:
        """Under G.8275.1 and G.8275.2 ``priority1`` is 128 for every role but T-TC."""
        for profile in ("g8275-1", "g8275-2"):
            for role in sorted(ROLE_TABLE[profile] - {"t-tc"}):
                self.assert_values(profile, role, "priority1", (128,), (0, 127, 129, 255), "128")
                clock = self.clock(profile, role)
                self.assertEqual(refusals(clock), {})
                self.assertEqual(clock.priority1, 128)

    def test_tgm_class(self) -> None:
        """A T-GM has one of six classes, under both profiles that know it."""
        for profile in ("g8275-1", "g8275-2"):
            self.assert_values(
                profile,
                "t-gm",
                "clock_class",
                (6, 7, 140, 150, 160, 248),
                (0, 5, 8, 135, 165, 255),
                "6, 7, 140, 150, 160, 248",
            )

    def test_tbc(self) -> None:
        """A T-BC has one of six classes, one accuracy and one variance."""
        self.assert_values(
            "g8275-1",
            "t-bc",
            "clock_class",
            (135, 140, 150, 160, 165, 248),
            (6, 7, 134, 255),
            "135, 140, 150, 160, 165, 248",
        )
        self.assert_values("g8275-1", "t-bc", "clock_accuracy", (0xFE,), (0, 0x21, 0xFD, 0xFF), "0xFE")
        self.assert_values("g8275-1", "t-bc", "offset_scaled_log_variance", (0xFFFF,), (0, 0x4E5D, 0xFFFE), "0xFFFF")

    def test_tbc_pa(self) -> None:
        """A T-BC-P and a T-BC-A have one of three classes; accuracy and variance are not checked."""
        for role in ("t-bc-p", "t-bc-a"):
            self.assert_values("g8275-2", role, "clock_class", (135, 165, 248), (6, 140, 150, 255), "135, 165, 248")
            self.assert_values("g8275-2", role, "clock_accuracy", (0, 0x21, 0xFE), (), "")
            self.assert_values("g8275-2", role, "offset_scaled_log_variance", (0, 0x4E5D, 0xFFFF), (), "")

    def test_tsc(self) -> None:
        """A T-TSC has one value for each of the four attributes the table names."""
        self.assert_values("g8275-1", "t-tsc", "clock_class", (255,), (6, 248, 254), "255")
        self.assert_values("g8275-1", "t-tsc", "clock_accuracy", (0xFE,), (0, 0x21, 0xFF), "0xFE")
        self.assert_values("g8275-1", "t-tsc", "offset_scaled_log_variance", (0xFFFF,), (0, 0xFFFE), "0xFFFF")
        self.assert_values("g8275-1", "t-tsc", "priority2", (255,), (0, 128, 254), "255")

    def test_tsc_pa(self) -> None:
        """A T-TSC-P and a T-TSC-A have class 248 or 255, also with several ports, and ``priority2`` 255."""
        for role in ("t-tsc-p", "t-tsc-a"):
            self.assert_values("g8275-2", role, "clock_class", (248, 255), (6, 135, 165, 254), "248, 255")
            self.assert_values("g8275-2", role, "priority2", (255,), (0, 128, 254), "255")
            stored = self.make_clock(self.domains["g8275-2"], f"With ports {role}", role)
            for name in ("eth1", "eth2"):
                self.make_port(stored, name)
                for value in (248, 255):
                    with self.subTest(role=role, ports=stored.ports.count(), clock_class=value):
                        stored.clock_class = value
                        self.assertEqual(refusals(stored), {})

    def test_packet_master(self) -> None:
        """A packet master has a class from 80 to 110."""
        self.assert_values("g8265-1", "packet-master", "clock_class", (80, 95, 110), (0, 6, 79, 111, 255), "80 to 110")

    def test_packet_slave(self) -> None:
        """A packet slave has class 255."""
        self.assert_values("g8265-1", "packet-slave", "clock_class", (255,), (0, 80, 248, 254), "255")

    def assert_all_empty(self, profile: str, role: str) -> None:
        """Assert that each of the six attributes is refused alone and that none is needed."""
        self.assertEqual(refusals(self.clock(profile, role)), {})
        for field in ATTRIBUTES:
            self.assert_values(profile, role, field, (), (1, 128, 255), "")

    def test_ttc_all_empty(self) -> None:
        """A T-TC has none of the six attributes."""
        self.assert_all_empty("g8275-1", "t-tc")

    def test_transparent_all_empty(self) -> None:
        """A transparent clock has none of the six attributes, under every profile that knows it."""
        for profile in IEEE_PROFILES:
            self.assert_all_empty(profile, "transparent")

    def test_g8265_others_empty(self) -> None:
        """Under G.8265.1 everything but the class is empty."""
        for role in ("packet-master", "packet-slave"):
            for field in ATTRIBUTES[1:]:
                self.assert_values("g8265-1", role, field, (), (1, 128, 255), "")

    def test_other_profiles(self) -> None:
        """Under all other profiles only the local priority is refused."""
        for profile in IEEE_PROFILES:
            for role in sorted(IEEE_ROLES - {"transparent"}):
                self.assert_values(profile, role, "local_priority", (), (1, 128, 255), "")
                for field in ATTRIBUTES[:5]:
                    highest = 65535 if field == "offset_scaled_log_variance" else 255
                    self.assert_values(profile, role, field, (0, 6, highest), (), "")

    def test_empty_passes(self) -> None:
        """A value for which the table has nothing to fill in stays empty and is accepted."""
        clock = self.clock("g8275-1", "t-gm", primary_reference="gnss")
        self.assertEqual(refusals(clock), {})
        self.assertEqual((clock.clock_class, clock.clock_accuracy, clock.offset_scaled_log_variance), (None,) * 3)
        clock = self.clock("g8265-1", "packet-master")
        self.assertEqual(refusals(clock), {})
        self.assertIsNone(clock.clock_class)

    def test_every_wrong_attribute_is_named(self) -> None:
        """Several wrong attributes are reported together, each at its own field."""
        clock = self.clock("g8275-1", "t-tsc", clock_class=6, priority2=128, clock_accuracy=0xFE)
        self.assertEqual(set(refusals(clock)), {"clock_class", "priority2"})


class PerformanceClassTest(ClockRulesMixin, TestCase):
    """The performance class exists for the telecom clocks that have one."""

    def test_every_role_class_pair(self) -> None:
        """Each of the fourteen roles accepts exactly its classes, and an empty one."""
        table = {
            "t-bc": "ABCD",
            "t-tsc": "ABCD",
            "t-tc": "ABC",
            "t-bc-p": "AB",
            "t-bc-a": "AB",
            "t-tsc-p": "AB",
            "t-tsc-a": "AB",
        }
        self.assertEqual({role for _, role in PAIRS}, set(RoleChoices.values()))
        for profile, role in PAIRS:
            classes = table.get(role, "")
            if classes:
                named = ", ".join(classes)
                text = f"The role {ROLE_LABELS[role]} allows only the performance classes {named}."
            else:
                text = f"The role {ROLE_LABELS[role]} has no performance class."
            self.assertEqual(refusals(self.clock(profile, role)), {})
            for value in "ABCD":
                with self.subTest(role=role, performance_class=value):
                    expected = {} if value in classes else {"performance_class": [text]}
                    self.assertEqual(refusals(self.clock(profile, role, performance_class=value)), expected)


class PrimaryReferenceTest(ClockRulesMixin, TestCase):
    """A primary reference belongs to clocks that can have one."""

    def test_every_role(self) -> None:
        """Each of the fourteen roles accepts every reference or none."""
        with_reference = {
            "t-gm",
            "t-bc",
            "t-bc-a",
            "t-tsc-a",
            "packet-master",
            "grandmaster",
            "ordinary",
            "boundary",
        }
        for profile, role in PAIRS:
            text = f"The role {ROLE_LABELS[role]} has no primary reference."
            self.assertEqual(refusals(self.clock(profile, role)), {})
            for reference in ("prtc-a", "prtc-b", "eprtc", "gnss", "other"):
                with self.subTest(role=role, reference=reference):
                    expected = {} if role in with_reference else {"primary_reference": [text]}
                    self.assertEqual(refusals(self.clock(profile, role, primary_reference=reference)), expected)

    def test_slave_only_refused(self) -> None:
        """An ordinary clock that is slave only has no reference."""
        clock = self.clock("ieee1588-ha", "ordinary", slave_only=True)
        self.assertEqual(refusals(clock), {})
        clock.primary_reference = "gnss"
        self.assertEqual(refusals(clock), {"primary_reference": ["A slave-only clock has no primary reference."]})
        clock.slave_only = False
        self.assertEqual(refusals(clock), {})
