"""Rule 1: a timing domain has the values its profile allows."""

from typing import Any

from django.test import TestCase, TransactionTestCase
from users.models import User

from netbox_timing.choices import ProfileChoices, RoleChoices
from netbox_timing.models import ClockNode, TimingDomain, TimingPort
from netbox_timing.tests.base import TimingObjectsMixin
from netbox_timing.tests.client import refusals
from netbox_timing.tests.connections import TwoConnectionsMixin, request_for

TRANSPORTS = {"ethernet", "udp-ipv4", "udp-ipv6"}
UDP = {"udp-ipv4", "udp-ipv6"}
MECHANISMS = {"e2e", "p2p"}
ANY_NUMBER = (0, 255)

# What each profile allows: lowest and highest domain number, transports, delay mechanisms.
PROFILE_TABLE: dict[str, tuple[tuple[int, int], set[str], set[str]]] = {
    "g8275-1": ((24, 43), {"ethernet"}, {"e2e"}),
    "g8275-2": ((44, 63), UDP, {"e2e"}),
    "g8265-1": ((4, 23), UDP, {"e2e"}),
    "enterprise": (ANY_NUMBER, UDP, {"e2e"}),
    "ieee1588-e2e": (ANY_NUMBER, TRANSPORTS, {"e2e"}),
    "ieee1588-p2p": (ANY_NUMBER, TRANSPORTS, {"p2p"}),
    "ieee1588-ha": (ANY_NUMBER, TRANSPORTS, MECHANISMS),
    "smpte-2059-2": (ANY_NUMBER, TRANSPORTS, MECHANISMS),
    "ieee-c37-238": (ANY_NUMBER, TRANSPORTS, MECHANISMS),
    "ieee-802-1as": (ANY_NUMBER, TRANSPORTS, MECHANISMS),
}
UNREAD_PROFILES = ("ieee1588-ha", "smpte-2059-2", "ieee-c37-238", "ieee-802-1as")


class ProfileTableTest(TimingObjectsMixin, TestCase):
    """Domain number, transport and delay mechanism match the profile."""

    def assert_accepted(self, profile: str, **fields: Any) -> None:
        """Assert that a domain with these values is stored with exactly these values."""
        with self.subTest(profile=profile, accepted=fields):
            domain = self.make_domain(f"Domain {TimingDomain.objects.count()}", profile, **fields)
            stored = TimingDomain.objects.values(*fields).get(pk=domain.pk)
            self.assertEqual(stored, fields)

    def assert_not_accepted(self, profile: str, field: str, value: Any, text: str) -> None:
        """Assert that one value alone is refused, at its own field and with the whole message."""
        with self.subTest(profile=profile, refused={field: value}):
            domain = TimingDomain(name="Refused", **self.domain_fields(profile, **{field: value}))
            self.assertEqual(refusals(domain), {field: [text]})

    def check_numbers(self, profile: str, label: str, lowest: int, highest: int) -> None:
        """Assert that both ends of a number range are accepted and their neighbours refused."""
        text = f"The profile {label} allows the domain numbers {lowest} to {highest}."
        for number in (lowest, highest):
            self.assert_accepted(profile, domain_number=number)
        for number in (lowest - 1, highest + 1):
            self.assert_not_accepted(profile, "domain_number", number, text)

    def test_unread_profiles_accept_anything(self) -> None:
        """A profile whose text was not read takes every transport, delay mechanism and number."""
        for profile in UNREAD_PROFILES:
            for transport in sorted(TRANSPORTS):
                for mechanism in sorted(MECHANISMS):
                    for number in ANY_NUMBER:
                        self.assert_accepted(
                            profile, transport=transport, delay_mechanism=mechanism, domain_number=number
                        )

    def test_g8275_1(self) -> None:
        """G.8275.1 has the numbers 24 to 43, Ethernet and E2E."""
        self.check_numbers("g8275-1", "G.8275.1", 24, 43)
        self.assert_accepted("g8275-1", transport="ethernet", delay_mechanism="e2e")
        for transport in sorted(UDP):
            self.assert_not_accepted(
                "g8275-1", "transport", transport, "The profile G.8275.1 allows only this transport: Ethernet."
            )
        self.assert_not_accepted(
            "g8275-1", "delay_mechanism", "p2p", "The profile G.8275.1 allows only this delay mechanism: E2E."
        )

    def test_g8275_2(self) -> None:
        """G.8275.2 has the numbers 44 to 63, UDP and E2E."""
        self.check_numbers("g8275-2", "G.8275.2", 44, 63)
        for transport in sorted(UDP):
            self.assert_accepted("g8275-2", transport=transport, delay_mechanism="e2e")
        self.assert_not_accepted(
            "g8275-2",
            "transport",
            "ethernet",
            "The profile G.8275.2 allows only this transport: UDP over IPv4, UDP over IPv6.",
        )
        self.assert_not_accepted(
            "g8275-2", "delay_mechanism", "p2p", "The profile G.8275.2 allows only this delay mechanism: E2E."
        )

    def test_g8265_1(self) -> None:
        """G.8265.1 has the numbers 4 to 23, UDP and E2E."""
        self.check_numbers("g8265-1", "G.8265.1", 4, 23)
        for transport in sorted(UDP):
            self.assert_accepted("g8265-1", transport=transport, delay_mechanism="e2e")
        self.assert_not_accepted(
            "g8265-1",
            "transport",
            "ethernet",
            "The profile G.8265.1 allows only this transport: UDP over IPv4, UDP over IPv6.",
        )
        self.assert_not_accepted(
            "g8265-1", "delay_mechanism", "p2p", "The profile G.8265.1 allows only this delay mechanism: E2E."
        )

    def test_enterprise(self) -> None:
        """The enterprise profile has every number, UDP and E2E."""
        for transport in sorted(UDP):
            for number in ANY_NUMBER:
                self.assert_accepted("enterprise", transport=transport, delay_mechanism="e2e", domain_number=number)
        self.assert_not_accepted(
            "enterprise",
            "transport",
            "ethernet",
            "The profile Enterprise (RFC 9760) allows only this transport: UDP over IPv4, UDP over IPv6.",
        )
        self.assert_not_accepted(
            "enterprise",
            "delay_mechanism",
            "p2p",
            "The profile Enterprise (RFC 9760) allows only this delay mechanism: E2E.",
        )

    def test_ieee1588_delay_mechanism(self) -> None:
        """Each of the two default profiles has its own delay mechanism and nothing else is checked."""
        for profile, mechanism, other, text in (
            ("ieee1588-e2e", "e2e", "p2p", "The profile IEEE 1588 end-to-end allows only this delay mechanism: E2E."),
            ("ieee1588-p2p", "p2p", "e2e", "The profile IEEE 1588 peer-to-peer allows only this delay mechanism: P2P."),
        ):
            for transport in sorted(TRANSPORTS):
                for number in ANY_NUMBER:
                    self.assert_accepted(profile, transport=transport, delay_mechanism=mechanism, domain_number=number)
            self.assert_not_accepted(profile, "delay_mechanism", other, text)

    def test_every_profile_number_transport_delay(self) -> None:
        """Every number, transport and delay mechanism is accepted exactly where the table names it."""
        self.assertEqual(set(PROFILE_TABLE), set(ProfileChoices.values()))
        for profile, ((lowest, highest), transports, mechanisms) in PROFILE_TABLE.items():
            for field, values, allowed in (
                ("domain_number", range(256), set(range(lowest, highest + 1))),
                ("transport", TRANSPORTS, transports),
                ("delay_mechanism", MECHANISMS, mechanisms),
            ):
                accepted = set()
                for value in values:
                    domain = TimingDomain(name="Tried", **self.domain_fields(profile, **{field: value}))
                    if not refusals(domain):
                        accepted.add(value)
                with self.subTest(profile=profile, field=field):
                    self.assertEqual(accepted, allowed)

    def test_unchecked_fields_accept_any(self) -> None:
        """A field that the table does not check takes every value, together with every other one."""
        for profile, ((lowest, highest), transports, mechanisms) in PROFILE_TABLE.items():
            numbers = ANY_NUMBER if (lowest, highest) == ANY_NUMBER else (lowest,)
            for number in numbers:
                for transport in sorted(transports):
                    for mechanism in sorted(mechanisms):
                        self.assert_accepted(
                            profile, domain_number=number, transport=transport, delay_mechanism=mechanism
                        )


class FrozenTest(TimingObjectsMixin, TestCase):
    """Profile, transport and delay mechanism cannot change while the domain has clocks."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a domain in which every one of the three fields could change."""
        cls.domain = cls.make_domain("Lab", ProfileChoices.IEEE1588_HA, domain_number=1)
        cls.other = cls.make_domain("Other", ProfileChoices.IEEE1588_HA)
        cls.changes = {
            "profile": ("smpte-2059-2", "The profile cannot change while the domain has clocks."),
            "transport": ("udp-ipv6", "The transport cannot change while the domain has clocks."),
            "delay_mechanism": ("p2p", "The delay mechanism cannot change while the domain has clocks."),
        }

    def test_frozen_with_clocks(self) -> None:
        """One clock is enough to keep the three fields; every other field can change."""
        self.make_clock(self.domain, "Clock", RoleChoices.ORDINARY)
        for field, (value, text) in self.changes.items():
            with self.subTest(field=field):
                domain = TimingDomain.objects.get(pk=self.domain.pk)
                setattr(domain, field, value)
                self.assert_refused(domain, text, field)
        domain = TimingDomain.objects.get(pk=self.domain.pk)
        for field, (value, _) in self.changes.items():
            setattr(domain, field, value)
        self.assertEqual(refusals(domain), {field: [text] for field, (_, text) in self.changes.items()})

        domain = TimingDomain.objects.get(pk=self.domain.pk)
        others = {"name": "Lab 2", "domain_number": 9, "synce_option": "option-2", "description": "Moved"}
        for field, value in others.items():
            setattr(domain, field, value)
        self.store(domain)
        self.assertEqual(TimingDomain.objects.values(*others).get(pk=domain.pk), others)

    def test_free_without_clocks(self) -> None:
        """Without a clock of its own a domain can change all three fields."""
        self.make_clock(self.other, "Clock", RoleChoices.ORDINARY)
        for field, (value, _) in self.changes.items():
            with self.subTest(field=field):
                domain = TimingDomain.objects.get(pk=self.domain.pk)
                setattr(domain, field, value)
                self.store(domain)
                self.assertEqual(getattr(TimingDomain.objects.get(pk=domain.pk), field), value)


class BudgetLimitsTest(TimingObjectsMixin, TestCase):
    """The network limit and the dynamic allowance belong together."""

    def limits(self, limit: int | None, allowance: int | None, profile: str = "g8275-1") -> TimingDomain:
        """Return a domain that is not stored and has these two limits."""
        fields = self.domain_fields(profile, network_limit_ns=limit, dynamic_allowance_ns=allowance)
        return TimingDomain(name="Limits", **fields)

    def test_together(self) -> None:
        """Both are set or neither is; the message stands at the one that is missing."""
        text = "The network limit and the dynamic allowance are set together."
        self.assertEqual(refusals(self.limits(1100, 200)), {})
        self.assertEqual(refusals(self.limits(None, None)), {})
        self.assertEqual(refusals(self.limits(1100, None)), {"dynamic_allowance_ns": [text]})
        self.assertEqual(refusals(self.limits(None, 200)), {"network_limit_ns": [text]})

    def test_only_g8275_1(self) -> None:
        """Every other profile refuses each of the two limits."""
        for profile in ProfileChoices.values():
            if profile == "g8275-1":
                continue
            with self.subTest(profile=profile):
                label = dict(ProfileChoices)[profile]
                text = f"The profile {label} has no time-error budget, so this field has to be empty."
                self.assertEqual(
                    refusals(self.limits(1100, 200, profile)),
                    {"network_limit_ns": [text], "dynamic_allowance_ns": [text]},
                )
                self.assertEqual(refusals(self.limits(1100, None, profile)), {"network_limit_ns": [text]})
                self.assertEqual(refusals(self.limits(None, 200, profile)), {"dynamic_allowance_ns": [text]})
                self.assertEqual(refusals(self.limits(None, None, profile)), {})

    def test_allowance_smaller(self) -> None:
        """The allowance is below the limit, by at least one."""
        text = "The dynamic allowance has to be smaller than the network limit."
        self.assertEqual(refusals(self.limits(1100, 1099)), {})
        for allowance in (1100, 1101):
            with self.subTest(allowance=allowance):
                self.assertEqual(refusals(self.limits(1100, allowance)), {"dynamic_allowance_ns": [text]})


class SynceOptionTest(TimingObjectsMixin, TestCase):
    """The SyncE option stays while a port of the domain has a quality level."""

    TEXT = "The SyncE option cannot change while a port of the domain has a quality level."

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a domain with option 1 and one clock."""
        cls.domain = cls.make_domain("SyncE", synce_option="option-1")
        cls.clock = cls.make_clock(cls.domain, "Clock", RoleChoices.T_BC)

    def changed(self, option: str | None) -> TimingDomain:
        """Return the domain with another option that is not stored."""
        domain = TimingDomain.objects.get(pk=self.domain.pk)
        domain.synce_option = option
        return domain

    def test_frozen_with_quality_level(self) -> None:
        """Either of the two levels on one port refuses another option and an empty one."""
        for field in ("synce_ql_out", "synce_ql_in_expected"):
            port = self.make_port(self.clock, field, synce_enabled=True, **{field: "prc"})
            for option in ("option-2", None):
                with self.subTest(field=field, option=option):
                    self.assertEqual(refusals(self.changed(option)), {"synce_option": [self.TEXT]})
            domain = self.changed("option-1")
            domain.description = f"Levels in {field}"
            self.store(domain)
            port.delete()

    def test_free_without(self) -> None:
        """A port without a level, or a level in another domain, does not matter."""
        self.make_port(self.clock, "eth1", synce_enabled=True)
        other = self.make_clock(self.make_domain("Other", synce_option="option-1"), "Other", RoleChoices.T_BC)
        self.make_port(other, "eth1", synce_enabled=True, synce_ql_out="prc")
        for option in ("option-2", None, "option-1"):
            with self.subTest(option=option):
                self.store(self.changed(option))
                self.assertEqual(TimingDomain.objects.get(pk=self.domain.pk).synce_option, option)


class DomainConcurrencyTest(TwoConnectionsMixin, TimingObjectsMixin, TransactionTestCase):
    """A domain is changed or deleted while another request stores a clock or a port in it."""

    PROFILE = "The profile cannot change while the domain has clocks."
    OPTION = "The SyncE option cannot change while a port of the domain has a quality level."

    def setUp(self) -> None:
        """Create the user, an empty domain and a clock that is not stored yet."""
        self.user = User.objects.create_superuser(username="planner")
        self.domain = self.make_domain("Metro")
        self.clock = ClockNode(domain=self.domain, device=self.make_device("One"), role="t-bc")
        self.clock.full_clean()

    def test_profile_changed_while_a_clock_is_stored(self) -> None:
        """The later change of the profile is refused, however it is made."""
        values = self.domain_fields(ProfileChoices.G8275_2)
        for way in ("edit page", "bulk edit page", "import page", "patch", "bulk patch"):
            with self.subTest(way=way):
                request = request_for(self.user, way, TimingDomain.objects.get(), values)
                self.assertIsNone(self.run_behind(self.clock.save, request))
                self.assertIn(request.status, (200, 400), request.body)
                self.assertIn(self.PROFILE, request.body)
                self.assertEqual(TimingDomain.objects.get().profile, ProfileChoices.G8275_1)
                self.clock.delete()

    def test_option_changed_while_a_level_is_stored(self) -> None:
        """The SyncE option cannot change while a port with a quality level is being stored."""
        TimingDomain.objects.update(synce_option="option-1")
        clock = self.make_clock(TimingDomain.objects.get(), "Two", "t-bc")
        port = TimingPort(
            clock=clock,
            interface=self.make_interface(clock.device, "eth1"),
            master_only=False,
            synce_enabled=True,
            synce_ql_out="prc",
        )
        port.full_clean()
        domain = TimingDomain.objects.get()
        domain.synce_option = "option-2"
        domain.full_clean()
        self.assert_aborted(self.run_behind(port.save, domain.save), self.OPTION)
        self.assertEqual(TimingDomain.objects.get().synce_option, "option-1")

    def test_deleted_while_a_clock_is_stored(self) -> None:
        """The later deletion finds the clock and is refused for it, on the pages and over REST."""
        for way in ("delete page", "bulk delete page", "delete", "bulk delete"):
            with self.subTest(way=way):
                request = request_for(self.user, way, TimingDomain.objects.get(), {})
                self.assertIsNone(self.run_behind(self.clock.save, request))
                self.assertEqual(request.status, 302 if way.endswith("page") else 409, request.body)
                self.assertTrue(ClockNode.objects.filter(domain=self.domain).exists())
                self.clock.delete()
