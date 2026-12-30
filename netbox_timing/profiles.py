"""What the PTP profiles prescribe, as data.

The rules, the filling of empty values, the forms and the analyses read these tables; no
other module repeats a value of a standard. The clauses named here are those of ITU-T G.8275.1
(02/2026), G.8275.2 (02/2026), G.8265.1 (11/2022, Amendment 1), G.8273.2, G.8273.3, G.8273.4,
G.8271.1, G.8272, G.8272.1, G.781 (01/2026) and RFC 9760.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from .choices import (
    DelayMechanismChoices,
    PerformanceClassChoices,
    PrimaryReferenceChoices,
    ProfileChoices,
    QualityLevelChoices,
    RoleChoices,
    SynceOptionChoices,
    TransportChoices,
)

P = ProfileChoices
R = RoleChoices
Q = QualityLevelChoices


@dataclass(frozen=True)
class ProfileRules:
    """What one profile prescribes for a domain.

    Attributes:
        roles: the clock roles of the profile.
        domain_numbers: lowest and highest domain number, or None when it is not checked.
        default_domain_number: the number the form offers, or None.
        transports: the allowed transports, or None when they are not checked.
        delay_mechanisms: the allowed delay mechanisms, or None when they are not checked.

    """

    roles: tuple[str, ...]
    domain_numbers: tuple[int, int] | None = None
    default_domain_number: int | None = None
    transports: tuple[str, ...] | None = None
    delay_mechanisms: tuple[str, ...] | None = None


_UDP = (TransportChoices.UDP_IPV4, TransportChoices.UDP_IPV6)
_E2E = (DelayMechanismChoices.E2E,)
_P2P = (DelayMechanismChoices.P2P,)
_IEEE_ROLES = (R.GRANDMASTER, R.ORDINARY, R.BOUNDARY, R.TRANSPARENT)

# G.8275.1 6.2.1, A.3.3, A.5; G.8275.2 Table A.1, A.3.2, A.5; G.8265.1 Table A.1, 6.4, A.5; RFC 9760 5, 6, 14.
PROFILES: Mapping[str, ProfileRules] = {
    P.G8275_1: ProfileRules(
        roles=(R.T_GM, R.T_BC, R.T_TSC, R.T_TC),
        domain_numbers=(24, 43),
        default_domain_number=24,
        transports=(TransportChoices.ETHERNET,),
        delay_mechanisms=_E2E,
    ),
    P.G8275_2: ProfileRules(
        roles=(R.T_GM, R.T_BC_P, R.T_BC_A, R.T_TSC_P, R.T_TSC_A),
        domain_numbers=(44, 63),
        default_domain_number=44,
        transports=_UDP,
        delay_mechanisms=_E2E,
    ),
    P.G8265_1: ProfileRules(
        roles=(R.PACKET_MASTER, R.PACKET_SLAVE),
        domain_numbers=(4, 23),
        default_domain_number=4,
        transports=_UDP,
        delay_mechanisms=_E2E,
    ),
    P.ENTERPRISE: ProfileRules(roles=_IEEE_ROLES, transports=_UDP, delay_mechanisms=_E2E),
    P.IEEE1588_E2E: ProfileRules(roles=_IEEE_ROLES, delay_mechanisms=_E2E),
    P.IEEE1588_P2P: ProfileRules(roles=_IEEE_ROLES, delay_mechanisms=_P2P),
    P.IEEE1588_HA: ProfileRules(roles=_IEEE_ROLES),
    P.SMPTE_2059_2: ProfileRules(roles=_IEEE_ROLES),
    P.IEEE_C37_238: ProfileRules(roles=_IEEE_ROLES),
    P.IEEE_802_1AS: ProfileRules(roles=_IEEE_ROLES),
}

# --- Roles -----------------------------------------------------------------------------------

# Roles that only take time: never an upstream, and none of their ports is master only.
SLAVE_ROLES = frozenset({R.T_TSC, R.T_TSC_P, R.T_TSC_A, R.PACKET_SLAVE})
# Roles that forward PTP messages and take part in no selection of a master.
TRANSPARENT_ROLES = frozenset({R.T_TC, R.TRANSPARENT})
# Roles that stand at the start of a chain and have no sources.
SOURCELESS_ROLES = frozenset({R.T_GM, R.PACKET_MASTER, R.GRANDMASTER})
# The only role that can be set to slave only.
SLAVE_ONLY_ROLES = frozenset({R.ORDINARY})
# Roles that may have a primary reference, as long as the clock is not slave only.
REFERENCE_ROLES = frozenset(
    {R.T_GM, R.T_BC, R.T_BC_A, R.T_TSC_A, R.PACKET_MASTER, R.GRANDMASTER, R.ORDINARY, R.BOUNDARY}
)
# Roles that need a primary reference to be active.
REFERENCE_REQUIRED_ROLES = frozenset({R.T_GM, R.PACKET_MASTER})
# Roles that may be active without a reference and without a source.
FREE_RUNNING_ROLES = frozenset({R.GRANDMASTER})
# Roles whose clocks have one port only (G.8275.1 Table A.1).
SINGLE_PORT_ROLES = frozenset({R.T_TSC})
# The PTP attributes a clock needs to be active.
REQUIRED_WHEN_ACTIVE: Mapping[str, tuple[str, ...]] = {
    R.T_GM: ("clock_class", "clock_accuracy", "offset_scaled_log_variance"),
    R.PACKET_MASTER: ("clock_class",),
}

# Allowed performance classes; a role that is not listed has none (G.8273.2, G.8273.3, G.8273.4).
_A_TO_D = tuple(PerformanceClassChoices.values())
PERFORMANCE_CLASSES: Mapping[str, tuple[str, ...]] = {
    R.T_BC: _A_TO_D,
    R.T_TSC: _A_TO_D,
    R.T_TC: _A_TO_D[:3],
    R.T_BC_P: _A_TO_D[:2],
    R.T_BC_A: _A_TO_D[:2],
    R.T_TSC_P: _A_TO_D[:2],
    R.T_TSC_A: _A_TO_D[:2],
}

# --- PTP attributes of a clock ------------------------------------------------------------------

CLOCK_ATTRIBUTES = (
    "clock_class",
    "clock_accuracy",
    "offset_scaled_log_variance",
    "priority1",
    "priority2",
    "local_priority",
)

# An attribute with this set of allowed values has to be empty.
MUST_BE_EMPTY: frozenset[int] = frozenset()

_ALL_EMPTY = dict.fromkeys(CLOCK_ATTRIBUTES, MUST_BE_EMPTY)
_P1 = {"priority1": frozenset({128})}
_FE_FFFF = {"clock_accuracy": frozenset({0xFE}), "offset_scaled_log_variance": frozenset({0xFFFF})}
_T_GM = {**_P1, "clock_class": frozenset({6, 7, 140, 150, 160, 248})}
_T_BC_PARTIAL = {**_P1, "clock_class": frozenset({135, 165, 248})}
_T_TSC_PARTIAL = {**_P1, "clock_class": frozenset({248, 255}), "priority2": frozenset({255})}

_ITU_ATTRIBUTE_VALUES: dict[tuple[str, str], Mapping[str, frozenset[int]]] = {
    (P.G8275_1, R.T_GM): _T_GM,
    (P.G8275_1, R.T_BC): {**_P1, **_FE_FFFF, "clock_class": frozenset({135, 140, 150, 160, 165, 248})},
    (P.G8275_1, R.T_TSC): {**_P1, **_FE_FFFF, "clock_class": frozenset({255}), "priority2": frozenset({255})},
    (P.G8275_1, R.T_TC): _ALL_EMPTY,
    (P.G8275_2, R.T_GM): _T_GM,
    (P.G8275_2, R.T_BC_P): _T_BC_PARTIAL,
    (P.G8275_2, R.T_BC_A): _T_BC_PARTIAL,
    (P.G8275_2, R.T_TSC_P): _T_TSC_PARTIAL,
    (P.G8275_2, R.T_TSC_A): _T_TSC_PARTIAL,
    (P.G8265_1, R.PACKET_MASTER): {**_ALL_EMPTY, "clock_class": frozenset(range(80, 111))},
    (P.G8265_1, R.PACKET_SLAVE): {**_ALL_EMPTY, "clock_class": frozenset({255})},
}

# (profile, role) -> attribute -> allowed values. It holds every pair of a profile and one of its
# roles. An attribute that is not listed is not checked; MUST_BE_EMPTY means no value is allowed.
ATTRIBUTE_VALUES: Mapping[tuple[str, str], Mapping[str, frozenset[int]]] = {
    **{
        (profile, role): _ALL_EMPTY if role in TRANSPARENT_ROLES else {"local_priority": MUST_BE_EMPTY}
        for profile, rules in PROFILES.items()
        for role in rules.roles
        if rules.roles == _IEEE_ROLES
    },
    **_ITU_ATTRIBUTE_VALUES,
}

# --- Filling of empty values ----------------------------------------------------------------------

# Under these profiles the empty attributes of a clock are filled.
FILLED_PROFILES = frozenset({P.G8275_1, P.G8275_2, P.G8265_1})


def _attributes(*values: int) -> dict[str, int]:
    """Return the six attributes with the given values, in the order of CLOCK_ATTRIBUTES."""
    return dict(zip(CLOCK_ATTRIBUTES, values, strict=True))


_T_BC_FILL = _attributes(248, 0xFE, 0xFFFF, 128, 128, 128)
_T_TSC_FILL = _attributes(255, 0xFE, 0xFFFF, 128, 255, 128)

# Role -> attribute -> value for an empty attribute. A T-GM has these whatever its reference is.
FILL_VALUES: Mapping[str, Mapping[str, int]] = {
    R.T_GM: {"priority1": 128, "priority2": 128, "local_priority": 128},
    R.T_BC: _T_BC_FILL,
    R.T_BC_P: _T_BC_FILL,
    R.T_BC_A: _T_BC_FILL,
    R.T_TSC: _T_TSC_FILL,
    R.T_TSC_P: _T_TSC_FILL,
    R.T_TSC_A: _T_TSC_FILL,
    R.PACKET_SLAVE: {"clock_class": 255},
}

# Reference -> attribute -> value for an empty attribute of a T-GM with that reference. The accuracy
# and the variance are also the recommended values (G.8275.1 6.3.5).
T_GM_REFERENCE_VALUES: Mapping[str, Mapping[str, int]] = {
    PrimaryReferenceChoices.PRTC_A: {
        "clock_class": 6,
        "clock_accuracy": 0x21,
        "offset_scaled_log_variance": 0x4E5D,
    },
    PrimaryReferenceChoices.PRTC_B: {
        "clock_class": 6,
        "clock_accuracy": 0x21,
        "offset_scaled_log_variance": 0x4932,
    },
    PrimaryReferenceChoices.EPRTC: {
        "clock_class": 6,
        "clock_accuracy": 0x20,
        "offset_scaled_log_variance": 0x448D,
    },
}

# --- Ports --------------------------------------------------------------------------------------

# Profiles that know a local priority of a port, and the value that fills an empty one.
PORT_LOCAL_PRIORITY_PROFILES = frozenset({P.G8275_1, P.G8275_2})
DEFAULT_PORT_LOCAL_PRIORITY = 128
# Profiles under which a port can have a multicast address.
MULTICAST_ADDRESS_PROFILES = frozenset({P.G8275_1})
# Transport -> IP version of the address of a port; a transport that is not listed has no address.
TRANSPORT_IP_VERSIONS: Mapping[str, int] = {TransportChoices.UDP_IPV4: 4, TransportChoices.UDP_IPV6: 6}

# (profile, role) -> the one value of master_only the pair allows; other pairs allow both values.
# A slave-only clock allows only False, whatever this table says.
MASTER_ONLY: Mapping[tuple[str, str], bool] = {
    **{
        (profile, role): False
        for profile, rules in PROFILES.items()
        for role in rules.roles
        if role in SLAVE_ROLES | TRANSPARENT_ROLES
    },
    (P.G8275_2, R.T_GM): True,
    (P.G8265_1, R.PACKET_MASTER): True,
}
# Role -> value of master_only the add form offers; None means that the user has to choose.
OFFERED_MASTER_ONLY: Mapping[str, bool | None] = {
    **dict.fromkeys(RoleChoices.values(), False),
    R.T_GM: True,
    R.PACKET_MASTER: True,
    R.T_BC: None,
    R.T_BC_P: None,
    R.T_BC_A: None,
    R.BOUNDARY: None,
}

INTERVAL_FIELDS = (
    "log_announce_interval",
    "log_sync_interval",
    "log_min_delay_req_interval",
    "log_min_pdelay_req_interval",
)
# Interval that is used only with one delay mechanism -> that mechanism.
INTERVAL_DELAY_MECHANISMS: Mapping[str, str] = {
    "log_min_delay_req_interval": DelayMechanismChoices.E2E,
    "log_min_pdelay_req_interval": DelayMechanismChoices.P2P,
}
# Profile -> interval -> lowest and highest value; what is not listed is not checked.
# G.8275.1 Table A.5; G.8275.2 A.3.4; G.8265.1 6.5, A.3.4; RFC 9760 7.
INTERVAL_RANGES: Mapping[str, Mapping[str, tuple[int, int]]] = {
    P.G8275_1: {
        "log_announce_interval": (-3, -3),
        "log_sync_interval": (-4, -4),
        "log_min_delay_req_interval": (-4, -4),
    },
    P.G8275_2: {
        "log_announce_interval": (-3, 0),
        "log_sync_interval": (-7, 0),
        "log_min_delay_req_interval": (-7, 0),
    },
    P.G8265_1: {
        "log_announce_interval": (-3, 4),
        "log_sync_interval": (-7, 4),
        "log_min_delay_req_interval": (-7, 4),
    },
    P.ENTERPRISE: {
        "log_announce_interval": (0, 0),
        "log_sync_interval": (-7, 7),
        "log_min_delay_req_interval": (-7, 7),
    },
}
# Profile -> interval -> value that fills an empty interval.
INTERVAL_FILL_VALUES: Mapping[str, Mapping[str, int]] = {
    P.G8275_1: {"log_announce_interval": -3, "log_sync_interval": -4, "log_min_delay_req_interval": -4},
}

# --- SyncE ----------------------------------------------------------------------------------------

# Networking option -> its quality levels, best first (G.781 Tables 6-1 and 6-2).
QUALITY_LEVELS: Mapping[str, tuple[str, ...]] = {
    SynceOptionChoices.OPTION_1: (
        Q.EPRTC,
        Q.PRTC,
        Q.EPRC,
        Q.PRC,
        Q.SSU_A,
        Q.SSU_B,
        Q.ESEC,
        Q.SEC,
        Q.DNU,
    ),
    SynceOptionChoices.OPTION_2: (
        Q.EPRTC,
        Q.PRTC,
        Q.EPRC,
        Q.PRS,
        Q.STU,
        Q.ST2,
        Q.TNC,
        Q.ST3E,
        Q.ESEC,
        Q.ST3,
        Q.SMC,
        Q.PROV,
        Q.DUS,
    ),
}
# Levels whose place the operator may change, so that a comparison with them is not judged.
UNRANKED_QUALITY_LEVELS = frozenset({Q.PROV})

# --- Time-error budget and warnings ---------------------------------------------------------------

# Profiles with a time-error budget and its two limits.
BUDGET_PROFILES = frozenset({P.G8275_1})
# What the form offers for the two limits (G.8271.1 7.3 and Table V.1).
DEFAULT_NETWORK_LIMIT_NS = 1100
DEFAULT_DYNAMIC_ALLOWANCE_NS = 200
# Constant time error of a clock by class (G.8273.2 Table 7-3, G.8273.3 Table 7-2); class D has none.
CLASS_LIMITS_NS: Mapping[str, int] = {
    PerformanceClassChoices.CLASS_A: 50,
    PerformanceClassChoices.CLASS_B: 20,
    PerformanceClassChoices.CLASS_C: 10,
}
# Accuracy of a reference (G.8272, G.8272.1); a reference that is not listed is not judged.
REFERENCE_ACCURACY_NS: Mapping[str, int] = {
    PrimaryReferenceChoices.PRTC_A: 100,
    PrimaryReferenceChoices.PRTC_B: 40,
    PrimaryReferenceChoices.EPRTC: 30,
}

# Roles that are compared with each other as grandmasters of a domain.
GRANDMASTER_ROLES = frozenset({R.T_GM, R.GRANDMASTER})
_G8275_COMPARED = ("clock_class", "clock_accuracy", "offset_scaled_log_variance", "priority2")
_IEEE_COMPARED = ("priority1", *_G8275_COMPARED)
# Profile -> transmitted fields that prefer one grandmaster to another. G.8265.1 is not listed,
# because each slave ranks its masters itself.
COMPARED_FIELDS: Mapping[str, tuple[str, ...]] = {
    **{profile: _IEEE_COMPARED for profile, rules in PROFILES.items() if rules.roles == _IEEE_ROLES},
    P.G8275_1: _G8275_COMPARED,
    P.G8275_2: _G8275_COMPARED,
}
# Up to this clock class, equal T-GMs are each followed by the clocks nearest to them.
HIGHEST_CLASS_OF_INTENDED_EQUALITY = 127
