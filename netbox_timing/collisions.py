"""Readable refusals for a change that the database refuses because another one was stored at the same moment.

The rules look for duplicates and missing rows before a row is stored. When two changes run at the
same time, neither sees the other one, and a constraint of the database refuses the later one. Here
the error is recognised by the constraint, where a request ends, and replaced by the sentence of the
rule. Only constraints of the plugin's own tables count; every other error stays what it is.
"""

import re
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from typing import Any

from core.signals import clear_events
from django.db import IntegrityError, connection
from django.utils.translation import gettext as _
from psycopg.errors import ForeignKeyViolation, UniqueViolation
from rest_framework.request import Request
from rest_framework.response import Response
from utilities.exceptions import AbortRequest

from .models import ClockNode, TimingDomain, TimingPort, TimingSource
from .rules.clock import DUPLICATE_CLOCK
from .rules.port import DUPLICATE_PORT
from .rules.source import DUPLICATE_RANK

_MODELS = {model._meta.db_table: model for model in (TimingDomain, ClockNode, TimingPort, TimingSource)}


def refusal(error: IntegrityError) -> str | None:
    """Return the sentence for a violated constraint of the plugin, or None for any other error."""
    cause = error.__cause__
    if not isinstance(cause, UniqueViolation | ForeignKeyViolation):
        return None
    model = _MODELS.get(cause.diag.table_name or "")
    name = cause.diag.constraint_name or ""
    if model is None:
        return None
    if isinstance(cause, ForeignKeyViolation):
        for field in model._meta.concrete_fields:
            # Django puts the column into the name of the constraint.
            if field.is_relation and f"_{field.column}_" in name:
                return _("The %(row)s no longer exists.") % {"row": field.verbose_name}
        return None
    return _duplicate(name, cause.diag.message_detail or "")


def _duplicate(constraint: str, detail: str) -> str | None:
    """Return the sentence of the rule that a unique constraint stands for."""
    if constraint == f"{TimingDomain._meta.db_table}_name_key":
        return " ".join(TimingDomain().unique_error_message(TimingDomain, ("name",)).messages)
    if constraint == ClockNode._meta.constraints[0].name:
        return str(DUPLICATE_CLOCK)
    if constraint == TimingPort._meta.constraints[0].name:
        return str(DUPLICATE_PORT)
    # The database names the values, as in "(clock_id, rank)=(17, 2)".
    rank = re.search(r"=\(\d+, (\d+)\)", detail)
    if constraint == TimingSource._meta.constraints[0].name and rank:
        return str(DUPLICATE_RANK) % {"rank": rank[1]}
    return None


@contextmanager
def refuse_collision() -> Iterator[None]:
    """Raise ``AbortRequest`` with the sentence of the rule when the block violates a constraint of the plugin."""
    try:
        yield
    except IntegrityError as error:
        if message := refusal(error):
            raise AbortRequest(message) from error
        raise


@contextmanager
def refuse_collision_at_once() -> Iterator[None]:
    """Do what ``refuse_collision`` does, inside a transaction that another function commits.

    Constraints that the database checks at the end of the transaction are checked at the end of the
    block, because the pages of NetBox turn no error of the commit into a message.
    """
    with refuse_collision():
        yield
        connection.check_constraints()


class RefuseCollisionFormMixin:
    """Let the form of a page refuse a collision, which the page then shows as an error of the form."""

    def save(self, *args: Any, **kwargs: Any) -> Any:
        """Store the row and check the constraints before NetBox ends the transaction."""
        with refuse_collision_at_once():
            return super().save(*args, **kwargs)  # type: ignore[misc]


class RefuseCollisionViewSetMixin:
    """Let a REST viewset answer a collision with status 400; it has to stand before NetBox's class."""

    def create(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Create one or several rows; a job in the background calls this without ``handle_exception``."""
        with self._refuse_and_forget():
            return super().create(request, *args, **kwargs)  # type: ignore[misc]

    def bulk_update(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Change several rows; a job in the background calls this without ``handle_exception``."""
        with self._refuse_and_forget():
            return super().bulk_update(request, *args, **kwargs)  # type: ignore[misc]

    def handle_exception(self, exc: Exception) -> Response:
        """Raise ``AbortRequest``, which NetBox answers, for a collision of a request that stores rows."""
        if isinstance(exc, IntegrityError) and self.request.method != "DELETE":  # type: ignore[attr-defined]
            with suppress(IntegrityError), self._refuse_and_forget():
                raise exc
        return super().handle_exception(exc)  # type: ignore[misc]

    @contextmanager
    def _refuse_and_forget(self) -> Iterator[None]:
        """Refuse a collision, and drop the events of what was not stored."""
        try:
            with refuse_collision():
                yield
        except AbortRequest:
            # The transaction may have failed at its very end, after NetBox last cleared the queue.
            clear_events.send(sender=self)
            raise
