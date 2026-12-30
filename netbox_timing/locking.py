"""One write lock per timing domain, for the rules that compare several rows of a plan.

Such a rule reads other rows, and two transactions do not see each other's rows before they end. So
whoever writes a clock, a port or a source first locks the row of its domain and then judges the
rule again. All writers take the locks in the same order, the domain before any row of its plan;
then no two of them can wait for each other inside a domain.

One way remains in which rows are locked before the domain: NetBox writes the custom field data of
all rows of a model in one statement, in any order, when a field is added or removed. If the database
has to end a transaction of the plugin because of that, ``refuse_deadlock`` turns it into a message.

The receivers at the end of this module do that for every deletion, also a cascading one. They are
connected when the models are loaded, so they run before the receivers that judge a deletion.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from django.db import OperationalError, transaction
from django.db.models import Model, QuerySet
from django.db.models.signals import pre_delete
from django.utils.translation import gettext as _
from psycopg.errors import DeadlockDetected
from utilities.exceptions import AbortRequest

# Where each model finds the ID of its domain.
_DOMAIN_PATHS = {
    "timingdomain": "pk",
    "clocknode": "domain_id",
    "timingport": "clock__domain_id",
    "timingsource": "clock__domain_id",
}


def _stored_domains(rows: QuerySet) -> set[int]:
    """Return the IDs of the domains to which the rows of a queryset belong now."""
    path = _DOMAIN_PATHS[rows.model._meta.model_name or ""]
    return set(rows.order_by().values_list(path, flat=True))


def _domains_of(row: Model) -> set[int]:
    """Return the IDs of the domains a row belongs to: the one it is stored in and the one it is to go to."""
    from .models import ClockNode, TimingDomain

    found = _stored_domains(type(row)._base_manager.filter(pk=row.pk)) if row.pk is not None else set()
    if isinstance(row, ClockNode):
        found.add(row.domain_id)
    elif not isinstance(row, TimingDomain):
        found |= _stored_domains(ClockNode.objects.filter(pk=row.clock_id))
    return found


@contextmanager
def refuse_deadlock() -> Iterator[None]:
    """Raise ``AbortRequest`` when the database ends the transaction because two of them wait for each other."""
    try:
        yield
    except OperationalError as error:
        if not isinstance(error.__cause__, DeadlockDetected):
            raise
        raise AbortRequest(_("Another change of the same rows is being stored. Please try again.")) from error


def _lock(read_domains: Callable[[], set[int]]) -> None:
    """Lock the domains a function returns, and refuse when it returns another one afterwards."""
    from .models import TimingDomain

    wanted = read_domains()
    # The weaker of the two write locks excludes itself and leaves alone who only refers to the domain.
    domains = TimingDomain.objects.select_for_update(no_key=True).filter(pk__in=wanted).order_by("pk")
    with refuse_deadlock():
        list(domains.values_list("pk"))
    if not read_domains() <= wanted:
        raise AbortRequest(_("The row was moved to another timing domain at the same time. Please try again."))


def lock_plan(row: Model) -> None:
    """Lock the domain of a domain, clock, port or source until the transaction ends.

    Saving and deleting a clock, a port or a source call it themselves. An action that changes
    several rows calls it once, inside its transaction and before the transaction writes or locks
    a row of the plan; what was read before has to be read again. A row that moves to another
    domain locks both.

    Only transactions that write to several domains in different orders can still block each
    other; the database ends one of them, which raises ``AbortRequest``, as does a row that was
    moved meanwhile.
    """
    _lock(lambda: _domains_of(row))


def lock_plans_of(rows: QuerySet) -> None:
    """Lock the domains of all rows of a queryset at once, as ``lock_plan`` does for one row."""
    _lock(lambda: _stored_domains(rows))


@contextmanager
def plan_transaction(row: Model) -> Iterator[None]:
    """Run a block in a transaction that locks the plan of a row first, as ``lock_plan`` does."""
    with refuse_deadlock(), transaction.atomic():
        lock_plan(row)
        yield


class LockPlanFirstMixin:
    """Let a REST viewset lock the domains before it locks the rows it is about to change or delete.

    NetBox locks the rows of an update before it saves them, and the row of a deletion that names
    the expected version. This class has to stand before NetBox's viewset class among the bases.
    """

    @contextmanager
    def lock_objects(self, queryset: QuerySet) -> Iterator[None]:
        """Lock the domains of the rows, then the rows as NetBox does."""
        lock_plans_of(queryset)
        with refuse_deadlock(), super().lock_objects(queryset):  # type: ignore[misc]
            yield

    def perform_destroy(self, instance: Model) -> None:
        """Lock the domain of the row, then delete the row as NetBox does."""
        with plan_transaction(instance):
            super().perform_destroy(instance)  # type: ignore[misc]


def lock_before_delete(sender: type[Model], instance: Model, **kwargs: Any) -> None:
    """Lock the domain of a row that is about to be deleted; a receiver of ``pre_delete``.

    Django sends the signal for all rows of a cascade before it deletes the first of them.
    """
    lock_plan(instance)


for _name in ("ClockNode", "TimingPort", "TimingSource"):
    pre_delete.connect(lock_before_delete, sender=f"netbox_timing.{_name}", dispatch_uid=f"netbox_timing.lock.{_name}")
