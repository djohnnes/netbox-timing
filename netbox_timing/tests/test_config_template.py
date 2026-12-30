"""The config template of the documentation writes the planned ptp4l configuration.

The template is taken from ``docs/config-template.md`` itself and rendered by NetBox's
``ConfigTemplate``. Whole files are compared wherever the layout matters.
"""

import re
from typing import Any

from dcim.models import Device
from django.test import TestCase
from django.urls import reverse
from extras.models import ConfigTemplate
from users.constants import TOKEN_PREFIX
from users.models import Token

from netbox_timing.choices import (
    ClockStatusChoices,
    MulticastAddressChoices,
    PrimaryReferenceChoices,
    ProfileChoices,
    RoleChoices,
    TransportChoices,
)
from netbox_timing.models import ClockNode, TimingDomain, TimingPort

from .base import TimingObjectsMixin
from .documentation import code_blocks, pages

# The attributes a T-BC, a T-TSC and a T-GM have after filling, written out in full.
T_BC = {
    "clock_class": 248,
    "clock_accuracy": 0xFE,
    "offset_scaled_log_variance": 0xFFFF,
    "priority1": 128,
    "priority2": 128,
    "local_priority": 128,
}
T_TSC = {**T_BC, "clock_class": 255, "priority2": 255}
T_GM = {**T_BC, "clock_class": 6, "clock_accuracy": 0x21, "offset_scaled_log_variance": 0x4E5D}

# What a port of a G.8275.1 domain has after filling.
FULL_TIMING_PORT = {
    "local_priority": 128,
    "log_announce_interval": -3,
    "log_sync_interval": -4,
    "log_min_delay_req_interval": -4,
}

OPTION_NAMES = {
    "domainNumber",
    "dataset_comparison",
    "G.8275.defaultDS.localPriority",
    "G.8275.portDS.localPriority",
    "clockClass",
    "clockAccuracy",
    "offsetScaledLogVariance",
    "priority1",
    "priority2",
    "clientOnly",
    "clock_type",
    "serverOnly",
    "network_transport",
    "delay_mechanism",
    "ptp_dst_mac",
    "logAnnounceInterval",
    "logSyncInterval",
    "logMinDelayReqInterval",
    "delayAsymmetry",
    "inhibit_multicast_service",
    "unicast_listen",
    "hybrid_e2e",
    "unicast_master_table",
    "table_id",
    "logQueryInterval",
}
# An address line of a table begins with the transport instead of an option name.
ADDRESS_NAMES = {"UDPv4", "UDPv6"}

BOUNDARY_CLOCK_FILE = """\
# Clock BC, domain Full: save this section as a separate file
[global]
domainNumber 24
dataset_comparison G.8275.x
network_transport L2
delay_mechanism E2E
clockClass 248
clockAccuracy 0xFE
offsetScaledLogVariance 0xFFFF
priority1 128
priority2 7
G.8275.defaultDS.localPriority 9

[eth2]
serverOnly 0
G.8275.portDS.localPriority 1
ptp_dst_mac 01:80:C2:00:00:0E
logAnnounceInterval -3
logSyncInterval -4
logMinDelayReqInterval -4
delayAsymmetry -1200000

[eth10]
serverOnly 1
G.8275.portDS.localPriority 128
logAnnounceInterval -3
logSyncInterval -4
logMinDelayReqInterval -4
"""

SLAVE_CLOCK_FILE = """\
# Clock TSC, domain Full: save this section as a separate file
[global]
domainNumber 24
dataset_comparison G.8275.x
network_transport L2
delay_mechanism E2E
clockClass 255
clockAccuracy 0xFE
offsetScaledLogVariance 0xFFFF
priority1 128
priority2 255
G.8275.defaultDS.localPriority 128
clientOnly 1

[eth1]
serverOnly 0
G.8275.portDS.localPriority 128
ptp_dst_mac 01:1B:19:00:00:00
logAnnounceInterval -3
logSyncInterval -4
logMinDelayReqInterval -4
delayAsymmetry 0
"""

TRANSPARENT_CLOCK_FILE = """\
# Clock TC, domain Full: save this section as a separate file
[global]
domainNumber 24
dataset_comparison G.8275.x
network_transport L2
delay_mechanism E2E
clock_type E2E_TC

[eth1]
serverOnly 0
logAnnounceInterval -3
logSyncInterval -4
logMinDelayReqInterval -4
"""

# Of a T-GM without a PRTC only the priorities are known, and its port has no optional value.
BARE_GRANDMASTER_FILE = """\
# Clock GM, domain Partial: save this section as a separate file
[global]
domainNumber 44
dataset_comparison G.8275.x
network_transport UDPv4
delay_mechanism E2E
priority1 128
priority2 128
G.8275.defaultDS.localPriority 128
inhibit_multicast_service 1
unicast_listen 1
hybrid_e2e 1

[eth1]
serverOnly 1
G.8275.portDS.localPriority 128
"""

PARTIAL_BOUNDARY_FILE = """\
# Clock BCP, domain Partial: save this section as a separate file
[global]
domainNumber 63
dataset_comparison G.8275.x
network_transport UDPv6
delay_mechanism E2E
clockClass 248
clockAccuracy 0xFE
offsetScaledLogVariance 0xFFFF
priority1 128
priority2 128
G.8275.defaultDS.localPriority 128
inhibit_multicast_service 1
unicast_listen 1
hybrid_e2e 1

[unicast_master_table]
table_id 1
logQueryInterval 2
UDPv6 2001:db8::2
UDPv6 2001:db8::1

[unicast_master_table]
table_id 2
logQueryInterval 2
UDPv6 2001:db8::1

[eth1]
serverOnly 1
G.8275.portDS.localPriority 128

[eth2]
serverOnly 0
G.8275.portDS.localPriority 128
logAnnounceInterval 0
logSyncInterval -7
logMinDelayReqInterval 0
unicast_master_table 1
# Source of rank 4 is not in a table: upstream port GM3 (Partial) eth1 has no IP address

[eth3]
serverOnly 0
G.8275.portDS.localPriority 128
# Source of rank 5 is not in a table: upstream port GM3 (Partial) eth2 has no IP address

[eth10]
serverOnly 0
G.8275.portDS.localPriority 128
unicast_master_table 2
"""


def documented_template() -> str:
    """Return the only Jinja block of the page about the config template."""
    (template,) = (text for language, text in code_blocks(pages()["config-template.md"]) if language == "jinja")
    return template


def sections(output: str) -> list[tuple[str, list[str]]]:
    """Return heading and lines of every section, without comments and blank lines."""
    found: list[tuple[str, list[str]]] = []
    for line in output.splitlines():
        if line.startswith("["):
            found.append((line, []))
        elif line and not line.startswith("#"):
            found[-1][1].append(line)
    return found


class Ptp4lTemplateTest(TimingObjectsMixin, TestCase):
    """The rendered text for planned clocks of all roles, with and without values."""

    maxDiff = None

    def render(self, device: Device, **fields: Any) -> str:
        """Render the documented template for a device; the fields go to the config template."""
        template = ConfigTemplate(name="ptp4l", template_code=documented_template(), **fields)
        template.full_clean()
        # A new object is read, as NetBox does for every request.
        return template.render(context={"device": Device.objects.get(pk=device.pk)})

    def full_domain(self, **fields: Any) -> TimingDomain:
        """Create the G.8275.1 domain ``Full``."""
        return self.make_domain("Full", **fields)

    def partial_domain(self, **fields: Any) -> TimingDomain:
        """Create the G.8275.2 domain ``Partial``."""
        return self.make_domain("Partial", ProfileChoices.G8275_2, **fields)

    def full_port(self, clock: ClockNode, name: str, **fields: Any) -> TimingPort:
        """Create a port of a G.8275.1 clock with the values that filling gives."""
        return self.make_port(clock, name, **{**FULL_TIMING_PORT, **fields})

    def partial_port(self, clock: ClockNode, name: str, address: str | None = None, **fields: Any) -> TimingPort:
        """Create a port of a G.8275.2 clock, with an address when one is given."""
        interface = self.make_interface(clock.device, name)
        if address is not None:
            fields["ip_address"] = self.make_address(interface, address)
        return self.make_port(clock, interface, **{"local_priority": 128, **fields})

    def grandmaster(self, domain: TimingDomain, name: str, **fields: Any) -> ClockNode:
        """Create a T-GM with a PRTC-A."""
        values = {**T_GM, "primary_reference": PrimaryReferenceChoices.PRTC_A, **fields}
        return self.make_clock(domain, name, RoleChoices.T_GM, **values)

    def boundary_plan(self) -> Device:
        """Create the T-BC of ``BOUNDARY_CLOCK_FILE``; its ports are entered in the wrong order."""
        clock = self.make_clock(
            self.full_domain(), "BC", RoleChoices.T_BC, **{**T_BC, "priority2": 7, "local_priority": 9}
        )
        self.full_port(clock, "eth10", master_only=True)
        self.full_port(
            clock,
            "eth2",
            local_priority=1,
            multicast_address=MulticastAddressChoices.NON_FORWARDABLE,
            delay_asymmetry_ns=-1200000,
        )
        return clock.device

    def slave_plan(self) -> Device:
        """Create the T-TSC of ``SLAVE_CLOCK_FILE``."""
        clock = self.make_clock(self.full_domain(), "TSC", RoleChoices.T_TSC, **T_TSC)
        self.full_port(clock, "eth1", multicast_address=MulticastAddressChoices.FORWARDABLE, delay_asymmetry_ns=0)
        return clock.device

    def transparent_plan(self) -> Device:
        """Create the T-TC of ``TRANSPARENT_CLOCK_FILE``; its port has a local priority all the same."""
        clock = self.make_clock(self.full_domain(), "TC", RoleChoices.T_TC)
        self.full_port(clock, "eth1")
        return clock.device

    def bare_grandmaster_plan(self) -> Device:
        """Create the T-GM of ``BARE_GRANDMASTER_FILE``."""
        clock = self.make_clock(
            self.partial_domain(),
            "GM",
            RoleChoices.T_GM,
            primary_reference=PrimaryReferenceChoices.GNSS,
            priority1=128,
            priority2=128,
            local_priority=128,
        )
        self.partial_port(clock, "eth1")
        return clock.device

    def partial_plan(self) -> Device:
        """Create the T-BC-P of ``PARTIAL_BOUNDARY_FILE`` with six sources on three of its four ports.

        The sources are entered in another order than their ranks. Two of them lead to the same
        address on one port, and the same address is used on a second port as well.
        """
        domain = self.partial_domain(domain_number=63, transport=TransportChoices.UDP_IPV6)
        gm1, gm2, gm3 = (self.grandmaster(domain, name) for name in ("GM1", "GM2", "GM3"))
        first = self.partial_port(gm1, "eth1", "2001:db8::1/64")
        second = self.partial_port(gm2, "eth1", "2001:db8::2/128")
        nameless, silent = self.partial_port(gm3, "eth1"), self.partial_port(gm3, "eth2")
        clock = self.make_clock(domain, "BCP", RoleChoices.T_BC_P, **T_BC)
        ten = self.partial_port(clock, "eth10")
        two = self.partial_port(
            clock, "eth2", log_announce_interval=0, log_sync_interval=-7, log_min_delay_req_interval=0
        )
        three = self.partial_port(clock, "eth3")
        self.partial_port(clock, "eth1", "2001:db8:1::1/64", master_only=True)
        self.make_source(two, first, rank=3)
        self.make_source(three, silent, rank=5)
        self.make_source(two, second, rank=1)
        self.make_source(two, nameless, rank=4)
        self.make_source(two, first, rank=6)
        self.make_source(ten, first, rank=2)
        return clock.device

    def all_outputs(self) -> list[str]:
        """Return the output for a T-BC, T-TSC, T-TC, T-GM and T-BC-P, each with and without optional values."""
        outputs = [self.render(self.boundary_plan())]
        TimingDomain.objects.filter(name="Full").update(name="Full 1")
        outputs.append(self.render(self.slave_plan()))
        TimingDomain.objects.filter(name="Full").update(name="Full 2")
        outputs.append(self.render(self.transparent_plan()))
        outputs.append(self.render(self.bare_grandmaster_plan()))
        TimingDomain.objects.filter(name="Partial").update(name="Partial 1")
        outputs.append(self.render(self.partial_plan()))
        return outputs

    # --- Rendering ---

    def test_documented_template_renders(self) -> None:
        """NetBox's page, its download and its REST action give the planned file, whatever the user may view."""
        device = self.boundary_plan()
        template = ConfigTemplate.objects.create(name="ptp4l", template_code=documented_template())
        device.config_template = template
        device.save()
        # The user may view and render the device, but none of the rows of the plugin.
        user = self.make_user("renderer", "dcim.view_device", "dcim.render_config_device")
        self.client.force_login(user)

        page = reverse("dcim:device_render-config", kwargs={"pk": device.pk})
        self.assertEqual(self.client.get(page).context["rendered_config"], BOUNDARY_CLOCK_FILE)
        self.assertEqual(self.client.get(page, {"export": "1"}).content.decode(), BOUNDARY_CLOCK_FILE)
        # The REST action takes a token only.
        self.client.logout()
        token = Token.objects.create(user=user)
        answer = self.client.post(
            reverse("dcim-api:device-render-config", kwargs={"pk": device.pk}),
            headers={"authorization": f"Bearer {TOKEN_PREFIX}{token.key}.{token.token}"},
        )
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(answer.json()["content"], BOUNDARY_CLOCK_FILE)

    def test_whole_file_of_each_role(self) -> None:
        """The whole output is right for a T-BC, T-TSC, T-TC, T-GM and T-BC-P."""
        expected = [
            BOUNDARY_CLOCK_FILE,
            SLAVE_CLOCK_FILE,
            TRANSPARENT_CLOCK_FILE,
            BARE_GRANDMASTER_FILE,
            PARTIAL_BOUNDARY_FILE,
        ]
        for output, text in zip(self.all_outputs(), expected, strict=True):
            with self.subTest(text.splitlines()[0]):
                self.assertEqual(output, text)

    def test_example_of_the_page(self) -> None:
        """The example on the page is exactly what the plan described there gives."""
        domain = self.make_domain("Metro", ProfileChoices.G8275_2)
        first = self.partial_port(self.grandmaster(domain, "gm1"), "eth1", "192.0.2.1/24")
        second = self.partial_port(self.grandmaster(domain, "gm2"), "eth1")
        clock = self.make_clock(domain, "edge1", RoleChoices.T_BC_P, **T_BC)
        receiving = self.partial_port(
            clock, "eth1", log_announce_interval=0, log_sync_interval=-4, log_min_delay_req_interval=-4
        )
        self.partial_port(clock, "eth2", master_only=True)
        self.make_source(receiving, first, rank=1)
        self.make_source(receiving, second, rank=2)

        (example,) = (text for language, text in code_blocks(pages()["config-template.md"]) if language == "ini")
        self.assertEqual(self.render(clock.device), example)

    def test_environment_parameters_do_not_matter(self) -> None:
        """Block trimming, which a user can switch on for a config template, changes nothing."""
        device = self.partial_plan()
        for parameters in ({"trim_blocks": True, "lstrip_blocks": True}, {"keep_trailing_newline": True}):
            with self.subTest(parameters):
                self.assertEqual(self.render(device, environment_params=parameters), PARTIAL_BOUNDARY_FILE)

    # --- Several clocks, statuses and profiles ---

    def test_two_clocks(self) -> None:
        """A device with two clocks gives two complete sections, ordered by domain and parted by an empty line."""
        device = self.slave_plan()
        partial = self.partial_domain()
        clock = self.make_clock(partial, device, RoleChoices.T_TSC_P, **T_TSC)
        self.partial_port(clock, "eth1")
        second = (
            BARE_GRANDMASTER_FILE.replace("Clock GM", "Clock TSC")
            .replace("priority1 128\npriority2 128", "clockClass 255\nclockAccuracy 0xFE\npriority1 128\npriority2 255")
            .replace("clockAccuracy 0xFE\n", "clockAccuracy 0xFE\noffsetScaledLogVariance 0xFFFF\n")
            .replace("inhibit", "clientOnly 1\ninhibit")
            .replace("serverOnly 1", "serverOnly 0")
        )
        self.assertEqual(self.render(device), f"{SLAVE_CLOCK_FILE}\n{second}")

    def test_clock_header_comment(self) -> None:
        """Each section begins with a comment that names clock and domain and asks for a file of its own."""
        device = self.slave_plan()
        self.make_clock(self.partial_domain(), device, RoleChoices.T_TSC_A, **T_TSC)
        comments = [line for line in self.render(device).splitlines() if line.startswith("#")]
        self.assertEqual(
            comments,
            [
                "# Clock TSC, domain Full: save this section as a separate file",
                "# Clock TSC, domain Partial: save this section as a separate file",
            ],
        )

    def test_device_without_a_name(self) -> None:
        """A device without a name is written with the text NetBox shows for it."""
        device = self.make_device(None)
        self.make_clock(self.full_domain(), device, RoleChoices.T_BC, **T_BC)
        self.assertEqual(
            self.render(device).splitlines()[0],
            f"# Clock {device}, domain Full: save this section as a separate file",
        )

    def test_device_without_a_clock(self) -> None:
        """A device without a clock gives an empty text, whatever other devices have."""
        self.boundary_plan()
        self.assertEqual(self.render(self.make_device("Other")), "")

    def test_rendered_statuses(self) -> None:
        """A planned and an active clock give the same file; a decommissioning clock gives none."""
        clock = self.grandmaster(self.full_domain(), "GM")
        self.full_port(clock, "eth1")
        planned = self.render(clock.device)
        self.assertIn("[global]", planned)
        self.activate(clock)
        self.assertEqual(self.render(clock.device), planned)
        clock.status = ClockStatusChoices.DECOMMISSIONING
        self.store(clock)
        self.assertEqual(sections(self.render(clock.device)), [])

    def test_skipped_clocks_named_in_comments(self) -> None:
        """Every clock that is left out has one line with the reason, before the clocks that are written."""
        device = self.slave_plan()
        status = ClockStatusChoices.DECOMMISSIONING
        old = self.make_domain("Old", ProfileChoices.G8275_1)
        self.make_clock(old, device, RoleChoices.T_BC, status=status, **T_BC)
        frequency = self.make_domain("Frequency", ProfileChoices.G8265_1)
        self.make_port(self.make_clock(frequency, device, RoleChoices.PACKET_SLAVE, clock_class=255), "eth1")
        office = self.make_domain("Office", ProfileChoices.ENTERPRISE)
        self.make_clock(office, device, RoleChoices.ORDINARY, status=status)
        self.assertEqual(
            self.render(device),
            "# Left out: clock TSC, domain Frequency, because its profile is G.8265.1\n"
            "# Left out: clock TSC, domain Office, because its status is Decommissioning"
            " and its profile is Enterprise (RFC 9760)\n"
            "# Left out: clock TSC, domain Old, because its status is Decommissioning\n" + SLAVE_CLOCK_FILE,
        )

    def test_every_other_profile_is_left_out(self) -> None:
        """Each of the ten profiles but G.8275.1 and G.8275.2 gives one comment line and no option."""
        device = self.make_device("Many")
        roles = {
            ProfileChoices.G8275_1: RoleChoices.T_BC,
            ProfileChoices.G8275_2: RoleChoices.T_BC_P,
            ProfileChoices.G8265_1: RoleChoices.PACKET_SLAVE,
        }
        written = {}
        for profile, domain in self.make_domain_per_profile().items():
            clock = self.make_clock(domain, device, roles.get(profile, RoleChoices.BOUNDARY))
            written[profile] = self.render(device)
            clock.delete()
        for profile, output in written.items():
            with self.subTest(profile):
                if profile in (ProfileChoices.G8275_1, ProfileChoices.G8275_2):
                    self.assertTrue(output.startswith(f"# Clock Many, domain {profile}: "))
                    self.assertIn("[global]\n", output)
                else:
                    label = dict(ProfileChoices)[profile]
                    self.assertEqual(
                        output, f"# Left out: clock Many, domain {profile}, because its profile is {label}\n"
                    )

    # --- Names ---

    def test_line_break_in_name_cannot_add_a_line(self) -> None:
        """Line breaks in the names of devices, domains and interfaces become spaces everywhere."""
        domain = self.partial_domain()
        domain.name = "Do\nmain"
        self.store(domain)
        gm = self.grandmaster(domain, "GM\r\nclockClass 1")
        upstream = self.partial_port(gm, "up\r[global]")
        clock = self.make_clock(domain, "R\n[global]\npriority1 1", RoleChoices.T_BC_P, **T_BC)
        self.make_source(self.partial_port(clock, "eth1\npriority2 1\n"), upstream)
        old = self.make_domain("Old\nserverOnly 1")
        self.make_clock(old, clock.device, RoleChoices.T_BC, status=ClockStatusChoices.DECOMMISSIONING, **T_BC)
        lines = self.render(clock.device).splitlines()
        self.assertEqual(
            [line for line in lines if line.startswith(("#", "["))],
            [
                "# Left out: clock R [global] priority1 1, domain Old serverOnly 1,"
                " because its status is Decommissioning",
                "# Clock R [global] priority1 1, domain Do main: save this section as a separate file",
                "[global]",
                "[eth1 priority2 1 ]",
                "# Source of rank 1 is not in a table: upstream port GM clockClass 1 (Do main) up [global]"
                " has no IP address",
            ],
        )
        self.assertEqual([line for line in lines if line.startswith("priority")], ["priority1 128", "priority2 128"])
        self.assertEqual([line for line in lines if line.startswith("clockClass")], ["clockClass 248"])
        self.assertEqual([line for line in lines if line.startswith("serverOnly")], ["serverOnly 0"])

    def test_special_characters_are_kept(self) -> None:
        """Characters with a meaning in HTML or Jinja are written as they are."""
        clock = self.make_clock(self.full_domain(), "R&D <1> {{ 7 * 7 }}", RoleChoices.T_BC, **T_BC)
        self.full_port(clock, "ge-0/0/1.100")
        output = self.render(clock.device)
        self.assertTrue(output.startswith("# Clock R&D <1> {{ 7 * 7 }}, domain Full: "))
        self.assertIn("\n[ge-0/0/1.100]\n", output)

    # --- Options ---

    def test_domain_options(self) -> None:
        """Number and transport come from the domain and stand in [global] only."""
        cases = (
            (ProfileChoices.G8275_1, 43, TransportChoices.ETHERNET, RoleChoices.T_BC, "L2"),
            (ProfileChoices.G8275_2, 44, TransportChoices.UDP_IPV4, RoleChoices.T_BC_P, "UDPv4"),
            (ProfileChoices.G8275_2, 63, TransportChoices.UDP_IPV6, RoleChoices.T_BC_P, "UDPv6"),
        )
        for profile, number, transport, role, written in cases:
            with self.subTest(transport):
                domain = self.make_domain(transport, profile, domain_number=number, transport=transport)
                clock = self.make_clock(domain, f"BC {transport}", role, **T_BC)
                self.make_port(clock, "eth1")
                (_, options), (_, port_options) = sections(self.render(clock.device))
                self.assertEqual(
                    options[:4],
                    [
                        f"domainNumber {number}",
                        "dataset_comparison G.8275.x",
                        f"network_transport {written}",
                        "delay_mechanism E2E",
                    ],
                )
                names = {line.split()[0] for line in port_options}
                self.assertFalse(
                    names & {"domainNumber", "dataset_comparison", "network_transport", "delay_mechanism"}, names
                )

    def test_value_spellings(self) -> None:
        """The delay mechanism is E2E and the comparison G.8275.x under both profiles."""
        for output in (self.render(self.slave_plan()), self.render(self.bare_grandmaster_plan())):
            self.assertEqual(output.count("\ndelay_mechanism E2E\n"), 1)
            self.assertEqual(output.count("\ndataset_comparison G.8275.x\n"), 1)

    def test_quality_priority_options(self) -> None:
        """Each of the six attributes is written with its own value, and the port with its own priority."""
        clock = self.grandmaster(
            self.full_domain(), "GM", clock_class=7, clock_accuracy=0x22, priority2=0, local_priority=255
        )
        self.full_port(clock, "eth1", local_priority=3)
        (_, options), (_, port_options) = sections(self.render(clock.device))
        self.assertEqual(
            options[4:],
            [
                "clockClass 7",
                "clockAccuracy 0x22",
                "offsetScaledLogVariance 0x4E5D",
                "priority1 128",
                "priority2 0",
                "G.8275.defaultDS.localPriority 255",
            ],
        )
        self.assertIn("G.8275.portDS.localPriority 3", port_options)
        self.assertNotIn("G.8275.portDS.localPriority", self.render(self.transparent_device()))

    def transparent_device(self) -> Device:
        """Create a T-TC with a port that has a local priority, in a domain of its own."""
        clock = self.make_clock(self.make_domain("Transparent"), "TC", RoleChoices.T_TC)
        self.full_port(clock, "eth1", local_priority=5)
        return clock.device

    def test_clock_options_in_global(self) -> None:
        """The options of the clock stand in [global] and in no section of an interface."""
        clock_options = {
            "clockClass",
            "clockAccuracy",
            "offsetScaledLogVariance",
            "priority1",
            "priority2",
            "G.8275.defaultDS.localPriority",
            "clientOnly",
        }
        (heading, options), *others = sections(self.render(self.slave_plan()))
        self.assertEqual(heading, "[global]")
        self.assertLessEqual(clock_options, {line.split()[0] for line in options})
        self.assertEqual(len(others), 1)
        for _, lines in others:
            self.assertFalse(clock_options & {line.split()[0] for line in lines})

    def test_role_and_server_only(self) -> None:
        """Slave roles are client only, a T-TC is an E2E_TC, and every other role has neither option."""
        full, partial = self.full_domain(), self.partial_domain()
        cases: tuple[tuple[TimingDomain, str, list[str]], ...] = (
            (full, RoleChoices.T_GM, []),
            (full, RoleChoices.T_BC, []),
            (full, RoleChoices.T_TSC, ["clientOnly 1"]),
            (full, RoleChoices.T_TC, ["clock_type E2E_TC"]),
            (partial, RoleChoices.T_GM, []),
            (partial, RoleChoices.T_BC_P, []),
            (partial, RoleChoices.T_BC_A, []),
            (partial, RoleChoices.T_TSC_P, ["clientOnly 1"]),
            (partial, RoleChoices.T_TSC_A, ["clientOnly 1"]),
        )
        for domain, role, expected in cases:
            with self.subTest(domain=domain.name, role=role):
                clock = self.make_clock(domain, f"{domain} {role}", role)
                self.make_port(clock, "eth1")
                (_, options), (_, port_options) = sections(self.render(clock.device))
                self.assertEqual([line for line in options if line.startswith(("client", "clock_type"))], expected)
                forced = role == RoleChoices.T_GM and domain == partial
                self.assertEqual(port_options[0], f"serverOnly {1 if forced else 0}")

    def test_server_only_zero_and_one(self) -> None:
        """Two ports of one clock write 1 for master only and 0 for the other, never yes, no, True or False."""
        clock = self.make_clock(self.full_domain(), "BC", RoleChoices.T_BC, **T_BC)
        self.full_port(clock, "eth1", master_only=True)
        self.full_port(clock, "eth2", master_only=False)
        _, (_, first), (_, second) = sections(self.render(clock.device))
        self.assertEqual([line for line in first if "Only" in line], ["serverOnly 1"])
        self.assertEqual([line for line in second if "Only" in line], ["serverOnly 0"])

    def test_server_only_in_port_section(self) -> None:
        """The options of a port, serverOnly and the local priority among them, never stand in [global]."""
        (_, options), *ports = sections(self.render(self.boundary_plan()))
        port_names = {
            "serverOnly",
            "G.8275.portDS.localPriority",
            "ptp_dst_mac",
            "logAnnounceInterval",
            "logSyncInterval",
            "logMinDelayReqInterval",
            "delayAsymmetry",
        }
        self.assertFalse(port_names & {line.split()[0] for line in options})
        self.assertEqual({line.split()[0] for line in ports[0][1]}, port_names)

    def test_port_options(self) -> None:
        """Both multicast addresses are written with colons, intervals and asymmetry with their sign."""
        clock = self.make_clock(self.full_domain(), "BC", RoleChoices.T_BC, **T_BC)
        addresses = (MulticastAddressChoices.NON_FORWARDABLE, MulticastAddressChoices.FORWARDABLE)
        for name, address, asymmetry in zip(("eth1", "eth2"), addresses, (25, -25), strict=True):
            self.full_port(clock, name, multicast_address=address, delay_asymmetry_ns=asymmetry)
        _, (_, first), (_, second) = sections(self.render(clock.device))
        intervals = ["logAnnounceInterval -3", "logSyncInterval -4", "logMinDelayReqInterval -4"]
        self.assertEqual(first[2:], ["ptp_dst_mac 01:80:C2:00:00:0E", *intervals, "delayAsymmetry 25"])
        self.assertEqual(second[2:], ["ptp_dst_mac 01:1B:19:00:00:00", *intervals, "delayAsymmetry -25"])
        self.assertNotIn("ptp_dst_mac", self.render(self.partial_plan()))

    def test_empty_left_out(self) -> None:
        """An empty field writes nothing at all, while the value 0 is written."""
        self.assertEqual(self.render(self.bare_grandmaster_plan()), BARE_GRANDMASTER_FILE)
        output = self.render(self.slave_plan())
        self.assertIn("\ndelayAsymmetry 0\n", output)
        for text in (output, BARE_GRANDMASTER_FILE, TRANSPARENT_CLOCK_FILE):
            self.assertNotIn("None", text)

    # --- Unicast tables ---

    def test_unicast_tables(self) -> None:
        """A receiving port has a table with one line per source in rank order, and its section names it."""
        device = self.partial_plan()
        found = sections(self.render(device))
        self.assertEqual(
            [lines for heading, lines in found if heading == "[unicast_master_table]"],
            [
                ["table_id 1", "logQueryInterval 2", "UDPv6 2001:db8::2", "UDPv6 2001:db8::1"],
                ["table_id 2", "logQueryInterval 2", "UDPv6 2001:db8::1"],
            ],
        )
        named = {heading: [line for line in lines if line.startswith("unicast_m")] for heading, lines in found}
        self.assertEqual(named["[eth2]"], ["unicast_master_table 1"])
        self.assertEqual(named["[eth10]"], ["unicast_master_table 2"])
        # A port that only sends has neither.
        self.assertEqual(named["[eth1]"], [])

    def test_no_unicast_table_under_full_timing_support(self) -> None:
        """Under G.8275.1 a receiving port has no table, no table option and no comment about an address."""
        plan = self.make_chain(self.full_domain())
        output = self.render(plan.clocks[1].device)
        self.assertEqual([heading for heading, _ in sections(output)], ["[global]", "[down]", "[up]"])
        self.assertNotIn("unicast", output)
        self.assertEqual(output.count("#"), 1)

    def test_address_written_once(self) -> None:
        """Sources that share an upstream address give one line, at the place of the lowest rank."""
        domain = self.partial_domain()
        one = self.partial_port(self.grandmaster(domain, "GM1"), "eth1", "198.51.100.1/24")
        two = self.partial_port(self.grandmaster(domain, "GM2"), "eth1", "198.51.100.2/32")
        # Another network: the same address with another prefix length.
        same = self.partial_port(self.grandmaster(domain, "GM3"), "eth1", "198.51.100.1/32")
        clock = self.make_clock(domain, "BCP", RoleChoices.T_BC_P, **T_BC)
        port = self.partial_port(clock, "eth1")
        for rank, upstream in enumerate((one, two, one, same), start=1):
            self.make_source(port, upstream, rank=rank)
        table = sections(self.render(clock.device))[1]
        self.assertEqual(
            table,
            (
                "[unicast_master_table]",
                ["table_id 1", "logQueryInterval 2", "UDPv4 198.51.100.1", "UDPv4 198.51.100.2"],
            ),
        )

    def test_no_table_without_address(self) -> None:
        """A receiving port without any upstream address has no table and names none, only a comment per source."""
        domain = self.partial_domain()
        gm = self.grandmaster(domain, "GM")
        clock = self.make_clock(domain, "TSCA", RoleChoices.T_TSC_A, **T_TSC)
        port = self.partial_port(clock, "eth1", "198.51.100.9/24")
        self.make_source(port, self.partial_port(gm, "eth2"), rank=2)
        self.make_source(port, self.partial_port(gm, "eth1"), rank=7)
        output = self.render(clock.device)
        self.assertEqual([heading for heading, _ in sections(output)], ["[global]", "[eth1]"])
        self.assertNotIn("unicast_master_table", output)
        self.assertNotIn("198.51.100.9", output)
        self.assertEqual(
            output.splitlines()[-2:],
            [
                "# Source of rank 2 is not in a table: upstream port GM (Partial) eth2 has no IP address",
                "# Source of rank 7 is not in a table: upstream port GM (Partial) eth1 has no IP address",
            ],
        )

    def test_g8275_2_extras(self) -> None:
        """The three unicast options stand in [global] under G.8275.2 only, and missing addresses are named."""
        extras = ["inhibit_multicast_service 1", "unicast_listen 1", "hybrid_e2e 1"]
        output = self.render(self.partial_plan())
        found = sections(output)
        self.assertEqual(found[0][1][-3:], extras)
        for _, lines in found[1:]:
            self.assertFalse(set(extras) & set(lines))
        self.assertEqual(
            [line for line in output.splitlines() if line.startswith("# Source")],
            [
                "# Source of rank 4 is not in a table: upstream port GM3 (Partial) eth1 has no IP address",
                "# Source of rank 5 is not in a table: upstream port GM3 (Partial) eth2 has no IP address",
            ],
        )
        full = self.render(self.boundary_plan())
        for extra in extras:
            self.assertNotIn(extra.split()[0], full)

    # --- Layout ---

    def test_port_sections(self) -> None:
        """Every port has one section headed by its interface; ports of other clocks have none."""
        device = self.boundary_plan()
        other = self.make_clock(TimingDomain.objects.get(), "Other", RoleChoices.T_BC, **T_BC)
        self.full_port(other, "eth77")
        # An interface without a port, and one whose port belongs to a clock that is left out.
        self.make_interface(device, "eth5")
        office = self.make_domain("Office", ProfileChoices.ENTERPRISE)
        self.make_port(self.make_clock(office, device, RoleChoices.BOUNDARY), "eth6")
        self.assertEqual([heading for heading, _ in sections(self.render(device))], ["[global]", "[eth2]", "[eth10]"])

    def test_port_on_another_chassis_member(self) -> None:
        """A port on an interface of another member is written with its clock and not for the member."""
        master, member = self.make_device("sw1"), self.make_device("sw2")
        self.make_chassis("stack", master, member)
        master.refresh_from_db()
        member.refresh_from_db()
        clock = self.make_clock(self.full_domain(), master, RoleChoices.T_BC, **T_BC)
        self.full_port(clock, self.make_interface(member, "ge-1/0/1"))
        self.full_port(clock, self.make_interface(master, "ge-2/0/1"))
        found = [heading for heading, _ in sections(self.render(master))]
        self.assertEqual(found, ["[global]", "[ge-1/0/1]", "[ge-2/0/1]"])
        self.assertEqual(self.render(member), "")

    def test_section_layout(self) -> None:
        """[global] comes first, then all tables, then the interfaces in the order of their names."""
        self.assertEqual(
            [heading for heading, _ in sections(self.render(self.partial_plan()))],
            [
                "[global]",
                "[unicast_master_table]",
                "[unicast_master_table]",
                "[eth1]",
                "[eth2]",
                "[eth3]",
                "[eth10]",
            ],
        )

    def test_table_ids(self) -> None:
        """The IDs count from 1 in the order of the interface names and start again for the next clock."""
        device = self.make_device("Edge")
        for name in ("One", "Two"):
            domain = self.make_domain(name, ProfileChoices.G8275_2)
            upstream = self.partial_port(self.grandmaster(domain, f"GM {name}"), "eth1", "198.51.100.1/24")
            clock = self.make_clock(domain, device, RoleChoices.T_BC_P, **T_BC)
            for rank, interface in enumerate(("Ethernet10", "Ethernet2", "Ethernet1/3"), start=1):
                self.make_source(self.partial_port(clock, interface), upstream, rank=rank)
        found = sections(self.render(device))
        ids = [lines[0] for heading, lines in found if heading == "[unicast_master_table]"]
        self.assertEqual(ids, ["table_id 1", "table_id 2", "table_id 3"] * 2)
        named = [(heading, lines[-1]) for heading, lines in found if heading.startswith("[Ethernet")]
        self.assertEqual(
            named,
            [
                ("[Ethernet1/3]", "unicast_master_table 1"),
                ("[Ethernet2]", "unicast_master_table 2"),
                ("[Ethernet10]", "unicast_master_table 3"),
            ]
            * 2,
        )

    # --- Syntax of every line ---

    def test_no_inline_comment(self) -> None:
        """A # stands only at the start of a line, and a value line ends with its value."""
        for output in self.all_outputs():
            self.assertGreater(output.count("#"), 0)
            for line in output.splitlines():
                with self.subTest(line):
                    self.assertEqual(line, line.strip())
                    self.assertNotIn("#", line[1:])

    def test_name_value_separated(self) -> None:
        """Every option line is exactly one name, one space and one value."""
        for output in self.all_outputs():
            for _, lines in sections(output):
                for line in lines:
                    with self.subTest(line):
                        self.assertRegex(line, r"^[^\s=]+ [^\s=]+$")

    def test_no_leading_zero(self) -> None:
        """Every number is a plain decimal without leading zeros or separators, or starts with 0x."""
        texts = {
            "dataset_comparison",
            "network_transport",
            "delay_mechanism",
            "clock_type",
            "ptp_dst_mac",
            *ADDRESS_NAMES,
        }
        checked = 0
        for output in self.all_outputs():
            for _, lines in sections(output):
                for name, value in (line.split() for line in lines):
                    if name not in texts:
                        checked += 1
                        with self.subTest(f"{name} {value}"):
                            self.assertRegex(value, r"^(0|-?[1-9][0-9]*|0x[0-9A-F]+)$")
        self.assertGreater(checked, 50)

    def test_hex_values(self) -> None:
        """Accuracy and variance have 0x and two or four digits, also for small values and zero."""
        cases = ((0, 0, "0x00", "0x0000"), (5, 10, "0x05", "0x000A"), (0xFF, 0xFFFF, "0xFF", "0xFFFF"))
        domain = self.full_domain()
        for accuracy, variance, first, second in cases:
            with self.subTest(first):
                clock = self.grandmaster(
                    domain, f"GM {first}", clock_accuracy=accuracy, offset_scaled_log_variance=variance
                )
                options = sections(self.render(clock.device))[0][1]
                self.assertIn(f"clockAccuracy {first}", options)
                self.assertIn(f"offsetScaledLogVariance {second}", options)

    def test_only_known_option_names(self) -> None:
        """The outputs of all plans together use exactly the names that were compared with the manual."""
        used = set()
        for output in self.all_outputs():
            for heading, lines in sections(output):
                names = {line.split()[0] for line in lines}
                if heading != "[unicast_master_table]":
                    self.assertFalse(names & ADDRESS_NAMES)
                used |= names - ADDRESS_NAMES
                for line in lines:
                    if line.startswith("network_transport"):
                        self.assertIn(line.split()[1], {"L2", "UDPv4", "UDPv6"})
        self.assertEqual(used, OPTION_NAMES)

    def test_section_headings(self) -> None:
        """A heading is [global], [unicast_master_table] or the name of an interface with a port."""
        for output in self.all_outputs():
            clock = re.match(r"# Clock (\S+),", output)
            assert clock is not None
            ports = TimingPort.objects.filter(clock__device__name=clock[1])
            expected = {"[global]", *(f"[{port.interface.name}]" for port in ports)}
            headings = [heading for heading, _ in sections(output)]
            self.assertEqual(set(headings) - {"[unicast_master_table]"}, expected)
            self.assertEqual(headings.count("[global]"), 1)
