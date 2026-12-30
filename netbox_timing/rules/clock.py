"""Rules 2 to 5: the role, the PTP attributes, the performance class and the reference of a clock."""

from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from ..models import ClockNode, TimingSource
from ..profiles import (
    ATTRIBUTE_VALUES,
    MASTER_ONLY,
    PERFORMANCE_CLASSES,
    PROFILES,
    REFERENCE_ROLES,
    SINGLE_PORT_ROLES,
    SLAVE_ONLY_ROLES,
    SLAVE_ROLES,
    SOURCELESS_ROLES,
)
from ..utils import format_hex
from .base import stored

# Attributes that are shown in hexadecimal, and their number of digits.
_HEX_DIGITS = {"clock_accuracy": 2, "offset_scaled_log_variance": 4}

# Also the answer when the database refuses the second of two that are stored at the same moment.
DUPLICATE_CLOCK = gettext_lazy("The device already has a clock in this domain.")


def validate(clock: ClockNode) -> None:
    """Run every check of a clock except rules 12 and 13; the first that fails raises ``ValidationError``.

    The empty PTP attributes have been filled before.
    """
    check_unique(clock)
    check_role(clock)
    check_slave_only(clock)
    check_frozen_fields(clock)
    check_role_change(clock)
    check_attributes(clock)
    check_performance_class(clock)
    check_primary_reference(clock)


def check_unique(clock: ClockNode) -> None:
    """Refuse a second clock of the same device in the same domain, by a query of its own. Returns None."""
    others = ClockNode.objects.filter(device_id=clock.device_id, domain_id=clock.domain_id).exclude(pk=clock.pk)
    if others.exists():
        raise ValidationError({"device": DUPLICATE_CLOCK})


def check_role(clock: ClockNode) -> None:
    """Refuse a role that the profile of the domain does not have (rule 2). Returns None."""
    rules = PROFILES.get(clock.domain.profile)
    if rules is None or clock.role not in rules.roles:
        raise ValidationError(
            {
                "role": ValidationError(
                    _("The profile %(profile)s does not have the role %(role)s."),
                    params={"profile": clock.domain.get_profile_display(), "role": clock.get_role_display()},
                )
            }
        )


def check_slave_only(clock: ClockNode) -> None:
    """Refuse ``slave_only`` for every role but ``ordinary``. Returns None."""
    if clock.slave_only and clock.role not in SLAVE_ONLY_ROLES:
        raise ValidationError({"slave_only": _("Only a clock with the role Ordinary can be set to slave only.")})


def check_frozen_fields(clock: ClockNode) -> None:
    """Refuse a changed domain or device while the clock has ports (rule 2). Returns None."""
    before = stored(clock)
    if before is None:
        return
    errors = {}
    if clock.domain_id != before.domain_id:
        errors["domain"] = _("The domain cannot change while the clock has ports.")
    if clock.device_id != before.device_id:
        errors["device"] = _("The device cannot change while the clock has ports.")
    if errors and before.ports.exists():
        raise ValidationError(errors)


def check_role_change(clock: ClockNode) -> None:
    """Refuse a changed role or ``slave_only`` that existing ports or sources do not allow (rule 2).

    The ports and sources of the clock are judged by rules 6 and 9, and so are the sources of
    other clocks that name one of its ports as upstream. Returns None.
    """
    before = stored(clock)
    if before is None or (clock.role, clock.slave_only) == (before.role, before.slave_only):
        return
    master_only = False if clock.slave_only else MASTER_ONLY.get((clock.domain.profile, clock.role))
    only_receives = clock.slave_only or clock.role in SLAVE_ROLES
    problems = []
    if master_only is True and before.ports.filter(master_only=False).exists():
        problems.append(_("Every port of such a clock is master only, but a port of this clock is not."))
    if master_only is False and before.ports.filter(master_only=True).exists():
        problems.append(_("No port of such a clock is master only, but a port of this clock is."))
    if clock.role in SINGLE_PORT_ROLES and before.ports.count() > 1:
        problems.append(_("Such a clock has one port only, but this clock has several."))
    if clock.role in SOURCELESS_ROLES and before.sources.exists():
        problems.append(_("Such a clock has no sources, but this clock has."))
    if only_receives and TimingSource.objects.filter(upstream__clock=before).exists():
        problems.append(_("Such a clock is never an upstream, but another clock has this one as a source."))
    if problems:
        # A slave-only clock is an ordinary clock, a role that alone asks for none of this.
        raise ValidationError({"slave_only" if clock.slave_only else "role": problems})


def check_attributes(clock: ClockNode) -> None:
    """Refuse a PTP attribute that ``profiles.ATTRIBUTE_VALUES`` does not allow (rule 3).

    An attribute that is still empty after filling passes. Returns None.
    """
    errors = {}
    for name, allowed in ATTRIBUTE_VALUES[clock.domain.profile, clock.role].items():
        value = getattr(clock, name)
        if value is None or value in allowed:
            continue
        params = {"profile": clock.domain.get_profile_display(), "role": clock.get_role_display()}
        if allowed:
            params["allowed"] = _describe(allowed, _HEX_DIGITS.get(name))
            text = _("Under the profile %(profile)s, the role %(role)s allows only: %(allowed)s.")
        else:
            text = _("Under the profile %(profile)s, this field has to be empty for the role %(role)s.")
        errors[name] = ValidationError(text, params=params)
    if errors:
        raise ValidationError(errors)


def check_performance_class(clock: ClockNode) -> None:
    """Refuse a performance class that the role does not have (rule 4). Returns None."""
    if not clock.performance_class:
        return
    allowed = PERFORMANCE_CLASSES.get(clock.role, ())
    if clock.performance_class in allowed:
        return
    params = {"role": clock.get_role_display(), "allowed": ", ".join(allowed)}
    if allowed:
        text = _("The role %(role)s allows only the performance classes %(allowed)s.")
    else:
        text = _("The role %(role)s has no performance class.")
    raise ValidationError({"performance_class": ValidationError(text, params=params)})


def check_primary_reference(clock: ClockNode) -> None:
    """Refuse a primary reference on a role that has none or on a slave-only clock (rule 5). Returns None."""
    if not clock.primary_reference:
        return
    if clock.slave_only:
        raise ValidationError({"primary_reference": _("A slave-only clock has no primary reference.")})
    if clock.role not in REFERENCE_ROLES:
        raise ValidationError(
            {
                "primary_reference": ValidationError(
                    _("The role %(role)s has no primary reference."), params={"role": clock.get_role_display()}
                )
            }
        )


def _describe(allowed: frozenset[int], hex_digits: int | None) -> str:
    """Return allowed values in ascending order, three or more consecutive ones as a range."""
    runs: list[list[int]] = []
    for value in sorted(allowed):
        if runs and value == runs[-1][-1] + 1:
            runs[-1].append(value)
        else:
            runs.append([value])

    def show(value: int) -> str:
        """Return one value in the notation of its field."""
        return str(value) if hex_digits is None else format_hex(value, hex_digits)

    parts: list[str] = []
    for run in runs:
        if len(run) > 2:
            parts.append(_("%(lowest)s to %(highest)s") % {"lowest": show(run[0]), "highest": show(run[-1])})
        else:
            parts.extend(show(value) for value in run)
    return ", ".join(parts)
