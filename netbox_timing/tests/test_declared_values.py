"""The fixed values of the plugin: the choices a user sees and what each PTP profile prescribes."""

from dataclasses import FrozenInstanceError
from typing import Any

from django.test import SimpleTestCase

from netbox_timing import choices, profiles

# Choice set -> stored value, label and, where there is one, the colour; in the order in which a form lists them.
CHOICES: dict[str, list[tuple[str, ...]]] = {
    "ProfileChoices": [
        ("g8275-1", "G.8275.1"),
        ("g8275-2", "G.8275.2"),
        ("g8265-1", "G.8265.1"),
        ("enterprise", "Enterprise (RFC 9760)"),
        ("ieee1588-e2e", "IEEE 1588 end-to-end"),
        ("ieee1588-p2p", "IEEE 1588 peer-to-peer"),
        ("ieee1588-ha", "IEEE 1588 high accuracy"),
        ("smpte-2059-2", "SMPTE ST 2059-2"),
        ("ieee-c37-238", "IEEE C37.238"),
        ("ieee-802-1as", "IEEE 802.1AS"),
    ],
    "TransportChoices": [
        ("ethernet", "Ethernet"),
        ("udp-ipv4", "UDP over IPv4"),
        ("udp-ipv6", "UDP over IPv6"),
    ],
    "DelayMechanismChoices": [("e2e", "E2E"), ("p2p", "P2P")],
    "SynceOptionChoices": [("option-1", "Option 1"), ("option-2", "Option 2")],
    "ClockStatusChoices": [
        ("planned", "Planned", "cyan"),
        ("active", "Active", "green"),
        ("decommissioning", "Decommissioning", "yellow"),
    ],
    "RoleChoices": [
        ("t-gm", "T-GM"),
        ("t-bc", "T-BC"),
        ("t-tsc", "T-TSC"),
        ("t-tc", "T-TC"),
        ("t-bc-p", "T-BC-P"),
        ("t-bc-a", "T-BC-A"),
        ("t-tsc-p", "T-TSC-P"),
        ("t-tsc-a", "T-TSC-A"),
        ("packet-master", "Packet master"),
        ("packet-slave", "Packet slave"),
        ("grandmaster", "Grandmaster"),
        ("ordinary", "Ordinary"),
        ("boundary", "Boundary"),
        ("transparent", "Transparent"),
    ],
    "PrimaryReferenceChoices": [
        ("prtc-a", "PRTC-A"),
        ("prtc-b", "PRTC-B"),
        ("eprtc", "ePRTC"),
        ("gnss", "GNSS"),
        ("other", "Other"),
    ],
    "PerformanceClassChoices": [("A", "A"), ("B", "B"), ("C", "C"), ("D", "D")],
    "MulticastAddressChoices": [
        ("01-80-C2-00-00-0E", "01-80-C2-00-00-0E"),
        ("01-1B-19-00-00-00", "01-1B-19-00-00-00"),
    ],
    "QualityLevelChoices": [
        ("eprtc", "ePRTC"),
        ("prtc", "PRTC"),
        ("eprc", "ePRC"),
        ("prc", "PRC"),
        ("ssu-a", "SSU-A"),
        ("ssu-b", "SSU-B"),
        ("esec", "eSEC"),
        ("sec", "SEC"),
        ("dnu", "DNU"),
        ("prs", "PRS"),
        ("stu", "STU"),
        ("st2", "ST2"),
        ("tnc", "TNC"),
        ("st3e", "ST3E"),
        ("st3", "ST3"),
        ("smc", "SMC"),
        ("prov", "PROV"),
        ("dus", "DUS"),
    ],
    "BudgetStateChoices": [
        ("within", "Within budget", "green"),
        ("over", "Over budget", "red"),
        ("not_judged", "Not judged", "gray"),
    ],
    "WarningChoices": [
        ("equal-grandmasters", "Equal grandmasters"),
        ("unusual-quality", "Unusual quality values"),
        ("synce-missing", "SyncE missing"),
        ("hop-without-ptp", "Hop without PTP"),
        ("quality-too-low", "Quality level too low"),
        ("budget-exceeded", "Budget exceeded"),
        ("moved", "Moved in NetBox"),
    ],
    "PortStateChoices": [
        ("master", "Master"),
        ("slave", "Slave"),
        ("passive", "Passive"),
        ("other", "Other"),
    ],
}

E2E, P2P = ("e2e",), ("p2p",)
UDP = ("udp-ipv4", "udp-ipv6")
IEEE_ROLES = ("grandmaster", "ordinary", "boundary", "transparent")
# Profile -> roles, domain numbers, default domain number, transports and delay mechanisms; None is not checked.
PROFILES: dict[str, tuple[Any, ...]] = {
    "g8275-1": (("t-gm", "t-bc", "t-tsc", "t-tc"), (24, 43), 24, ("ethernet",), E2E),
    "g8275-2": (("t-gm", "t-bc-p", "t-bc-a", "t-tsc-p", "t-tsc-a"), (44, 63), 44, UDP, E2E),
    "g8265-1": (("packet-master", "packet-slave"), (4, 23), 4, UDP, E2E),
    "enterprise": (IEEE_ROLES, None, None, UDP, E2E),
    "ieee1588-e2e": (IEEE_ROLES, None, None, None, E2E),
    "ieee1588-p2p": (IEEE_ROLES, None, None, None, P2P),
    "ieee1588-ha": (IEEE_ROLES, None, None, None, None),
    "smpte-2059-2": (IEEE_ROLES, None, None, None, None),
    "ieee-c37-238": (IEEE_ROLES, None, None, None, None),
    "ieee-802-1as": (IEEE_ROLES, None, None, None, None),
}
IEEE_PROFILES = tuple(PROFILES)[3:]

ROLE_SETS = {
    "SLAVE_ROLES": {"t-tsc", "t-tsc-p", "t-tsc-a", "packet-slave"},
    "TRANSPARENT_ROLES": {"t-tc", "transparent"},
    "SOURCELESS_ROLES": {"t-gm", "packet-master", "grandmaster"},
    "SLAVE_ONLY_ROLES": {"ordinary"},
    "REFERENCE_ROLES": {
        "t-gm",
        "t-bc",
        "t-bc-a",
        "t-tsc-a",
        "packet-master",
        "grandmaster",
        "ordinary",
        "boundary",
    },
    "REFERENCE_REQUIRED_ROLES": {"t-gm", "packet-master"},
    "FREE_RUNNING_ROLES": {"grandmaster"},
    "SINGLE_PORT_ROLES": {"t-tsc"},
    "GRANDMASTER_ROLES": {"t-gm", "grandmaster"},
}

ATTRIBUTES = (
    "clock_class",
    "clock_accuracy",
    "offset_scaled_log_variance",
    "priority1",
    "priority2",
    "local_priority",
)
NOTHING: dict[str, set[int]] = {name: set() for name in ATTRIBUTES}
FIXED_QUALITY = {"clock_accuracy": {0xFE}, "offset_scaled_log_variance": {0xFFFF}}
T_GM = {"priority1": {128}, "clock_class": {6, 7, 140, 150, 160, 248}}
T_BC_PARTIAL = {"priority1": {128}, "clock_class": {135, 165, 248}}
T_TSC_PARTIAL = {"priority1": {128}, "clock_class": {248, 255}, "priority2": {255}}
# Profile and role -> allowed values of the attributes that are checked; an empty set allows no value.
ATTRIBUTE_VALUES: dict[tuple[str, str], dict[str, set[int]]] = {
    ("g8275-1", "t-gm"): T_GM,
    ("g8275-1", "t-bc"): {"priority1": {128}, "clock_class": {135, 140, 150, 160, 165, 248}, **FIXED_QUALITY},
    ("g8275-1", "t-tsc"): {"priority1": {128}, "clock_class": {255}, "priority2": {255}, **FIXED_QUALITY},
    ("g8275-1", "t-tc"): NOTHING,
    ("g8275-2", "t-gm"): T_GM,
    ("g8275-2", "t-bc-p"): T_BC_PARTIAL,
    ("g8275-2", "t-bc-a"): T_BC_PARTIAL,
    ("g8275-2", "t-tsc-p"): T_TSC_PARTIAL,
    ("g8275-2", "t-tsc-a"): T_TSC_PARTIAL,
    ("g8265-1", "packet-master"): {**NOTHING, "clock_class": set(range(80, 111))},
    ("g8265-1", "packet-slave"): {**NOTHING, "clock_class": {255}},
    **{(profile, role): {"local_priority": set()} for profile in IEEE_PROFILES for role in IEEE_ROLES[:3]},
    **{(profile, "transparent"): NOTHING for profile in IEEE_PROFILES},
}

T_BC_FILL = dict(zip(ATTRIBUTES, (248, 0xFE, 0xFFFF, 128, 128, 128), strict=True))
T_TSC_FILL = dict(zip(ATTRIBUTES, (255, 0xFE, 0xFFFF, 128, 255, 128), strict=True))
G8275_COMPARED = ("clock_class", "clock_accuracy", "offset_scaled_log_variance", "priority2")

# Every other table and value of the module, by its name.
TABLES: dict[str, Any] = {
    "REQUIRED_WHEN_ACTIVE": {
        "t-gm": ("clock_class", "clock_accuracy", "offset_scaled_log_variance"),
        "packet-master": ("clock_class",),
    },
    "PERFORMANCE_CLASSES": {
        "t-bc": ("A", "B", "C", "D"),
        "t-tsc": ("A", "B", "C", "D"),
        "t-tc": ("A", "B", "C"),
        "t-bc-p": ("A", "B"),
        "t-bc-a": ("A", "B"),
        "t-tsc-p": ("A", "B"),
        "t-tsc-a": ("A", "B"),
    },
    "CLOCK_ATTRIBUTES": ATTRIBUTES,
    "FILLED_PROFILES": {"g8275-1", "g8275-2", "g8265-1"},
    "FILL_VALUES": {
        "t-gm": {"priority1": 128, "priority2": 128, "local_priority": 128},
        "t-bc": T_BC_FILL,
        "t-bc-p": T_BC_FILL,
        "t-bc-a": T_BC_FILL,
        "t-tsc": T_TSC_FILL,
        "t-tsc-p": T_TSC_FILL,
        "t-tsc-a": T_TSC_FILL,
        "packet-slave": {"clock_class": 255},
    },
    "T_GM_REFERENCE_VALUES": {
        "prtc-a": {"clock_class": 6, "clock_accuracy": 0x21, "offset_scaled_log_variance": 0x4E5D},
        "prtc-b": {"clock_class": 6, "clock_accuracy": 0x21, "offset_scaled_log_variance": 0x4932},
        "eprtc": {"clock_class": 6, "clock_accuracy": 0x20, "offset_scaled_log_variance": 0x448D},
    },
    "PORT_LOCAL_PRIORITY_PROFILES": {"g8275-1", "g8275-2"},
    "DEFAULT_PORT_LOCAL_PRIORITY": 128,
    "MULTICAST_ADDRESS_PROFILES": {"g8275-1"},
    "TRANSPORT_IP_VERSIONS": {"udp-ipv4": 4, "udp-ipv6": 6},
    "MASTER_ONLY": {
        ("g8275-1", "t-tsc"): False,
        ("g8275-1", "t-tc"): False,
        ("g8275-2", "t-gm"): True,
        ("g8275-2", "t-tsc-p"): False,
        ("g8275-2", "t-tsc-a"): False,
        ("g8265-1", "packet-master"): True,
        ("g8265-1", "packet-slave"): False,
        **{(profile, "transparent"): False for profile in IEEE_PROFILES},
    },
    "OFFERED_MASTER_ONLY": {
        "t-gm": True,
        "packet-master": True,
        **dict.fromkeys(("t-bc", "t-bc-p", "t-bc-a", "boundary")),
        **dict.fromkeys(("t-tsc", "t-tc", "t-tsc-p", "t-tsc-a", "packet-slave"), False),
        **dict.fromkeys(("grandmaster", "ordinary", "transparent"), False),
    },
    "INTERVAL_FIELDS": (
        "log_announce_interval",
        "log_sync_interval",
        "log_min_delay_req_interval",
        "log_min_pdelay_req_interval",
    ),
    "INTERVAL_DELAY_MECHANISMS": {"log_min_delay_req_interval": "e2e", "log_min_pdelay_req_interval": "p2p"},
    "INTERVAL_RANGES": {
        profile: dict(
            zip(("log_announce_interval", "log_sync_interval", "log_min_delay_req_interval"), ranges, strict=True)
        )
        for profile, ranges in {
            "g8275-1": ((-3, -3), (-4, -4), (-4, -4)),
            "g8275-2": ((-3, 0), (-7, 0), (-7, 0)),
            "g8265-1": ((-3, 4), (-7, 4), (-7, 4)),
            "enterprise": ((0, 0), (-7, 7), (-7, 7)),
        }.items()
    },
    "INTERVAL_FILL_VALUES": {
        "g8275-1": {"log_announce_interval": -3, "log_sync_interval": -4, "log_min_delay_req_interval": -4},
    },
    "QUALITY_LEVELS": {
        "option-1": ("eprtc", "prtc", "eprc", "prc", "ssu-a", "ssu-b", "esec", "sec", "dnu"),
        "option-2": (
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
        ),
    },
    "UNRANKED_QUALITY_LEVELS": {"prov"},
    "BUDGET_PROFILES": {"g8275-1"},
    "DEFAULT_NETWORK_LIMIT_NS": 1100,
    "DEFAULT_DYNAMIC_ALLOWANCE_NS": 200,
    "CLASS_LIMITS_NS": {"A": 50, "B": 20, "C": 10},
    "REFERENCE_ACCURACY_NS": {"prtc-a": 100, "prtc-b": 40, "eprtc": 30},
    "COMPARED_FIELDS": {
        "g8275-1": G8275_COMPARED,
        "g8275-2": G8275_COMPARED,
        **dict.fromkeys(IEEE_PROFILES, ("priority1", *G8275_COMPARED)),
    },
    "HIGHEST_CLASS_OF_INTENDED_EQUALITY": 127,
}


class DeclaredChoicesTest(SimpleTestCase):
    """The values that are stored, and the labels and colours that are shown for them."""

    maxDiff = None

    def test_values_labels_and_colours(self) -> None:
        """Every choice set offers exactly its values, in order, each with its label and its colour."""
        for name, expected in CHOICES.items():
            with self.subTest(choices=name):
                choice_set = getattr(choices, name)
                self.assertEqual([(value, str(label)) for value, label in choice_set], [row[:2] for row in expected])
                colours = {row[0]: row[2] for row in expected if len(row) == 3}
                self.assertEqual({value: colour for value, colour in choice_set.colors.items() if colour}, colours)


class DeclaredProfilesTest(SimpleTestCase):
    """The tables of the profiles hold what the standards prescribe."""

    maxDiff = None

    def test_rules_for_domains(self) -> None:
        """Each profile has its roles, domain numbers, default number, transports and delay mechanisms."""
        found = {
            profile: (
                rules.roles,
                rules.domain_numbers,
                rules.default_domain_number,
                rules.transports,
                rules.delay_mechanisms,
            )
            for profile, rules in profiles.PROFILES.items()
        }
        self.assertEqual(found, PROFILES)

    def test_rules_cannot_be_changed(self) -> None:
        """The rules of a profile cannot be overwritten while NetBox runs."""
        with self.assertRaises(FrozenInstanceError):
            profiles.PROFILES["g8275-1"].default_domain_number = 30  # type: ignore[misc]

    def test_sets_of_roles(self) -> None:
        """Each set of roles holds exactly the roles it is meant for."""
        for name, expected in ROLE_SETS.items():
            with self.subTest(roles=name):
                self.assertEqual(getattr(profiles, name), expected)

    def test_allowed_attribute_values(self) -> None:
        """Each role of each profile allows exactly the values of the standard."""
        self.assertEqual(set(profiles.ATTRIBUTE_VALUES), set(ATTRIBUTE_VALUES))
        for pair, expected in ATTRIBUTE_VALUES.items():
            with self.subTest(profile=pair[0], role=pair[1]):
                self.assertEqual(profiles.ATTRIBUTE_VALUES[pair], expected)

    def test_other_tables(self) -> None:
        """Filling, ports, intervals, quality levels, budget and comparison use the values of the standards."""
        for name, expected in TABLES.items():
            with self.subTest(table=name):
                self.assertEqual(getattr(profiles, name), expected)
