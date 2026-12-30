"""Rule 1: the values of a timing domain."""

from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils.translation import gettext as _
from utilities.exceptions import AbortRequest

from ..choices import DelayMechanismChoices, TransportChoices
from ..models import TimingDomain, TimingPort
from ..profiles import BUDGET_PROFILES, PROFILES
from .base import stored


def validate(domain: TimingDomain) -> None:
    """Run every check of a timing domain; the first that fails raises ``ValidationError``."""
    check_profile_values(domain)
    check_frozen_fields(domain)
    check_budget_limits(domain)
    check_synce_option(domain)


def refuse_on_save(domain: TimingDomain) -> None:
    """Judge again, behind the lock, the values that clocks and ports freeze; a refusal raises ``AbortRequest``."""
    try:
        check_frozen_fields(domain)
        check_synce_option(domain)
    except ValidationError as error:
        raise AbortRequest(" ".join(error.messages)) from error


def check_profile_values(domain: TimingDomain) -> None:
    """Refuse a domain number, transport or delay mechanism the profile does not allow. Returns None."""
    rules = PROFILES.get(domain.profile)
    if rules is None:
        return
    profile = domain.get_profile_display()
    errors = {}
    if rules.domain_numbers is not None:
        lowest, highest = rules.domain_numbers
        if domain.domain_number not in range(lowest, highest + 1):
            errors["domain_number"] = ValidationError(
                _("The profile %(profile)s allows the domain numbers %(lowest)s to %(highest)s."),
                params={"profile": profile, "lowest": lowest, "highest": highest},
            )
    if rules.transports is not None and domain.transport not in rules.transports:
        errors["transport"] = ValidationError(
            _("The profile %(profile)s allows only this transport: %(allowed)s."),
            params={"profile": profile, "allowed": _labels(TransportChoices, rules.transports)},
        )
    if rules.delay_mechanisms is not None and domain.delay_mechanism not in rules.delay_mechanisms:
        errors["delay_mechanism"] = ValidationError(
            _("The profile %(profile)s allows only this delay mechanism: %(allowed)s."),
            params={"profile": profile, "allowed": _labels(DelayMechanismChoices, rules.delay_mechanisms)},
        )
    if errors:
        raise ValidationError(errors)


def check_frozen_fields(domain: TimingDomain) -> None:
    """Refuse a changed profile, transport or delay mechanism while the domain has clocks. Returns None."""
    before = stored(domain)
    if before is None:
        return
    messages = {
        "profile": _("The profile cannot change while the domain has clocks."),
        "transport": _("The transport cannot change while the domain has clocks."),
        "delay_mechanism": _("The delay mechanism cannot change while the domain has clocks."),
    }
    errors = {name: text for name, text in messages.items() if getattr(domain, name) != getattr(before, name)}
    if errors and before.clocks.exists():
        raise ValidationError(errors)


def check_budget_limits(domain: TimingDomain) -> None:
    """Refuse budget limits outside G.8275.1, one without the other, or an allowance not below the limit.

    Returns None.
    """
    limits = {"network_limit_ns": domain.network_limit_ns, "dynamic_allowance_ns": domain.dynamic_allowance_ns}
    given = [name for name, value in limits.items() if value is not None]
    if not given:
        return
    if domain.profile not in BUDGET_PROFILES:
        raise ValidationError(
            {
                name: ValidationError(
                    _("The profile %(profile)s has no time-error budget, so this field has to be empty."),
                    params={"profile": domain.get_profile_display()},
                )
                for name in given
            }
        )
    if len(given) < len(limits):
        missing = next(name for name in limits if name not in given)
        raise ValidationError({missing: _("The network limit and the dynamic allowance are set together.")})
    limit, allowance = domain.network_limit_ns, domain.dynamic_allowance_ns
    # A value that is no number is reported by its own field.
    if isinstance(limit, int) and isinstance(allowance, int) and allowance >= limit:
        raise ValidationError(
            {"dynamic_allowance_ns": _("The dynamic allowance has to be smaller than the network limit.")}
        )


def check_synce_option(domain: TimingDomain) -> None:
    """Refuse a changed SyncE option while a port of the domain has a quality level. Returns None."""
    before = stored(domain)
    if before is None or (domain.synce_option or None) == (before.synce_option or None):
        return
    # Compared with an empty text, neither NULL nor an empty text is greater.
    with_level = Q(synce_ql_out__gt="") | Q(synce_ql_in_expected__gt="")
    if TimingPort.objects.filter(with_level, clock__domain=before).exists():
        raise ValidationError(
            {"synce_option": _("The SyncE option cannot change while a port of the domain has a quality level.")}
        )


def _labels(choices: type[TransportChoices] | type[DelayMechanismChoices], values: tuple[str, ...]) -> str:
    """Return the names under which the values are shown, separated by commas."""
    names = dict(choices)
    return ", ".join(str(names[value]) for value in values)
