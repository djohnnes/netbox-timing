"""Rules 6 to 8: the interface, master_only, the intervals, the address and the quality levels of a port."""

from collections.abc import Callable
from functools import partial
from threading import Barrier
from typing import Any
from unittest.mock import patch

from dcim.models import Interface
from django.db import transaction
from django.forms import modelform_factory
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from ipam.models import IPAddress
from netbox.forms import NetBoxModelImportForm
from users.models import User
from utilities.exceptions import AbortRequest
from virtualization.models import Cluster, ClusterType, VirtualMachine, VMInterface

from netbox_timing.locking import lock_plan, lock_plans_of
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.tests.base import TimingObjectsMixin
from netbox_timing.tests.connections import OtherConnection, TwoConnectionsMixin, notice_deadlocks_at_once, request_for
from netbox_timing.views.port import TimingPortBulkImportView

NOT_ON_DEVICE = "The interface belongs neither to the device of the clock nor to a member of its virtual chassis."
SECOND_IN_DOMAIN = "Another clock of the same domain already has a port on this interface."
NOT_ASSIGNED = "The IP address is assigned neither to an interface of the clock's device"

IEEE_PROFILES = (
    "enterprise",
    "ieee1588-e2e",
    "ieee1588-p2p",
    "ieee1588-ha",
    "smpte-2059-2",
    "ieee-c37-238",
    "ieee-802-1as",
)


class InterfaceOwnerTest(TimingObjectsMixin, TestCase):
    """The interface is one of the clock's device or virtual chassis, and carries one port per domain."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a chassis of two devices with a clock on each, and a device outside it."""
        cls.domain = cls.make_domain()
        cls.one, cls.two, cls.other = (cls.make_device(name) for name in ("One", "Two", "Other"))
        cls.make_chassis("Chassis", cls.one, cls.two)
        cls.clock = cls.make_clock(cls.domain, cls.one, "t-bc")
        cls.second_clock = cls.make_clock(cls.domain, cls.two, "t-bc")

    def new_port(self, clock: ClockNode, interface: Interface) -> TimingPort:
        """Return a port that is not stored yet."""
        return TimingPort(clock=clock, interface=interface, master_only=False)

    def test_own_device(self) -> None:
        """An interface of the clock's own device is accepted, also when the device is in no chassis."""
        port = self.store(self.new_port(self.clock, self.make_interface(self.one, "eth1")))
        self.assertEqual(TimingPort.objects.get(pk=port.pk).interface.device, self.one)
        alone = self.make_clock(self.domain, self.other, "t-bc")
        port = self.store(self.new_port(alone, self.make_interface(self.other, "eth1")))
        self.assertEqual(TimingPort.objects.get(pk=port.pk).interface.device, self.other)

    def test_vc_member(self) -> None:
        """An interface of another member of the virtual chassis is accepted."""
        port = self.store(self.new_port(self.clock, self.make_interface(self.two, "eth1")))
        self.assertEqual(TimingPort.objects.get(pk=port.pk).interface.device, self.two)

    def test_other_device_refused(self) -> None:
        """An interface of a device outside the chassis is refused, for a new port and for a stored one."""
        outside = self.make_interface(self.other, "eth1")
        self.assert_refused(self.new_port(self.clock, outside), NOT_ON_DEVICE, "interface")
        alone = self.make_clock(self.domain, self.other, "t-bc")
        self.assert_refused(self.new_port(alone, self.make_interface(self.one, "eth1")), NOT_ON_DEVICE, "interface")
        port = self.make_port(self.clock, "eth2")
        port.interface = outside
        self.assert_refused(port, NOT_ON_DEVICE, "interface")

    def test_one_port_per_interface_and_domain(self) -> None:
        """A clock on another member cannot use an interface that carries a port of the domain."""
        shared = self.make_interface(self.one, "eth1")
        port = self.make_port(self.clock, shared)
        self.assert_refused(self.new_port(self.second_clock, shared), SECOND_IN_DOMAIN, "interface")
        port.full_clean()
        port.delete()
        self.store(self.new_port(self.second_clock, shared))
        self.assertEqual(TimingPort.objects.get(interface=shared).clock, self.second_clock)

    def test_other_domain_shares(self) -> None:
        """Clocks of two domains can use the same interface."""
        shared = self.make_interface(self.one, "eth1")
        self.make_port(self.clock, shared)
        elsewhere = self.make_clock(self.make_domain("Elsewhere"), self.one, "t-bc")
        self.store(self.new_port(elsewhere, shared))
        self.assertCountEqual(
            TimingPort.objects.filter(interface=shared).values_list("clock", flat=True), [self.clock.pk, elsewhere.pk]
        )

    def test_interface_domain_refused(self) -> None:
        """A stored port cannot move to an interface that carries a port of the domain."""
        used = self.make_port(self.clock, "eth1").interface
        port = self.make_port(self.second_clock, "eth1")
        own = port.interface
        port.interface = used
        self.assert_refused(port, SECOND_IN_DOMAIN, "interface")
        port.refresh_from_db()
        self.assertEqual(port.interface, own)

    def test_second_port_of_the_clock_refused(self) -> None:
        """A clock cannot have two ports on one interface, and the rule says so itself."""
        port = self.make_port(self.clock, "eth1")
        message = "The clock already has a port on this interface."
        self.assert_refused(self.new_port(self.clock, port.interface), message, "interface")

    def test_csv_update_without_clock_column(self) -> None:
        """An update by ID that has the interface column alone is refused with a message and changes nothing."""
        used = self.make_port(self.clock, "eth1").interface
        free = self.make_interface(self.two, "eth2")
        port = self.make_port(self.second_clock, "eth1")
        own = port.interface
        user = self.make_user("importer")
        user.is_superuser = True
        user.save()
        self.client.force_login(user)
        # A form that reads the interface by its ID; the view removes the fields that are no columns.
        form = modelform_factory(TimingPort, form=NetBoxModelImportForm, fields=("clock", "interface", "master_only"))
        url = reverse("plugins:netbox_timing:timingport_bulk_import")
        with patch.object(TimingPortBulkImportView, "model_form", form):
            data = {"format": "csv", "csv_delimiter": ",", "data": f"id,interface\n{port.pk},{used.pk}"}
            response = self.client.post(url, data)
            self.assertContains(response, SECOND_IN_DOMAIN, status_code=200)
            port.refresh_from_db()
            self.assertEqual(port.interface, own)
            data["data"] = f"id,interface\n{port.pk},{free.pk}"
            self.assertEqual(self.client.post(url, data).status_code, 302)
        port.refresh_from_db()
        self.assertEqual(port.interface, free)


class MasterOnlyTest(TimingObjectsMixin, TestCase):
    """The role of the clock and the sources of a port decide which values of ``master_only`` it can have."""

    # The values each role accepts, by profile.
    ACCEPTED = {
        "g8275-1": {"t-gm": {True, False}, "t-bc": {True, False}, "t-tsc": {False}, "t-tc": {False}},
        "g8275-2": {
            "t-gm": {True},
            "t-bc-p": {True, False},
            "t-bc-a": {True, False},
            "t-tsc-p": {False},
            "t-tsc-a": {False},
        },
        "g8265-1": {"packet-master": {True}, "packet-slave": {False}},
        **{
            profile: {
                "grandmaster": {True, False},
                "ordinary": {True, False},
                "boundary": {True, False},
                "transparent": {False},
            }
            for profile in IEEE_PROFILES
        },
    }

    def assert_values(self, clock: ClockNode, accepted: set[bool]) -> None:
        """Assert which values of ``master_only`` a new port of the clock can have."""
        interface = self.make_interface(clock.device, "eth1")
        for value in (True, False):
            port = TimingPort(clock=clock, interface=interface, master_only=value)
            with self.subTest(clock=clock, role=clock.role, slave_only=clock.slave_only, master_only=value):
                if value not in accepted:
                    text = "cannot be master only" if value else "has to be master only"
                    self.assert_refused(port, text, "master_only")
                    continue
                self.store(port)
                self.assertIs(TimingPort.objects.get(pk=port.pk).master_only, value)
                port.delete()

    def test_every_role(self) -> None:
        """Slave and transparent roles need no, a G.8275.2 T-GM and a packet master yes; others can have both."""
        for profile, domain in self.make_domain_per_profile().items():
            for role, accepted in self.ACCEPTED[profile].items():
                self.assert_values(self.make_clock(domain, f"{profile} {role}", role), accepted)
            if "ordinary" in self.ACCEPTED[profile]:
                clock = self.make_clock(domain, f"{profile} slave only", "ordinary", slave_only=True)
                self.assert_values(clock, {False})

    def test_receiving_port(self) -> None:
        """A receiving port cannot become master only; an upstream port can, and so can the port without its source."""
        source = self.make_chain(self.make_domain()).sources[3, 1]
        port, upstream = source.port, source.upstream
        upstream.master_only = True
        self.store(upstream)
        port.master_only = True
        message = "The port cannot be master only while it is the receiving port of a source."
        self.assert_refused(port, message, "master_only")
        self.assertIs(TimingPort.objects.get(pk=port.pk).master_only, False)
        source.delete()
        self.store(port)
        self.assertIs(TimingPort.objects.get(pk=port.pk).master_only, True)


class TscPortTest(TimingObjectsMixin, TestCase):
    """A T-TSC has one port."""

    def test_one_port(self) -> None:
        """The second port of a T-TSC is refused; T-TSC-P and T-TSC-A can have several."""
        clock = self.make_clock(self.make_domain(), "TSC", "t-tsc")
        first = self.make_port(clock, "eth1")
        first.full_clean()
        second = TimingPort(clock=clock, interface=self.make_interface(clock.device, "eth2"), master_only=False)
        self.assert_refused(second, "A clock with the role T-TSC has one port only.", "clock")
        domain = self.make_domain("Partial", "g8275-2")
        for role in ("t-tsc-p", "t-tsc-a"):
            with self.subTest(role=role):
                clock = self.make_clock(domain, role, role)
                self.make_port(clock, "eth1")
                self.make_port(clock, "eth2")
                self.assertEqual(clock.ports.count(), 2)


class IntervalTest(TimingObjectsMixin, TestCase):
    """The message intervals match the profile and the delay mechanism."""

    ANNOUNCE = "log_announce_interval"
    SYNC = "log_sync_interval"
    DELAY = "log_min_delay_req_interval"
    PDELAY = "log_min_pdelay_req_interval"

    def new_port(self, profile: str, role: str, **domain_fields: str) -> TimingPort:
        """Return a valid port, not stored yet, in a new domain with this profile."""
        name = " ".join((profile, *domain_fields.values()))
        clock = self.make_clock(self.make_domain(name, profile, **domain_fields), name, role)
        interface = self.make_interface(clock.device, "eth1")
        return TimingPort(clock=clock, interface=interface, master_only=False)

    def assert_range(self, port: TimingPort, field: str, low: int, high: int, message: str) -> None:
        """Assert that both bounds of an interval are accepted and the values next to them refused."""
        for value in (low, high):
            with self.subTest(field=field, value=value):
                setattr(port, field, value)
                port.full_clean()
                self.assertEqual(getattr(port, field), value)
        for value in (low - 1, high + 1):
            with self.subTest(field=field, value=value):
                setattr(port, field, value)
                self.assert_refused(port, message, field)
        setattr(port, field, None)

    def assert_empty_stays(self, port: TimingPort) -> None:
        """Assert that a port without intervals is stored without them."""
        self.store(port)
        port.refresh_from_db()
        self.assertEqual([getattr(port, field) for field in (self.ANNOUNCE, self.SYNC, self.DELAY)], [None] * 3)

    def test_g8275_1_fill(self) -> None:
        """Each empty interval is filled on save, whichever of the others is given."""
        expected = {self.ANNOUNCE: -3, self.SYNC: -4, self.DELAY: -4}
        port = self.new_port("g8275-1", "t-bc")
        self.store(port)
        for emptied in expected:
            with self.subTest(emptied=emptied):
                setattr(port, emptied, None)
                port.save()
                port.refresh_from_db()
                self.assertEqual({field: getattr(port, field) for field in expected}, expected)
        self.assertIsNone(port.log_min_pdelay_req_interval)

    def test_g8275_1_refused(self) -> None:
        """Every other value than the one of the profile is refused."""
        port = self.new_port("g8275-1", "t-bc")
        for field, value in ((self.ANNOUNCE, -3), (self.SYNC, -4), (self.DELAY, -4)):
            self.assert_range(port, field, value, value, f"Under G.8275.1 the value has to be {value}.")
            setattr(port, field, 0)
            self.assert_refused(port, f"Under G.8275.1 the value has to be {value}.", field)
            setattr(port, field, None)

    def test_g8275_2(self) -> None:
        """Announce is -3 to 0, sync and delay request are -7 to 0, and empty values stay empty."""
        port = self.new_port("g8275-2", "t-bc-p")
        for field, low in ((self.ANNOUNCE, -3), (self.SYNC, -7), (self.DELAY, -7)):
            self.assert_range(port, field, low, 0, f"Under G.8275.2 the value has to be from {low} to 0.")
        self.assert_empty_stays(port)

    def test_g8265_1(self) -> None:
        """Announce is -3 to 4, sync and delay request are -7 to 4."""
        port = self.new_port("g8265-1", "packet-slave")
        for field, low in ((self.ANNOUNCE, -3), (self.SYNC, -7), (self.DELAY, -7)):
            self.assert_range(port, field, low, 4, f"Under G.8265.1 the value has to be from {low} to 4.")
        self.assert_empty_stays(port)

    def test_enterprise(self) -> None:
        """Announce is 0, sync and delay request are -7 to 7."""
        port = self.new_port("enterprise", "boundary")
        prefix = "Under Enterprise (RFC 9760) the value has to be"
        self.assert_range(port, self.ANNOUNCE, 0, 0, f"{prefix} 0.")
        for field in (self.SYNC, self.DELAY):
            self.assert_range(port, field, -7, 7, f"{prefix} from -7 to 7.")
        self.assert_empty_stays(port)

    def test_unchecked_profiles(self) -> None:
        """The other profiles accept every value the fields can hold, and no value beyond."""
        for profile in IEEE_PROFILES[1:]:
            port = self.new_port(profile, "boundary")
            request = self.PDELAY if profile == "ieee1588-p2p" else self.DELAY
            for field in (self.ANNOUNCE, self.SYNC, request):
                with self.subTest(profile=profile):
                    self.assert_range(port, field, -128, 127, "Ensure this value is")

    def test_delay_mechanism_match(self) -> None:
        """The delay request interval needs E2E and the peer delay request interval P2P."""
        for mechanism, used, unused in (("e2e", self.DELAY, self.PDELAY), ("p2p", self.PDELAY, self.DELAY)):
            port = self.new_port("ieee1588-ha", "boundary", delay_mechanism=mechanism)
            message = f"This interval is not used with the delay mechanism {mechanism.upper()}."
            with self.subTest(mechanism=mechanism):
                setattr(port, unused, 0)
                self.assert_refused(port, message, unused)
                setattr(port, unused, None)
                setattr(port, used, 0)
                self.store(port)
                port.refresh_from_db()
                self.assertEqual((getattr(port, used), getattr(port, unused)), (0, None))


class IpTest(TimingObjectsMixin, TestCase):
    """The IP address is assigned to the clock's device or chassis and has the family of the transport."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a port in a domain over IPv4 and one over IPv6, both on a chassis of two devices."""
        cls.one, cls.two, cls.other = (cls.make_device(name) for name in ("One", "Two", "Other"))
        cls.make_chassis("Chassis", cls.one, cls.two)
        cls.interface = cls.make_interface(cls.one, "eth1")
        cls.port, cls.port6 = (
            cls.make_port(
                cls.make_clock(cls.make_domain(transport, "g8275-2", transport=transport), cls.one, "t-bc-p"),
                cls.interface,
            )
            for transport in ("udp-ipv4", "udp-ipv6")
        )

    def assert_accepted(self, port: TimingPort, address: IPAddress) -> None:
        """Assert that the port can be stored with this address."""
        port.ip_address = address
        self.store(port)
        self.assertEqual(TimingPort.objects.get(pk=port.pk).ip_address, address)

    def test_assignment(self) -> None:
        """An address of the device or a chassis member is accepted; no other one is."""
        self.assert_accepted(self.port, self.make_address(self.interface, "192.0.2.1/32"))
        member = self.make_address(self.make_interface(self.two, "lo0"), "192.0.2.2/32")
        self.assert_accepted(self.port, member)
        cluster = Cluster.objects.create(name="Cluster", type=ClusterType.objects.create(name="Type", slug="type"))
        machine = VirtualMachine.objects.create(name="Machine", cluster=cluster)
        refused = {
            "unassigned": None,
            "virtual machine": VMInterface.objects.create(virtual_machine=machine, name="eth0"),
            "other device": self.make_interface(self.other, "eth1"),
        }
        for number, (case, target) in enumerate(refused.items(), start=10):
            with self.subTest(case=case):
                self.port.ip_address = self.make_address(target, f"192.0.2.{number}/32")
                self.assert_refused(self.port, NOT_ASSIGNED, "ip_address")
        self.assertEqual(TimingPort.objects.get(pk=self.port.pk).ip_address, member)

    def test_family(self) -> None:
        """Each UDP transport accepts the addresses of its own IP version only, and Ethernet none."""
        address = self.make_address(self.interface, "192.0.2.1/32")
        address6 = self.make_address(self.interface, "2001:db8::1/128")
        self.assert_accepted(self.port, address)
        self.assert_accepted(self.port6, address6)
        self.port.ip_address = address6
        self.assert_refused(self.port, "The transport UDP over IPv4 needs an IPv4 address.", "ip_address")
        self.port6.ip_address = address
        self.assert_refused(self.port6, "The transport UDP over IPv6 needs an IPv6 address.", "ip_address")
        clock = self.make_clock(self.make_domain(), self.one, "t-bc")
        port = TimingPort(clock=clock, interface=self.interface, master_only=False, ip_address=address)
        self.assert_refused(port, "A port has an IP address only with a UDP transport.", "ip_address")


class ProfileFieldTest(TimingObjectsMixin, TestCase):
    """The local priority and the multicast address exist only under the profiles that define them."""

    def test_local_priority_and_multicast_address(self) -> None:
        """G.8275.1 has both, G.8275.2 the local priority, and every other profile neither."""
        known = {"g8275-1": {"local_priority", "multicast_address"}, "g8275-2": {"local_priority"}}
        values = {"local_priority": 7, "multicast_address": "01-1B-19-00-00-00"}
        for profile, domain in self.make_domain_per_profile().items():
            role = {"g8275-1": "t-bc", "g8275-2": "t-bc-p", "g8265-1": "packet-slave"}.get(profile, "boundary")
            port = self.make_port(self.make_clock(domain, profile, role))
            for field, value in values.items():
                with self.subTest(profile=profile, field=field):
                    before = getattr(port, field)
                    setattr(port, field, value)
                    if field in known.get(profile, ()):
                        port.full_clean()
                    else:
                        text = f"under {domain.get_profile_display()}."
                        self.assert_refused(port, f"A port has no {field.replace('_', ' ')} {text}", field)
                    setattr(port, field, before)


class QualityLevelRuleTest(TimingObjectsMixin, TestCase):
    """The quality levels need SyncE on the port and belong to the option of the domain."""

    FIELDS = ("synce_ql_out", "synce_ql_in_expected")
    LEVELS = {
        "option-1": {"eprtc", "prtc", "eprc", "prc", "ssu-a", "ssu-b", "esec", "sec", "dnu"},
        "option-2": {
            *("eprtc", "prtc", "eprc", "prs", "stu", "st2", "tnc"),
            *("st3e", "esec", "st3", "smc", "prov", "dus"),
        },
    }

    def port_with(self, option: str | None) -> TimingPort:
        """Return a stored port with SyncE in a new domain that has this option."""
        name = f"Domain {option}"
        clock = self.make_clock(self.make_domain(name, synce_option=option), name, "t-bc")
        return self.make_port(clock, synce_enabled=True)

    def test_needs_enabled(self) -> None:
        """Each level is refused while SyncE is off, and accepted when it is on."""
        port = self.port_with("option-1")
        for field in self.FIELDS:
            with self.subTest(field=field):
                setattr(port, field, "prc")
                port.synce_enabled = False
                self.assert_refused(port, "A quality level needs SyncE to be enabled on the port.", field)
                port.synce_enabled = True
                self.store(port)
                self.assertEqual(getattr(TimingPort.objects.get(pk=port.pk), field), "prc")
                setattr(port, field, None)

    def test_needs_option(self) -> None:
        """Each level is refused in a domain without an option; SyncE without a level is accepted there."""
        port = self.port_with(None)
        port.full_clean()
        for field in self.FIELDS:
            with self.subTest(field=field):
                setattr(port, field, "prtc")
                self.assert_refused(port, "A quality level needs a SyncE option on the domain.", field)
                setattr(port, field, None)

    def test_belongs_to_option(self) -> None:
        """Each option accepts its own levels and refuses those that only the other one has."""
        for number, (option, levels) in enumerate(self.LEVELS.items(), start=1):
            port = self.port_with(option)
            for field in self.FIELDS:
                for level in set().union(*self.LEVELS.values()):
                    with self.subTest(option=option, field=field, level=level):
                        setattr(port, field, level)
                        if level in levels:
                            port.full_clean()
                        else:
                            message = f"Option {number}, the SyncE option of the domain, does not have this"
                            self.assert_refused(port, message, field)
                setattr(port, field, None)


class PortConcurrencyTest(TwoConnectionsMixin, TimingObjectsMixin, TransactionTestCase):
    """Saves on two database connections cannot break a rule about ports together."""

    def setUp(self) -> None:
        """Create a chassis of two devices with a clock on each, and one new port for each on the same interface."""
        self.domain = self.make_domain(synce_option="option-1")
        one, two = self.make_device("One"), self.make_device("Two")
        self.make_chassis("Chassis", one, two)
        self.clocks = [self.make_clock(self.domain, device, "t-bc") for device in (one, two)]
        self.shared = self.make_interface(one, "shared")
        self.rivals = [TimingPort(clock=clock, interface=self.shared, master_only=False) for clock in self.clocks]
        for port in self.rivals:
            port.full_clean()

    def test_one_interface_in_one_domain(self) -> None:
        """The second save waits for the first, sees its port and is refused, whichever clock is first."""
        for first, second in (self.rivals, self.rivals[::-1]):
            with self.subTest(first=str(first)):
                self.assert_aborted(self.run_behind(first.save, second.save), SECOND_IN_DOMAIN)
                self.assertEqual(list(TimingPort.objects.all()), [first])
                first.delete()

    def test_one_interface_started_together(self) -> None:
        """Without any order between them, exactly one of the two saves succeeds."""
        self.assert_one_aborted(self.run_together(*(port.save for port in self.rivals)), SECOND_IN_DOMAIN)
        self.assertEqual(TimingPort.objects.count(), 1)

    def test_stored_port_moves_to_the_interface(self) -> None:
        """A stored port that moves to the interface is held to the same rule as a new one."""
        port = self.make_port(self.clocks[1], "own")
        port.interface = self.shared
        port.full_clean()
        self.assert_aborted(self.run_behind(self.rivals[0].save, port.save), SECOND_IN_DOMAIN)
        self.assertEqual(TimingPort.objects.get(pk=port.pk).interface.name, "own")

    def test_stale_copy_does_not_bring_the_interface_back(self) -> None:
        """A port that was read before it left the interface cannot be saved over the port that took its place."""
        port = self.store(self.rivals[0])
        stale = TimingPort.objects.get(pk=port.pk)
        stale.delay_asymmetry_ns = 5

        def replace() -> None:
            """Move the port away and give its interface to the other clock."""
            port.interface = self.make_interface(self.clocks[0].device, "free")
            port.save()
            self.rivals[1].save()

        self.assert_aborted(self.run_behind(replace, stale.save), SECOND_IN_DOMAIN)
        self.assertEqual(TimingPort.objects.get(interface=self.shared), self.rivals[1])

    def test_single_port_of_a_tsc(self) -> None:
        """Two first ports of a T-TSC cannot be stored together."""
        clock = self.make_clock(self.domain, "TSC", "t-tsc")
        ports = [
            TimingPort(clock=clock, interface=self.make_interface(clock.device, name), master_only=False)
            for name in ("eth1", "eth2")
        ]
        for port in ports:
            port.full_clean()
        message = "A clock with the role T-TSC has one port only."
        self.assert_aborted(self.run_behind(ports[0].save, ports[1].save), message)
        self.assertEqual(clock.ports.get(), ports[0])

    def test_changed_clock_and_domain(self) -> None:
        """A port is judged by the role and the SyncE option that hold behind the lock."""
        port = self.rivals[0]
        port.master_only, port.synce_enabled, port.synce_ql_out = True, True, "prc"
        port.full_clean()
        clocks, domains = ClockNode.objects.filter(pk=port.clock_id), TimingDomain.objects.all()

        def change_role() -> None:
            """Change the role as a writer that locks the domain first."""
            lock_plans_of(clocks)
            clocks.update(role="t-tc")

        message = "A port of a clock with the role T-TC cannot be master only."
        self.assert_aborted(self.run_behind(change_role, port.save), message)
        clocks.update(role="t-bc")
        message = "A quality level needs a SyncE option on the domain."
        self.assert_aborted(self.run_behind(lambda: domains.update(synce_option=None), port.save), message)
        self.assertFalse(TimingPort.objects.exists())

    def test_deleted_clock(self) -> None:
        """A port whose clock is being deleted is refused with a message."""
        clock = ClockNode.objects.get(pk=self.clocks[0].pk)
        message = "The clock of the port no longer exists."
        self.assert_aborted(self.run_behind(clock.delete, self.rivals[0].save), message)

    def test_deletion_takes_what_was_stored_meanwhile(self) -> None:
        """A clock is deleted with the port, and a port with the source, that was stored while the deletion waited."""
        port = self.rivals[0]
        clock = ClockNode.objects.get(pk=port.clock_id)
        self.assertIsNone(self.run_behind(port.save, clock.delete))
        self.assertEqual(TimingPort.objects.count(), 0)
        port, upstream = self.store(self.rivals[1]), self.make_clock(self.domain, "GM", "t-gm")
        source = TimingSource(clock=port.clock, port=port, upstream=self.make_port(upstream), rank=1)
        source.full_clean()
        self.assertIsNone(self.run_behind(source.save, TimingPort.objects.get(pk=port.pk).delete))
        self.assertEqual(list(TimingPort.objects.all()), [source.upstream])
        self.assertEqual(TimingSource.objects.count(), 0)

    def test_moved_clock(self) -> None:
        """A port is refused when its clock went to another domain while the save waited."""
        elsewhere = self.make_domain("Elsewhere")
        clocks = ClockNode.objects.filter(pk=self.clocks[0].pk)

        def move() -> None:
            """Move the clock as a writer that locks its domain first."""
            lock_plans_of(clocks)
            clocks.update(domain=elsewhere)

        message = "The row was moved to another timing domain at the same time. Please try again."
        self.assert_aborted(self.run_behind(move, self.rivals[0].save), message)

    def test_cascade_and_bulk_save_do_not_block_each_other(self) -> None:
        """The deletion of a clock waits before it locks a port, so a transaction can go on to save all of them."""
        for turn in (1, -1):
            clock = self.make_clock(self.domain, f"Clock {turn}", "t-bc")
            ports = [self.make_port(clock, name) for name in ("eth1", "eth2")][::turn]
            with self.subTest(turn=turn):
                with transaction.atomic():
                    ports[0].save()
                    other = OtherConnection(ClockNode.objects.get(pk=clock.pk).delete)
                    self.assertTrue(other.is_held_up())
                    TimingPort.objects.select_for_update(nowait=True).get(pk=ports[1].pk)
                    ports[1].save()
                self.assertIsNone(other.outcome())
                self.assertFalse(TimingPort.objects.exists())

    def test_rows_changed_without_the_lock(self) -> None:
        """A save that blocks a writer that does not lock the domain, as NetBox's for custom fields, is refused."""
        ports = [self.store(self.rivals[0]), self.make_port(self.clocks[0], "eth9")]

        def update_all() -> None:
            """Write both ports in one transaction, the second port first."""
            with transaction.atomic():
                for port in reversed(ports):
                    TimingPort.objects.filter(pk=port.pk).update(custom_field_data={})

        with self.assertRaises(AbortRequest) as caught, transaction.atomic():
            ports[0].save()
            other = OtherConnection(update_all)
            self.assertTrue(other.is_held_up())
            notice_deadlocks_at_once()
            ports[1].save()
        self.assertEqual(caught.exception.message, "Another change of the same rows is being stored. Please try again.")
        self.assertIsNone(other.outcome())

    def test_clock_moved_after_the_check(self) -> None:
        """A port that was filled and checked for another domain, profile or device of its clock is not stored."""
        message = "The clock of the port was moved at the same time. Please try again."
        home = self.make_domain("Home")
        for field, make in {
            "domain": lambda: self.make_domain("IEEE", "ieee1588-e2e"),
            "same profile": lambda: self.make_domain("Twin"),
            "device": lambda: self.make_device("Elsewhere"),
        }.items():
            with self.subTest(field=field):
                clock = self.make_clock(home, f"Mover {field}", "t-bc")
                port = TimingPort(clock=clock, interface=self.make_interface(clock.device, "eth1"), master_only=False)
                port.full_clean()
                self.assertEqual((port.local_priority, port.log_announce_interval), (128, -3))
                moved = ClockNode.objects.get(pk=clock.pk)
                setattr(moved, "device" if field == "device" else "domain", make())
                if field == "domain":
                    moved.role = "boundary"
                    for name in ("clock_class", "priority1", "priority2", "local_priority"):
                        setattr(moved, name, None)
                self.store(moved)
                with self.assertRaises(AbortRequest) as caught:
                    port.save()
                self.assertEqual(caught.exception.message, message)
                self.assertFalse(moved.ports.exists())

    def test_profile_changed_while_the_clock_was_away(self) -> None:
        """A port is not stored when its clock left the domain and came back after the profile had changed."""
        home, elsewhere = self.make_domain("Home"), self.make_domain("Elsewhere")
        clock = self.make_clock(home, "Mover", "t-bc")
        port = TimingPort(clock=clock, interface=self.make_interface(clock.device, "eth1"), master_only=False)
        port.full_clean()
        moved = ClockNode.objects.get(pk=clock.pk)
        for domain, role in ((elsewhere, "t-bc"), (None, "boundary")):
            if domain is None:
                domain = TimingDomain.objects.get(pk=home.pk)
                for name, value in self.domain_fields("ieee1588-e2e").items():
                    setattr(domain, name, value)
                self.store(domain)
            moved.domain, moved.role = domain, role
            for name in ("clock_class", "clock_accuracy", "offset_scaled_log_variance", "priority1", "priority2"):
                setattr(moved, name, None)
            moved.local_priority = None
            self.store(moved)
        with self.assertRaises(AbortRequest):
            port.save()
        self.assertFalse(moved.ports.exists())

    def test_clock_moved_under_a_request(self) -> None:
        """The pages and the REST API refuse a new port while its clock moves to another domain or device."""
        user = User.objects.create_superuser(username="planner")
        home, elsewhere = self.make_domain("Home"), self.make_domain("IEEE", "ieee1588-e2e")
        clock = self.make_clock(home, "Mover", "t-bc")
        values = {"clock": clock, "interface": self.make_interface(clock.device, "eth1"), "master_only": False}
        line = {"domain": "Home", "device": "Mover", "interface": "eth1", "master_only": "false"}
        domain_message = "The row was moved to another timing domain at the same time. Please try again."
        device_message = "The clock of the port was moved at the same time. Please try again."
        changes: tuple[tuple[dict[str, Any], str], ...] = (
            ({"domain": elsewhere, "role": "boundary"}, domain_message),
            ({"device": self.make_device("Other")}, device_message),
        )
        cases = [(way, *change) for way in ("add page", "import page", "post") for change in changes]
        for way, change, message in cases:
            with self.subTest(way=way, change=list(change)):
                moved = ClockNode.objects.get(pk=clock.pk)
                for name, value in change.items():
                    setattr(moved, name, value)
                request = request_for(user, way, TimingPort(), dict(values), line)
                self.assertIsNone(self.run_behind(moved.save, request))
                self.assertIn(request.status, (200, 400), request.body)
                self.assertIn(message, request.body)
                self.assertFalse(clock.ports.exists())
                moved.domain, moved.role, moved.device = home, "t-bc", clock.device
                moved.save()

    def test_two_domains_in_opposite_order(self) -> None:
        """Of two transactions that block each other over two domains, one is refused with a message."""
        elsewhere = self.make_clock(self.make_domain("Elsewhere"), "Three", "t-bc")
        ports = (self.store(self.rivals[0]), self.make_port(elsewhere))
        message = "Another change of the same rows is being stored. Please try again."
        steps: dict[str, Callable[[TimingPort], None]] = {"save": lambda port: port.save(), "lock": lock_plan}
        for name, step in steps.items():

            def do_both(
                first: TimingPort,
                second: TimingPort,
                barrier: Barrier,
                step: Callable[[TimingPort], None] = step,
            ) -> None:
                """Take the step for one port, wait until the other transaction has done so too, and go on."""
                with transaction.atomic():
                    notice_deadlocks_at_once()
                    step(first)
                    barrier.wait()
                    step(second)

            with self.subTest(step=name):
                barrier = Barrier(2, timeout=60)
                one, two = (TimingPort.objects.get(pk=port.pk) for port in ports)
                outcomes = self.run_together(partial(do_both, *ports, barrier), partial(do_both, two, one, barrier))
                self.assert_one_aborted(outcomes, message)
