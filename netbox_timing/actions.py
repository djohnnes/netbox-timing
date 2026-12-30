"""The two actions that change a plan: Activate and Make primary. The pages and the REST API share them."""

from collections.abc import Callable, Collection, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from core.signals import clear_events
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from users.models import User
from utilities.exceptions import AbortRequest

from .analysis.chain import SourcePlan
from .choices import ClockStatusChoices
from .collisions import refuse_collision
from .locking import plan_transaction
from .models import ClockNode, TimingDomain, TimingSource
from .reading import named_clocks
from .rules.active import active_problems
from .rules.source import loop_problem


@dataclass(frozen=True)
class ActionFailure:
    """One row that stands in the way of an action.

    Attributes:
        id: the ID of the row, as it was asked for.
        display: the display text of the row, or an empty text for an ID that is unknown or that the
            user may not view.
        reason: why the action is refused for this row; several reasons follow each other in one
            text. It never names a row the user may not view.

    """

    id: int
    display: str
    reason: str

    def as_dict(self) -> dict[str, Any]:
        """Return the failure as the REST API writes it."""
        return {"id": self.id, "display": self.display, "reason": self.reason}


class ActionRefused(Exception):
    """An action was refused and nothing was changed.

    Attributes:
        detail: why, in one sentence.
        failures: the rows that stand in the way.

    """

    def __init__(self, detail: str, failures: Collection[ActionFailure] = ()) -> None:
        """Keep the sentence and the rows."""
        super().__init__(detail)
        self.detail = detail
        self.failures = tuple(failures)

    def as_dict(self) -> dict[str, Any]:
        """Return the body of the REST answer, which has status 400."""
        return {"detail": self.detail, "failures": [failure.as_dict() for failure in self.failures]}


def viewable[RowT: (ClockNode, TimingSource)](rows: Collection[RowT], user: User) -> list[RowT]:
    """Return those of the rows of one model that the user may view, in the same order.

    Make primary may change a source that the user can change but not view; an answer leaves it out.
    """
    if not rows:
        return []
    model = type(next(iter(rows)))
    allowed = set(
        model.objects.restrict(user, "view")
        .filter(pk__in=[row.pk for row in rows])
        .order_by()
        .values_list("pk", flat=True)
    )
    return [row for row in rows if row.pk in allowed]


def activation_failures(domain: TimingDomain, user: User, clock_ids: Collection[int]) -> list[ActionFailure]:
    """Return every clock of a selection that cannot be activated, with its reasons.

    The other clocks of the selection count as active as far as they can be activated themselves.
    An ID that is not a planned clock of the domain, or that the user may not view, is a failure
    too. Nothing is changed.
    """
    return _failures(SourcePlan.for_domain(domain, user), user, clock_ids)


def activate(domain: TimingDomain, user: User, clocks: Collection[int] | None = None) -> list[ClockNode]:
    """Set chosen planned clocks of a domain to active, upstream clocks first, in one transaction.

    Args:
        domain: the domain.
        user: who asks; needs the view and the change permission on every chosen clock.
        clocks: IDs of the chosen clocks; None chooses all planned clocks of the domain, also those
            the user may not view.

    Returns the activated clocks in the order in which they were stored. An empty selection, a
    given ID that is not a planned clock of the domain or that the user may not view, and a clock
    that fails rule 12 raise ``ActionRefused``. A missing permission raises ``PermissionDenied``, and
    so does a hidden clock among all planned clocks; the message names no hidden row. Then nothing
    is changed.

    """
    _require(user, ClockNode, "view", "change")
    with _all_or_nothing(domain):
        plan = SourcePlan.for_domain(domain, user)
        chosen = [pk for pk in plan.clocks if _is_planned(plan, pk)] if clocks is None else list(dict.fromkeys(clocks))
        if not chosen:
            raise ActionRefused(
                _("The domain has no planned clocks.") if clocks is None else _("No clock has been chosen.")
            )
        # A given ID that is hidden is a failure like an unknown one; a hidden clock among all is a missing permission.
        judged = {pk for pk in chosen if clocks is None or _is_choosable(plan, pk)}
        denied = _("You do not have the permission to view and change every chosen clock.")
        if any(not plan.is_visible(plan.clocks[pk]) for pk in judged):
            raise PermissionDenied(denied)
        _require_change_of(ClockNode, judged, user, denied)
        if failures := _failures(plan, user, chosen):
            raise _activation_refused(failures)
        rows = [plan.clocks[pk] for pk in plan.upstream_first(chosen)]
        for row in rows:
            row.snapshot()
            row.status = ClockStatusChoices.ACTIVE
        # The rules have been judged above. A validator that the administrator has set for clocks is judged here.
        if failures := _write(rows, _validate_and_save):
            raise _activation_refused(failures)
        _require_change_of(ClockNode, judged, user, denied)
    return rows


def make_primary(source: TimingSource, user: User) -> list[TimingSource]:
    """Move a source to rank 1 and add one to every lower rank of its clock, in one transaction.

    Args:
        source: the source.
        user: who asks; needs the change permission on every source whose rank changes. Names of
            rows the user may not view stand in no message.

    Returns the changed sources ordered by their new rank; a source that has rank 1 already changes
    nothing. A result that breaks rule 10 or 12 raises ``ActionRefused``; a missing permission raises
    ``PermissionDenied``. Then nothing is changed.

    """
    _require(user, TimingSource, "change")
    with _all_or_nothing(source):
        sources = {
            row.pk: row
            for row in TimingSource.objects.filter(clock=source.clock_id).prefetch_related(
                "clock__domain", "clock__device__device_type__manufacturer", "port__interface", "upstream__clock"
            )
        }
        chosen = sources.get(source.pk)
        if chosen is None:
            raise ActionRefused(_("The source no longer exists."))
        if chosen.rank == 1:
            return []
        rows = [row for row in sources.values() if row.rank <= chosen.rank]
        denied = _("You do not have the permission to change every source whose rank would change.")
        _require_change_of(TimingSource, sources.keys() & {row.pk for row in rows}, user, denied)
        # The failures name a source by its present rank, and never one that the user may not view.
        names = {row.pk: str(row) for row in viewable(rows, user)}
        display = str(chosen)
        for row in rows:
            row.snapshot()
            row.rank = 1 if row is chosen else row.rank + 1
        rows.sort(key=lambda row: row.rank)
        if problems := _primary_problems(chosen):
            raise _make_primary_refused([ActionFailure(chosen.pk, display, " ".join(problems))])
        # A rank is judged when all are stored, because on the way two sources can have the same one.
        if failures := _write(rows, TimingSource.save) or _write(rows, TimingSource.full_clean):
            raise _make_primary_refused(
                [
                    ActionFailure(failure.id, names[failure.id], failure.reason)
                    if failure.id in names
                    else ActionFailure(chosen.pk, display, failure.reason)
                    for failure in failures
                ]
            )
        _require_change_of(TimingSource, [row.pk for row in rows], user, denied)
    return rows


@contextmanager
def _all_or_nothing(row: TimingDomain | TimingSource) -> Iterator[None]:
    """Run an action in one transaction that locks the domain of a row before anything else.

    Whatever the action judges has to be read inside the block. When the lock is refused, or a row
    collides with one that was stored at the same moment, so is the action. When the action fails,
    events queued for webhooks and scripts are dropped too.
    """
    try:
        with refuse_collision(), plan_transaction(row):
            yield
    except AbortRequest as error:
        clear_events.send(sender=None)
        raise ActionRefused(str(error.message)) from error
    except Exception:
        clear_events.send(sender=None)
        raise


def _is_planned(plan: SourcePlan, clock_id: int) -> bool:
    """Return True when the ID is that of a planned clock of the plan's domain."""
    return clock_id in plan.clocks and plan.clocks[clock_id].status == ClockStatusChoices.PLANNED


def _is_choosable(plan: SourcePlan, clock_id: int) -> bool:
    """Return True when the ID is that of a planned clock of the domain that the user of the plan may view."""
    return _is_planned(plan, clock_id) and plan.is_visible(plan.clocks[clock_id])


def _failures(plan: SourcePlan, user: User, clock_ids: Collection[int]) -> list[ActionFailure]:
    """Return the failures of a selection in the order in which its clocks were chosen."""
    chosen = list(dict.fromkeys(clock_ids))
    failures: dict[int, ActionFailure] = {}
    accepted: set[int] = set()
    # An upstream clock is judged before the clocks that depend on it.
    for pk in plan.upstream_first(pk for pk in chosen if _is_choosable(plan, pk)):
        clock = plan.clocks[pk]
        if problems := active_problems(clock, plan.primary_source(pk), accepted, user):
            failures[pk] = ActionFailure(pk, str(clock), " ".join(problems))
        else:
            accepted.add(pk)
    if others := [pk for pk in chosen if pk not in accepted and pk not in failures]:
        named = named_clocks(ClockNode.objects.restrict(user, "view").filter(pk__in=others))
        names = {clock.pk: str(clock) for clock in named}
        reason = _("This is not a planned clock of the domain.")
        failures |= {pk: ActionFailure(pk, names.get(pk, ""), reason) for pk in others}
    return [failures[pk] for pk in chosen if pk in failures]


def _primary_problems(source: TimingSource) -> list[str]:
    """Return why a source cannot have rank 1 (rules 10 and 12); its new rank is set but not stored."""
    problems = []
    if loop := loop_problem(source):
        problems.append(loop)
    if source.clock.status == ClockStatusChoices.ACTIVE:
        problems += active_problems(source.clock, source)
    return problems


def _validate_and_save(row: ClockNode) -> None:
    """Judge a clock like any other way of writing it does, and store it."""
    row.full_clean()
    row.save()


def _write[RowT: (ClockNode, TimingSource)](rows: Iterable[RowT], step: Callable[[RowT], None]) -> list[ActionFailure]:
    """Take a step with one row after the other and return the rows for which it was refused."""
    failures = []
    for row in rows:
        try:
            step(row)
        except ValidationError as error:
            failures.append(ActionFailure(row.pk, str(row), " ".join(error.messages)))
        except AbortRequest as error:
            failures.append(ActionFailure(row.pk, str(row), str(error.message)))
    return failures


def _require(user: User, model: type[ClockNode] | type[TimingSource], *actions: str) -> None:
    """Refuse a user who has one of these permissions on no row of the model at all."""
    options = model._meta
    if not user.has_perms([f"{options.app_label}.{action}_{options.model_name}" for action in actions]):
        raise PermissionDenied(
            _("You do not have the permission to change %(rows)s.") % {"rows": options.verbose_name_plural}
        )


def _require_change_of(
    model: type[ClockNode] | type[TimingSource], ids: Collection[int], user: User, message: str
) -> None:
    """Refuse a user who may not change every one of these rows as the database holds them now.

    It is asked before and after a change, as NetBox does: a permission can be limited to rows with
    certain values, and the changed row has to satisfy it too.
    """
    if model.objects.restrict(user, "change").filter(pk__in=ids).count() != len(ids):
        raise PermissionDenied(message)


def _activation_refused(failures: Collection[ActionFailure]) -> ActionRefused:
    """Return the refusal of Activate for these clocks."""
    detail = ngettext(
        "No clock has been activated, because one of the chosen clocks cannot be activated.",
        "No clock has been activated, because %(count)d of the chosen clocks cannot be activated.",
        len(failures),
    )
    return ActionRefused(detail % {"count": len(failures)}, failures)


def _make_primary_refused(failures: Collection[ActionFailure]) -> ActionRefused:
    """Return the refusal of Make primary for these sources."""
    return ActionRefused(_("No rank has been changed, because the source cannot be made primary."), failures)
