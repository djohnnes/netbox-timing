"""The time-error budget of G.8271.1 Appendix V, a planning figure for normal operation.

The sum adds limits and not measured values. Holdover and rearrangements are not part of it.
"""

from dataclasses import dataclass

from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext
from users.models import User

from ..choices import BudgetStateChoices, ClockStatusChoices, PerformanceClassChoices, RoleChoices
from ..models import ClockNode, TimingDomain
from ..profiles import BUDGET_PROFILES, CLASS_LIMITS_NS, REFERENCE_ACCURACY_NS
from .chain import PrimaryChain, SourcePlan
from .wording import PlanText

HIDDEN_REASON = gettext_lazy("Part of the chain is not visible to you")
# What every page that shows a budget says about it.
PLANNING_NOTE = gettext_lazy(
    "The time-error budget adds limits and not measured values, so it is a planning figure for normal operation. "
    "Holdover and rearrangements are not part of it."
)


@dataclass(frozen=True)
class BudgetResult:
    """The budget of one clock.

    Attributes:
        state: a value of ``BudgetStateChoices``.
        sum_ns: the sum of the limits on the primary chain; None when the clock is not judged.
        remaining_ns: what is left of the allowed sum, negative when it is exceeded; None when the
            clock is not judged.
        missing_links: how many links of the chain have an unknown time error, which counts as 0.
        reasons: every reason why the clock is not judged; empty when it is.

    """

    state: str
    sum_ns: int | None = None
    remaining_ns: int | None = None
    missing_links: int = 0
    reasons: tuple[str, ...] = ()

    @property
    def rests_on_hidden(self) -> bool:
        """Return True when the clock is not judged because its chain holds a row the user may not view."""
        return self.reasons == (str(HIDDEN_REASON),)

    @property
    def over_by_ns(self) -> int | None:
        """Return by how much the allowed sum is exceeded, or None when it is not exceeded or not judged."""
        if self.remaining_ns is None or self.remaining_ns >= 0:
            return None
        return -self.remaining_ns

    @property
    def color(self) -> str | None:
        """Return the colour that marks the state.

        With a link of unknown error the real sum can be larger. A clock within its budget is then
        marked neither with the good colour nor with the bad one.
        """
        if self.state == BudgetStateChoices.WITHIN and self.missing_links:
            return "yellow"
        return BudgetStateChoices.colors.get(self.state)

    @property
    def text(self) -> str:
        """Return the result in words: the state with sum and remainder, or the reasons."""
        if self.state == BudgetStateChoices.NOT_JUDGED:
            return _("Not judged: %(reasons)s") % {"reasons": ". ".join(str(reason) for reason in self.reasons)}
        if self.over_by_ns is not None:
            text = _("Over budget: sum %(sum)d ns, over by %(over)d ns") % {"sum": self.sum_ns, "over": self.over_by_ns}
        else:
            text = _("Within budget: sum %(sum)d ns, %(remaining)d ns remaining") % {
                "sum": self.sum_ns,
                "remaining": self.remaining_ns,
            }
        return f"{text}; {self.missing_text}" if self.missing_links else text

    @property
    def missing_text(self) -> str:
        """Return in words how many links are missing from the sum, or an empty text when none is."""
        if not self.missing_links:
            return ""
        return ngettext(
            "the time error of %(count)d link is not known and missing from the sum",
            "the time errors of %(count)d links are not known and missing from the sum",
            self.missing_links,
        ) % {"count": self.missing_links}


def has_budget(domain: TimingDomain) -> bool:
    """Return True when the clocks of the domain have a budget: G.8275.1 with both limits set."""
    return (
        domain.profile in BUDGET_PROFILES
        and domain.network_limit_ns is not None
        and domain.dynamic_allowance_ns is not None
    )


def no_budget_reason(domain: TimingDomain) -> str:
    """Return why the clocks of a domain have no budget, or an empty text when they have one."""
    if has_budget(domain):
        return ""
    if domain.profile not in BUDGET_PROFILES:
        return _("No budget under the profile %(profile)s") % {"profile": domain.get_profile_display()}
    return _("No budget, because the domain does not have both limits")


def _adds_limit(clock: ClockNode) -> bool:
    """Return True when the clock adds the limit of its class; a T-GM is part of its reference."""
    return clock.role != RoleChoices.T_GM


def _reasons(chain: PrimaryChain) -> tuple[str, ...]:
    """Return every reason why the first clock of a chain is not judged, whoever may see it."""
    reasons = []
    if chain.clocks[0].status == ClockStatusChoices.DECOMMISSIONING:
        reasons.append(PlanText.fill(_("%(clock)s is being decommissioned"), clock=chain.clocks[0]))
    for clock in chain.clocks:
        if not _adds_limit(clock) or clock.performance_class in CLASS_LIMITS_NS:
            continue
        if clock.performance_class == PerformanceClassChoices.CLASS_D:
            reasons.append(
                PlanText.fill(
                    _("%(clock)s has performance class D, whose constant time error is not specified"), clock=clock
                )
            )
        else:
            reasons.append(PlanText.fill(_("%(clock)s has no performance class"), clock=clock))
    if chain.reference is None:
        reasons.append(PlanText.fill(_("The chain ends at %(clock)s, which has no primary reference"), clock=chain.end))
    elif chain.reference not in REFERENCE_ACCURACY_NS:
        reasons.append(
            PlanText.fill(
                _("The accuracy of the reference %(reference)s of %(clock)s is not specified"),
                reference=chain.end.get_primary_reference_display(),
                clock=chain.end,
            )
        )
    return tuple(reasons)


def judge_chain(domain: TimingDomain, chain: PrimaryChain) -> BudgetResult:
    """Return the budget of the first clock of a chain, computed over all rows whoever asks.

    The domain has a budget. The caller has to look at ``PrimaryChain.hidden`` before it shows the result.
    """
    reasons = _reasons(chain)
    if reasons:
        return BudgetResult(state=BudgetStateChoices.NOT_JUDGED, reasons=reasons)
    links = [source.link_time_error_ns for source in chain.sources]
    total = (
        REFERENCE_ACCURACY_NS[chain.end.primary_reference]
        + sum(CLASS_LIMITS_NS[clock.performance_class] for clock in chain.clocks if _adds_limit(clock))
        + sum(link for link in links if link is not None)
    )
    remaining = domain.network_limit_ns - domain.dynamic_allowance_ns - total
    return BudgetResult(
        state=BudgetStateChoices.WITHIN if remaining >= 0 else BudgetStateChoices.OVER,
        sum_ns=total,
        remaining_ns=remaining,
        missing_links=links.count(None),
    )


def domain_budgets(domain: TimingDomain, user: User | None, plan: SourcePlan | None = None) -> dict[int, BudgetResult]:
    """Return the budget of every clock of a domain that the user may view, by clock ID.

    Args:
        domain: the domain to be judged.
        user: who asks; None stands for the plan itself, without any view permission.
        plan: its source plan, read for the same user, when the caller has it already.

    A domain without a budget gives an empty dictionary. A decommissioning clock has the state
    "not judged", and so has a clock whose chain holds a row the user may not view (``PrimaryChain.hidden``):
    its only reason is ``HIDDEN_REASON``, and it has no figures.

    """
    if not has_budget(domain):
        return {}
    plan = plan or SourcePlan.for_domain(domain, user)
    results = {}
    for pk, clock in plan.clocks.items():
        if not plan.is_visible(clock):
            continue
        chain = plan.primary_chain(pk)
        if chain.hidden:
            results[pk] = BudgetResult(state=BudgetStateChoices.NOT_JUDGED, reasons=(str(HIDDEN_REASON),))
        else:
            results[pk] = judge_chain(domain, chain)
    return results
