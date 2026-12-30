"""Objects that the tests of netbox-timing share.

Everything is written through ``full_clean()`` and ``save()``, so the objects satisfy every rule. A
clock is created as planned; ``activate()`` makes clocks active in the order in which they are given.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest import mock

from core.models import ObjectType
from dcim.models import Cable, Device, Interface, VirtualChassis
from django.core.exceptions import ValidationError
from django.db import transaction
from ipam.models import IPAddress
from users.models import ObjectPermission, User
from utilities.testing import create_test_device

from netbox_timing.choices import (
    ClockStatusChoices,
    DelayMechanismChoices,
    PrimaryReferenceChoices,
    ProfileChoices,
    RoleChoices,
    TransportChoices,
)
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.profiles import MASTER_ONLY, PROFILES, REQUIRED_WHEN_ACTIVE, T_GM_REFERENCE_VALUES


class Plan:
    """The clocks and sources that ``make_chain`` and ``make_ring`` return.

    ``clocks`` holds the clocks from the grandmaster down, ``gm`` is the first of them, and
    ``sources`` holds the sources by receiving clock and rank, both counted from 1:
    ``sources[2, 1]`` is the rank 1 source of the second clock.
    """

    def __init__(self, domain: TimingDomain, clocks: list[ClockNode]) -> None:
        """Keep the clocks; the sources are added when they are created."""
        self.domain = domain
        self.clocks = clocks
        self.gm = clocks[0]
        self.sources: dict[tuple[int, int], TimingSource] = {}


class TimingObjectsMixin:
    """Class methods that create devices, domains, clocks, ports, sources and whole plans."""

    # A valid transport for the profiles that need UDP, and for the others.
    UDP_PROFILES = (ProfileChoices.G8275_2, ProfileChoices.G8265_1, ProfileChoices.ENTERPRISE)

    @staticmethod
    def store(instance: Any) -> Any:
        """Validate and save a row, and return it."""
        instance.full_clean()
        instance.save()
        return instance

    # --- NetBox objects ---

    @classmethod
    def make_device(cls, name: str | None, **fields: Any) -> Device:
        """Create a device; further fields go to the device."""
        return create_test_device(name, **fields)

    @classmethod
    def make_interface(cls, device: Device, name: str, type: str = "1000base-x-sfp") -> Interface:
        """Return the interface with this name on a device, creating it when it is missing."""
        return Interface.objects.get_or_create(device=device, name=name, defaults={"type": type})[0]

    @classmethod
    def make_chassis(cls, name: str, *devices: Device) -> VirtualChassis:
        """Join devices to a virtual chassis; the first is its master and gets position 1."""
        chassis = VirtualChassis.objects.create(name=name)
        for position, device in enumerate(devices, start=1):
            device.virtual_chassis = chassis
            device.vc_position = position
            device.save()
        chassis.master = devices[0]
        chassis.save()
        return chassis

    @classmethod
    def make_address(cls, interface: Interface | None, address: str) -> IPAddress:
        """Create an IP address and assign it to an interface, or to nothing."""
        return IPAddress.objects.create(address=address, assigned_object=interface)

    @classmethod
    def connect(cls, one: Interface, other: Interface) -> Cable:
        """Join two interfaces with a cable."""
        cable = Cable(a_terminations=[one], b_terminations=[other])
        cable.save()
        return cable

    # --- Rows of the plugin ---

    @classmethod
    def domain_fields(cls, profile: str = ProfileChoices.G8275_1, **fields: Any) -> dict[str, Any]:
        """Return valid values for the required fields of a domain with this profile, without its name."""
        rules = PROFILES[profile]
        number = rules.default_domain_number
        values = {
            "profile": profile,
            "domain_number": 0 if number is None else number,
            "transport": TransportChoices.UDP_IPV4 if profile in cls.UDP_PROFILES else TransportChoices.ETHERNET,
            "delay_mechanism": (rules.delay_mechanisms or (DelayMechanismChoices.E2E,))[0],
        }
        return {**values, **fields}

    @classmethod
    def make_domain(cls, name: str = "Domain", profile: str = ProfileChoices.G8275_1, **fields: Any) -> TimingDomain:
        """Create a domain with valid values for its profile."""
        return cls.store(TimingDomain(name=name, **cls.domain_fields(profile, **fields)))

    @classmethod
    def make_domain_per_profile(cls) -> dict[str, TimingDomain]:
        """Create one domain for each of the ten profiles, named after the profile."""
        return {profile: cls.make_domain(profile, profile) for profile in PROFILES}

    @classmethod
    def make_clock(cls, domain: TimingDomain, device: Device | str, role: str, **fields: Any) -> ClockNode:
        """Create a planned clock on a device, or on a new device with the given name."""
        if isinstance(device, str):
            device = cls.make_device(device)
        return cls.store(ClockNode(domain=domain, device=device, role=role, **fields))

    @classmethod
    def make_port(cls, clock: ClockNode, interface: Interface | str = "eth1", **fields: Any) -> TimingPort:
        """Create a port on an interface, or on the interface of the clock's device with this name.

        ``master_only`` is what the role of the clock forces, or else False.
        """
        if isinstance(interface, str):
            interface = cls.make_interface(clock.device, interface)
        fields.setdefault("master_only", MASTER_ONLY.get((clock.domain.profile, clock.role), False))
        return cls.store(TimingPort(clock=clock, interface=interface, **fields))

    @classmethod
    def make_source(cls, port: TimingPort, upstream: TimingPort, rank: int = 1, **fields: Any) -> TimingSource:
        """Create a source of the clock that has the receiving port."""
        return cls.store(TimingSource(clock=port.clock, port=port, upstream=upstream, rank=rank, **fields))

    @classmethod
    def activate(cls, *clocks: ClockNode) -> None:
        """Set clocks to active one after the other; name upstream clocks first."""
        for clock in clocks:
            clock.status = ClockStatusChoices.ACTIVE
            cls.store(clock)

    # --- Whole plans ---

    @staticmethod
    def master_values(role: str, reference: str | None) -> dict[str, int]:
        """Return the PTP attributes a master needs to be active; for a PRTC they are those the plugin fills in."""
        if role == RoleChoices.PACKET_MASTER:
            values = {"clock_class": 80}
        else:
            prtc_a = T_GM_REFERENCE_VALUES[PrimaryReferenceChoices.PRTC_A]
            values = dict(T_GM_REFERENCE_VALUES.get(reference or "", prtc_a))
        return {name: values[name] for name in REQUIRED_WHEN_ACTIVE.get(role, ())}

    @classmethod
    def make_chain(
        cls,
        domain: TimingDomain,
        names: tuple[str, ...] = ("GM", "BC1", "BC2", "TSC"),
        roles: tuple[str, ...] = (RoleChoices.T_GM, RoleChoices.T_BC, RoleChoices.T_BC, RoleChoices.T_TSC),
        reference: str | None = PrimaryReferenceChoices.PRTC_A,
        performance_class: str | None = "B",
        link_time_error_ns: int | None = 10,
        active: bool = False,
    ) -> Plan:
        """Create a chain in which every clock follows the one before it at rank 1.

        Each clock sends on ``down`` and receives on ``up``. The first clock gets the reference, all
        others the performance class. The default values are those of a G.8275.1 domain.
        """
        values = cls.master_values(roles[0], reference)
        clocks = [cls.make_clock(domain, names[0], roles[0], primary_reference=reference, **values)]
        clocks += [
            cls.make_clock(domain, name, role, performance_class=performance_class)
            for name, role in zip(names[1:], roles[1:], strict=True)
        ]
        plan = Plan(domain, clocks)
        for number, (upper, lower) in enumerate(zip(clocks, clocks[1:], strict=False), start=2):
            plan.sources[number, 1] = cls.make_source(
                cls.make_port(lower, "up"), cls.make_port(upper, "down"), link_time_error_ns=link_time_error_ns
            )
        if active:
            cls.activate(*clocks)
        return plan

    @classmethod
    def make_ring(
        cls,
        domain: TimingDomain,
        names: tuple[str, str, str, str] = ("GM", "A", "B", "C"),
        active: bool = False,
    ) -> Plan:
        """Create a G.8275.1 ring GM > A > B > C at rank 1 with fallbacks the other way round at rank 2.

        A falls back to B, B to C and C to the grandmaster. Each clock has the ports ``west``, towards
        the grandmaster at rank 1, and ``east``; the grandmaster has ``east`` towards A and ``west`` towards C.
        """
        role, reference = RoleChoices.T_GM, PrimaryReferenceChoices.PRTC_A
        values = cls.master_values(role, reference)
        gm = cls.make_clock(domain, names[0], role, primary_reference=reference, **values)
        ring = [cls.make_clock(domain, name, RoleChoices.T_BC, performance_class="B") for name in names[1:]]
        plan = Plan(domain, [gm, *ring])
        west = [cls.make_port(clock, "west") for clock in plan.clocks]
        east = [cls.make_port(clock, "east") for clock in plan.clocks]
        for index in (1, 2, 3):
            plan.sources[index + 1, 1] = cls.make_source(west[index], east[index - 1], rank=1)
        for index in (1, 2, 3):
            plan.sources[index + 1, 2] = cls.make_source(east[index], west[(index + 1) % 4], rank=2)
        if active:
            cls.activate(*plan.clocks)
        return plan

    # --- Users and refusals ---

    @classmethod
    def make_user(cls, name: str, *permissions: str) -> User:
        """Create a user with permissions such as ``netbox_timing.view_clocknode``, on all rows."""
        user = User.objects.create_user(username=name)
        for permission in permissions:
            cls.grant(user, permission)
        return user

    @classmethod
    def grant(cls, user: User, permission: str, constraints: Any = None) -> ObjectPermission:
        """Give a user one permission, limited to the rows that match the constraints."""
        app_label, codename = permission.split(".")
        action, model = codename.rsplit("_", 1)
        granted = ObjectPermission.objects.create(
            name=f"{user} {permission} {ObjectPermission.objects.count()}", actions=[action], constraints=constraints
        )
        granted.object_types.add(ObjectType.objects.get_by_natural_key(app_label, model))
        granted.users.add(user)
        # The user object keeps the permissions it has read once.
        if hasattr(user, "_object_perm_cache"):
            del user._object_perm_cache
        return granted

    @contextmanager
    def indexed(self) -> Iterator[None]:
        """Index what is written inside for the global search, as NetBox does after the commit of a request.

        Where a worker is running, NetBox leaves the indexing to it, and the worker does not see the
        rows of a test. So NetBox finds no worker here and indexes the rows itself.
        """
        with (
            mock.patch("rq.Worker.all_keys", return_value=[]),
            self.captureOnCommitCallbacks(execute=True),  # type: ignore[attr-defined]
            transaction.atomic(),
        ):
            yield

    def assert_refused(self, instance: Any, text: str, field: str | None = None) -> None:
        """Assert that ``full_clean()`` refuses a row with a message that contains the text.

        With a field, the message has to belong to that field.
        """
        with self.assertRaises(ValidationError) as caught:  # type: ignore[attr-defined]
            instance.full_clean()
        errors = caught.exception.message_dict
        messages = errors.get(field, []) if field else [message for found in errors.values() for message in found]
        self.assertTrue(any(text in message for message in messages), errors)  # type: ignore[attr-defined]
