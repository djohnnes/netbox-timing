"""Choice sets of netbox-timing.

The profile rules in ``netbox_timing.profiles`` depend on these exact values, so none of the
sets has a ``key``: a site cannot extend them through NetBox's ``FIELD_CHOICES`` setting.
"""

from django.utils.translation import gettext_lazy as _
from utilities.choices import ChoiceSet


class ProfileChoices(ChoiceSet):
    """The PTP profiles a timing domain can work with."""

    G8275_1 = "g8275-1"
    G8275_2 = "g8275-2"
    G8265_1 = "g8265-1"
    ENTERPRISE = "enterprise"
    IEEE1588_E2E = "ieee1588-e2e"
    IEEE1588_P2P = "ieee1588-p2p"
    IEEE1588_HA = "ieee1588-ha"
    SMPTE_2059_2 = "smpte-2059-2"
    IEEE_C37_238 = "ieee-c37-238"
    IEEE_802_1AS = "ieee-802-1as"

    CHOICES = (
        (G8275_1, "G.8275.1"),
        (G8275_2, "G.8275.2"),
        (G8265_1, "G.8265.1"),
        (ENTERPRISE, _("Enterprise (RFC 9760)")),
        (IEEE1588_E2E, _("IEEE 1588 end-to-end")),
        (IEEE1588_P2P, _("IEEE 1588 peer-to-peer")),
        (IEEE1588_HA, _("IEEE 1588 high accuracy")),
        (SMPTE_2059_2, "SMPTE ST 2059-2"),
        (IEEE_C37_238, "IEEE C37.238"),
        (IEEE_802_1AS, "IEEE 802.1AS"),
    )


class TransportChoices(ChoiceSet):
    """The network protocols that can carry the PTP messages of a domain."""

    ETHERNET = "ethernet"
    UDP_IPV4 = "udp-ipv4"
    UDP_IPV6 = "udp-ipv6"

    CHOICES = (
        (ETHERNET, _("Ethernet")),
        (UDP_IPV4, _("UDP over IPv4")),
        (UDP_IPV6, _("UDP over IPv6")),
    )


class DelayMechanismChoices(ChoiceSet):
    """The two ways in which PTP measures the path delay."""

    E2E = "e2e"
    P2P = "p2p"

    CHOICES = (
        (E2E, "E2E"),
        (P2P, "P2P"),
    )


class SynceOptionChoices(ChoiceSet):
    """The networking options of ITU-T G.781; each has its own quality levels."""

    OPTION_1 = "option-1"
    OPTION_2 = "option-2"

    CHOICES = (
        (OPTION_1, _("Option 1")),
        (OPTION_2, _("Option 2")),
    )


class ClockStatusChoices(ChoiceSet):
    """The planning states of a clock."""

    PLANNED = "planned"
    ACTIVE = "active"
    DECOMMISSIONING = "decommissioning"

    CHOICES = (
        (PLANNED, _("Planned"), "cyan"),
        (ACTIVE, _("Active"), "green"),
        (DECOMMISSIONING, _("Decommissioning"), "yellow"),
    )


class RoleChoices(ChoiceSet):
    """The clock roles of all profiles; ``profiles.PROFILES`` says which profile has which."""

    T_GM = "t-gm"
    T_BC = "t-bc"
    T_TSC = "t-tsc"
    T_TC = "t-tc"
    T_BC_P = "t-bc-p"
    T_BC_A = "t-bc-a"
    T_TSC_P = "t-tsc-p"
    T_TSC_A = "t-tsc-a"
    PACKET_MASTER = "packet-master"
    PACKET_SLAVE = "packet-slave"
    GRANDMASTER = "grandmaster"
    ORDINARY = "ordinary"
    BOUNDARY = "boundary"
    TRANSPARENT = "transparent"

    CHOICES = (
        (T_GM, "T-GM"),
        (T_BC, "T-BC"),
        (T_TSC, "T-TSC"),
        (T_TC, "T-TC"),
        (T_BC_P, "T-BC-P"),
        (T_BC_A, "T-BC-A"),
        (T_TSC_P, "T-TSC-P"),
        (T_TSC_A, "T-TSC-A"),
        (PACKET_MASTER, _("Packet master")),
        (PACKET_SLAVE, _("Packet slave")),
        (GRANDMASTER, _("Grandmaster")),
        (ORDINARY, _("Ordinary")),
        (BOUNDARY, _("Boundary")),
        (TRANSPARENT, _("Transparent")),
    )


class PrimaryReferenceChoices(ChoiceSet):
    """The time references a clock can have of its own."""

    PRTC_A = "prtc-a"
    PRTC_B = "prtc-b"
    EPRTC = "eprtc"
    GNSS = "gnss"
    OTHER = "other"

    CHOICES = (
        (PRTC_A, "PRTC-A"),
        (PRTC_B, "PRTC-B"),
        (EPRTC, "ePRTC"),
        (GNSS, "GNSS"),
        (OTHER, _("Other")),
    )


class PerformanceClassChoices(ChoiceSet):
    """The performance classes of the telecom clocks."""

    CLASS_A = "A"
    CLASS_B = "B"
    CLASS_C = "C"
    CLASS_D = "D"

    CHOICES = (
        (CLASS_A, "A"),
        (CLASS_B, "B"),
        (CLASS_C, "C"),
        (CLASS_D, "D"),
    )


class MulticastAddressChoices(ChoiceSet):
    """The two destination addresses of ITU-T G.8275.1, stored as the standard writes them."""

    NON_FORWARDABLE = "01-80-C2-00-00-0E"
    FORWARDABLE = "01-1B-19-00-00-00"

    CHOICES = (
        (NON_FORWARDABLE, "01-80-C2-00-00-0E"),
        (FORWARDABLE, "01-1B-19-00-00-00"),
    )


class QualityLevelChoices(ChoiceSet):
    """The SyncE quality levels of both networking options.

    ``profiles.QUALITY_LEVELS`` says which option has which level, and in which order.
    """

    EPRTC = "eprtc"
    PRTC = "prtc"
    EPRC = "eprc"
    PRC = "prc"
    SSU_A = "ssu-a"
    SSU_B = "ssu-b"
    ESEC = "esec"
    SEC = "sec"
    DNU = "dnu"
    PRS = "prs"
    STU = "stu"
    ST2 = "st2"
    TNC = "tnc"
    ST3E = "st3e"
    ST3 = "st3"
    SMC = "smc"
    PROV = "prov"
    DUS = "dus"

    CHOICES = (
        (EPRTC, "ePRTC"),
        (PRTC, "PRTC"),
        (EPRC, "ePRC"),
        (PRC, "PRC"),
        (SSU_A, "SSU-A"),
        (SSU_B, "SSU-B"),
        (ESEC, "eSEC"),
        (SEC, "SEC"),
        (DNU, "DNU"),
        (PRS, "PRS"),
        (STU, "STU"),
        (ST2, "ST2"),
        (TNC, "TNC"),
        (ST3E, "ST3E"),
        (ST3, "ST3"),
        (SMC, "SMC"),
        (PROV, "PROV"),
        (DUS, "DUS"),
    )


class BudgetStateChoices(ChoiceSet):
    """The outcomes of the time-error budget; computed when read, never stored."""

    WITHIN = "within"
    OVER = "over"
    NOT_JUDGED = "not_judged"

    CHOICES = (
        (WITHIN, _("Within budget"), "green"),
        (OVER, _("Over budget"), "red"),
        (NOT_JUDGED, _("Not judged"), "gray"),
    )


class WarningChoices(ChoiceSet):
    """The kinds of warnings about a plan; computed when read, never stored."""

    EQUAL_GRANDMASTERS = "equal-grandmasters"
    UNUSUAL_QUALITY = "unusual-quality"
    SYNCE_MISSING = "synce-missing"
    HOP_WITHOUT_PTP = "hop-without-ptp"
    QUALITY_TOO_LOW = "quality-too-low"
    BUDGET_EXCEEDED = "budget-exceeded"
    MOVED = "moved"

    CHOICES = (
        (EQUAL_GRANDMASTERS, _("Equal grandmasters")),
        (UNUSUAL_QUALITY, _("Unusual quality values")),
        (SYNCE_MISSING, _("SyncE missing")),
        (HOP_WITHOUT_PTP, _("Hop without PTP")),
        (QUALITY_TOO_LOW, _("Quality level too low")),
        (BUDGET_EXCEEDED, _("Budget exceeded")),
        (MOVED, _("Moved in NetBox")),
    )


class PortStateChoices(ChoiceSet):
    """The port states a drift check file can report; never stored."""

    MASTER = "master"
    SLAVE = "slave"
    PASSIVE = "passive"
    OTHER = "other"

    CHOICES = (
        (MASTER, _("Master")),
        (SLAVE, _("Slave")),
        (PASSIVE, _("Passive")),
        (OTHER, _("Other")),
    )
