"""Filling of empty values with those the profile prescribes.

The models call these functions from ``clean()``, so that the filled values are judged, and
again from ``save()``, so that every way of writing a row stores the same values.
"""

from collections.abc import Mapping

from ..choices import RoleChoices
from ..models import ClockNode, TimingPort
from ..profiles import (
    DEFAULT_PORT_LOCAL_PRIORITY,
    FILL_VALUES,
    FILLED_PROFILES,
    INTERVAL_FILL_VALUES,
    PORT_LOCAL_PRIORITY_PROFILES,
    PROFILES,
    T_GM_REFERENCE_VALUES,
)
from .base import is_complete


def fill_clock(clock: ClockNode) -> list[str]:
    """Fill the empty PTP attributes of a clock and return the names of the filled fields.

    A value that is not empty is never overwritten.
    """
    if not is_complete(clock, "domain", "role"):
        return []
    profile = clock.domain.profile
    if profile not in FILLED_PROFILES or clock.role not in PROFILES[profile].roles:
        return []
    values = dict(FILL_VALUES.get(clock.role, {}))
    if clock.role == RoleChoices.T_GM and clock.primary_reference:
        values.update(T_GM_REFERENCE_VALUES.get(clock.primary_reference, {}))
    return _fill(clock, values)


def fill_port(port: TimingPort) -> list[str]:
    """Fill the empty local priority and message intervals of a port and return the names of the filled fields.

    A value that is not empty is never overwritten.
    """
    if not is_complete(port, "clock") or not is_complete(port.clock, "domain"):
        return []
    profile = port.clock.domain.profile
    values = dict(INTERVAL_FILL_VALUES.get(profile, {}))
    if profile in PORT_LOCAL_PRIORITY_PROFILES:
        values["local_priority"] = DEFAULT_PORT_LOCAL_PRIORITY
    return _fill(port, values)


def _fill(instance: ClockNode | TimingPort, values: Mapping[str, int]) -> list[str]:
    """Set those of the fields that are empty to the given values and return their names."""
    empty = [name for name in values if getattr(instance, name) is None]
    for name in empty:
        setattr(instance, name, values[name])
    return empty
