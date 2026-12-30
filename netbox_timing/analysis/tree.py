"""The timing tree of a domain with its budget results and warnings, for the page and the REST action."""

from collections.abc import Mapping
from dataclasses import dataclass

from users.models import User

from ..models import ClockNode, TimingDomain
from .budget import BudgetResult, domain_budgets
from .chain import SourcePlan
from .warnings import TimingWarning, domain_warnings


@dataclass(frozen=True)
class TreeNode:
    """One clock in the tree.

    Attributes:
        clock: the clock.
        budget: its budget result, or None when the domain has no budget.
        upstream_hidden: True when the clock stands at the top only because the user may not view
            the clock above it or the source that leads there.
        children: the clocks whose rank 1 upstream this clock is.

    """

    clock: ClockNode
    budget: BudgetResult | None
    upstream_hidden: bool
    children: tuple["TreeNode", ...]


@dataclass(frozen=True)
class DomainTree:
    """The timing tree of a domain as one user may see it.

    Attributes:
        domain: the domain.
        tree: the clocks at the top.
        warnings: the warnings the user may see.
        warnings_hidden: True when warnings were left out, because they name rows the user may not view.
        hidden_rows: True when the plan holds rows the user may not view.

    """

    domain: TimingDomain
    tree: tuple[TreeNode, ...]
    warnings: tuple[TimingWarning, ...]
    warnings_hidden: bool
    hidden_rows: bool


def _nodes(plan: SourcePlan, budgets: Mapping[int, BudgetResult]) -> tuple[TreeNode, ...]:
    """Return the nodes at the top, each with everything that stands under it, however deep the tree is."""
    top = plan.top_clocks()
    # Every clock stands after the one above it, so that the way back meets the children first.
    downwards = list(top)
    for clock in downwards:
        downwards.extend(plan.clocks_below(clock.pk))
    nodes: dict[int, TreeNode] = {}
    for clock in reversed(downwards):
        nodes[clock.pk] = TreeNode(
            clock=clock,
            budget=budgets.get(clock.pk),
            upstream_hidden=plan.upstream_hidden(clock.pk),
            children=tuple(nodes[child.pk] for child in plan.clocks_below(clock.pk)),
        )
    return tuple(nodes[clock.pk] for clock in top)


def domain_tree(domain: TimingDomain, user: User | None) -> DomainTree:
    """Return the timing tree of a domain with everything the user may view.

    Args:
        domain: the domain.
        user: who asks; None stands for the plan itself, without any view permission.

    """
    plan = SourcePlan.for_domain(domain, user)
    budgets = domain_budgets(domain, user, plan)
    report = domain_warnings(domain, user, plan, budgets)

    return DomainTree(
        domain=domain,
        tree=_nodes(plan, budgets),
        warnings=report.warnings,
        warnings_hidden=report.hidden,
        hidden_rows=plan.has_hidden_rows or report.hidden,
    )
