"""Rules 12 and 13: what an active clock needs, and what active clocks keep others from changing."""

from collections.abc import Collection
from copy import copy

from django.core.exceptions import ValidationError
from django.db.models import Model, Q, QuerySet
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from users.models import User
from utilities.exceptions import AbortRequest

from ..choices import ClockStatusChoices
from ..models import ClockNode, TimingDomain, TimingSource
from ..profiles import FREE_RUNNING_ROLES, REFERENCE_REQUIRED_ROLES, REQUIRED_WHEN_ACTIVE
from . import clock as clock_rules
from .base import stored


def validate_clock(clock: ClockNode) -> None:
    """Judge a clock that is about to be saved by rules 12 and 13."""
    check_active(clock)
    check_leaving_active(clock)


def validate_source(source: TimingSource) -> None:
    """Judge a source that is about to be saved by rule 12.

    The check applies when the source is, or was before the change, the rank 1 source of an
    active clock; the clock is judged as it will be after the save. A failure raises
    ``ValidationError``. Returns None.
    """
    if source.clock.status != ClockStatusChoices.ACTIVE:
        return
    if source.rank == 1:
        primary = source
    else:
        before = stored(source)
        if before is None or before.rank != 1:
            return
        primary = None
    if problems := active_problems(source.clock, primary):
        raise ValidationError([_("The clock of this source is active and has to stay supplied."), *problems])


def refuse_clock_on_save(clock: ClockNode) -> None:
    """Judge a clock again, behind the lock of its domain, by the rules that look at other rows.

    These are rules 12 and 13 and those checks of rule 2 that read the ports and the sources. A
    profile that changed since the clock was filled and validated refuses the clock too. A missing
    domain and a second clock of the device are left to the constraints of the database. A refusal
    raises ``AbortRequest``, which the pages and the REST API turn into a message. Returns None.
    """
    if clock.domain_id is None:
        return
    domain = TimingDomain.objects.filter(pk=clock.domain_id).first()
    if domain is None:
        raise AbortRequest(_("The timing domain of the clock no longer exists."))
    if domain.profile != clock.domain.profile:
        raise AbortRequest(_("The profile of the timing domain was changed at the same time. Please try again."))
    judged = copy(clock)
    judged.domain = domain
    try:
        clock_rules.check_frozen_fields(judged)
        clock_rules.check_role_change(judged)
        validate_clock(judged)
    except ValidationError as error:
        raise AbortRequest(" ".join(error.messages)) from error


def refuse_unsupplied_clock(source: TimingSource) -> None:
    """Judge the clock of a source that has just been stored by rule 12, behind the lock of the domain.

    What is stored counts, not the single change. So a transaction that exchanges ranks passes when
    it stores the new rank 1 source before it moves the old one down. A refusal raises
    ``AbortRequest``, which undoes the save. Returns None.
    """
    clock = ClockNode.objects.get(pk=source.clock_id)
    if clock.status != ClockStatusChoices.ACTIVE:
        return
    if problems := active_problems(clock, rank1_source(clock)):
        raise AbortRequest(" ".join([_("The clock of this source is active and has to stay supplied."), *problems]))


def check_active(clock: ClockNode) -> None:
    """Refuse an active clock for which ``active_problems`` gives a reason (rule 12). Returns None."""
    if clock.status != ClockStatusChoices.ACTIVE:
        return
    if problems := active_problems(clock, rank1_source(clock)):
        raise ValidationError(problems)


def check_leaving_active(clock: ClockNode) -> None:
    """Refuse that a clock leaves the active status while ``dependent_clocks`` are left (rule 13). Returns None."""
    if clock.status == ClockStatusChoices.ACTIVE:
        return
    before = stored(clock)
    if before is None or before.status != ClockStatusChoices.ACTIVE:
        return
    # The dependent clocks are counted and not named, because the user may not be allowed to view them.
    if count := dependent_clocks(clock).count():
        raise ValidationError(
            ngettext(
                "The clock cannot leave the active status, because it is the rank 1 upstream of %(count)d "
                "active clock without a primary reference.",
                "The clock cannot leave the active status, because it is the rank 1 upstream of %(count)d "
                "active clocks without a primary reference.",
                count,
            )
            % {"count": count}
        )


def rank1_source(clock: ClockNode) -> TimingSource | None:
    """Return the stored rank 1 source of a clock, or None."""
    if clock.pk is None:
        return None
    return clock.sources.filter(rank=1).order_by("pk").select_related("upstream__clock").first()


def active_problems(
    clock: ClockNode,
    primary: TimingSource | None,
    also_active: Collection[int] = (),
    user: User | None = None,
) -> list[str]:
    """Return every reason why a clock cannot be active (rule 12); an empty list means that it can.

    Args:
        clock: the clock with the values to be judged; its own status is not looked at.
        primary: the source that is to have rank 1, normally ``rank1_source(clock)``. Make primary
            passes the chosen source, so that the end result is judged.
        also_active: IDs of clocks that count as active whatever their stored status is. Activate
            passes the chosen clocks that can be activated.
        user: who reads the reasons. No reason names another row, so none has to be hidden from this user.

    """
    role = clock.get_role_display()
    problems = []
    if not clock.primary_reference and clock.role not in FREE_RUNNING_ROLES:
        if clock.role in REFERENCE_REQUIRED_ROLES:
            problems.append(_("An active %(role)s needs a primary reference.") % {"role": role})
        elif primary is None:
            problems.append(_("An active clock needs a primary reference or a rank 1 source."))
        elif not _counts_as_active(primary.upstream.clock, also_active):
            problems.append(_("The upstream clock of the rank 1 source is not active."))
    for name in REQUIRED_WHEN_ACTIVE.get(clock.role, ()):
        if getattr(clock, name) is None:
            label = ClockNode._meta.get_field(name).verbose_name
            problems.append(_("An active %(role)s needs a value for %(field)s.") % {"role": role, "field": label})
    return problems


def _counts_as_active(clock: ClockNode, also_active: Collection[int]) -> bool:
    """Return True when a clock is active or is to be judged as if it were."""
    return clock.status == ClockStatusChoices.ACTIVE or clock.pk in also_active


def dependent_clocks(clock: ClockNode) -> QuerySet[ClockNode]:
    """Return the active clocks without a reference whose rank 1 upstream is this clock (rule 13)."""
    return ClockNode.objects.filter(
        _without_reference(),
        status=ClockStatusChoices.ACTIVE,
        sources__rank=1,
        sources__upstream__clock=clock,
    )


def _without_reference(prefix: str = "") -> Q:
    """Return the condition that a clock, found under this field path, has no primary reference."""
    return Q(**{f"{prefix}primary_reference__isnull": True}) | Q(**{f"{prefix}primary_reference": ""})


def refuse_source_deletion(source: TimingSource, origin: Model | QuerySet | None) -> None:
    """Refuse to delete the rank 1 source of an active clock without a reference (rule 13).

    Args:
        source: the source that is about to be deleted.
        origin: what the deletion started from, as ``pre_delete`` reports it. The source passes when
            its own clock is being deleted.

    A refusal raises ``AbortRequest``. Returns None.

    """
    if _is_own_clock(source, origin):
        return
    protected = TimingSource.objects.filter(
        _without_reference("clock__"), pk=source.pk, rank=1, clock__status=ClockStatusChoices.ACTIVE
    )
    if protected.exists():
        # NetBox shows this text as HTML and to users who may not view the clock, so it names no row.
        raise AbortRequest(
            _(
                "The rank 1 source of an active clock without a primary reference cannot be deleted, and neither can "
                "its receiving port. Make another source primary or take the clock out of the active status first."
            )
        )


def _is_own_clock(source: TimingSource, origin: Model | QuerySet | None) -> bool:
    """Return True when a deletion that started from this origin deletes the clock of the source."""
    if isinstance(origin, ClockNode):
        return origin.pk == source.clock_id
    if isinstance(origin, QuerySet) and origin.model is ClockNode:
        return origin.filter(pk=source.clock_id).exists()
    return False
