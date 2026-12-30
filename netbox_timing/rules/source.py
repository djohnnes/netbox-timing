"""Rules 9 and 10, and rule 11 for sources: the two ports of a source, and no loop at rank 1.

Every check of a role reads the clock from ``source.clock`` or ``source.upstream.clock``, so a caller
can judge a stored source against a clock whose changes are not stored yet. An error belongs to the
field of the source it is about.
"""

from copy import copy

from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from utilities.exceptions import AbortRequest

from ..analysis.chain import closes_loop
from ..models import ClockNode, TimingPort, TimingSource
from ..profiles import SLAVE_ROLES, SOURCELESS_ROLES
from .base import stored

# Also the answer when the database refuses the second of two that are stored at the same moment.
DUPLICATE_RANK = gettext_lazy("Another source of the clock already has rank %(rank)s.")


def validate(source: TimingSource) -> None:
    """Run every check of a source except rule 12; the first that fails raises ``ValidationError``."""
    check_frozen_clock(source)
    check_unique_rank(source)
    check_clock(source)
    check_receiving_port(source)
    check_upstream(source)
    check_loop(source)


def check_frozen_clock(source: TimingSource) -> None:
    """Refuse a changed clock (rule 11). Returns None."""
    before = stored(source)
    if before is not None and before.clock_id != source.clock_id:
        raise ValidationError({"clock": _("The clock of a source cannot change.")})


def check_unique_rank(source: TimingSource) -> None:
    """Refuse a rank that another source of the clock has, by a query of its own. Returns None."""
    others = TimingSource.objects.filter(clock_id=source.clock_id, rank=source.rank).exclude(pk=source.pk)
    if others.exists():
        raise ValidationError({"rank": str(DUPLICATE_RANK) % {"rank": source.rank}})


def check_clock(source: TimingSource) -> None:
    """Refuse a source of a clock whose role has no sources (rule 9). Returns None."""
    if source.clock.role in SOURCELESS_ROLES:
        role = source.clock.get_role_display()
        raise ValidationError({"clock": _("A clock with the role %(role)s has no sources.") % {"role": role}})


def check_receiving_port(source: TimingSource) -> None:
    """Refuse a receiving port of another clock, or one that is master only (rule 9). Returns None."""
    if source.port.clock_id != source.clock_id:
        raise ValidationError({"port": _("The receiving port has to belong to the clock of the source.")})
    if source.port.master_only:
        raise ValidationError({"port": _("A port that is master only cannot receive time.")})


def check_upstream(source: TimingSource) -> None:
    """Refuse an upstream port of the clock itself, of another domain or of a slave clock (rule 9). Returns None."""
    if source.upstream.clock_id == source.clock_id:
        raise ValidationError({"upstream": _("The upstream port has to belong to another clock.")})
    upstream = source.upstream.clock
    if upstream.domain_id != source.clock.domain_id:
        raise ValidationError({"upstream": _("The upstream port has to belong to a clock of the same domain.")})
    if upstream.slave_only:
        raise ValidationError({"upstream": _("A slave-only clock cannot be an upstream.")})
    if upstream.role in SLAVE_ROLES:
        role = upstream.get_role_display()
        raise ValidationError({"upstream": _("A clock with the role %(role)s cannot be an upstream.") % {"role": role}})


def loop_problem(source: TimingSource) -> str | None:
    """Return why a source would close a loop of rank 1 sources, or None; the message names no other clock.

    ``closes_loop`` follows the stored sources and gives the answer.
    """
    if source.rank != 1 or not closes_loop(source.clock_id, source.upstream.clock_id):
        return None
    return _("This source would close a loop: the rank 1 sources of the upstream clock lead back to the clock itself.")


def check_loop(source: TimingSource) -> None:
    """Refuse a rank 1 source that leads back to its own clock (rule 10).

    The answer comes from ``closes_loop``. Returns None.
    """
    if problem := loop_problem(source):
        raise ValidationError({"upstream": problem})


def refuse_loop_on_save(source: TimingSource) -> None:
    """Judge rules 9 and 10 again behind the lock of the domain; a loop or an unfit port raises ``AbortRequest``.

    The clock and both ports are read again, because they can have changed since ``validate``. The
    rank is left to the constraint of the database, because Make primary passes through equal
    ranks. The pages and the REST API turn the exception into a message. Returns None.
    """
    clock = ClockNode.objects.filter(pk=source.clock_id).order_by("pk").first()
    ports = TimingPort.objects.order_by().select_related("clock").in_bulk({source.port_id, source.upstream_id})
    if clock is None or source.port_id not in ports or source.upstream_id not in ports:
        raise AbortRequest(_("The clock or a port of the source no longer exists."))
    judged = copy(source)
    judged.clock, judged.port, judged.upstream = clock, ports[source.port_id], ports[source.upstream_id]
    try:
        check_clock(judged)
        check_receiving_port(judged)
        check_upstream(judged)
        check_loop(judged)
    except ValidationError as error:
        raise AbortRequest(" ".join(error.messages)) from error
