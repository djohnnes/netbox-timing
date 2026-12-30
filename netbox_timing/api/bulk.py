"""Bulk updates over REST in an order in which every row can be stored."""

from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Any

from django.core.exceptions import ValidationError as InvalidValue
from django.db.models import Model, QuerySet
from rest_framework.exceptions import ValidationError

from ..save_order import ORDER_FIELDS, Change, changed, in_order, save_order


class SaveOrderViewSetMixin:
    """Store the rows of a bulk PATCH or PUT in the order the rules need, and answer in the order of the request.

    It has to stand before NetBox's viewset class among the bases.
    """

    # The IDs of the request in their order, once the rows have been stored.
    _stored: Sequence[int] = ()

    def get_queryset(self) -> QuerySet:
        """Return the rows as NetBox does; those of the answer to a bulk update are in the order of the request."""
        rows = super().get_queryset()  # type: ignore[misc]
        return in_order(rows, list(self._stored)) if self._stored else rows

    def perform_bulk_update(self, objects: Iterable[Model], update_data: Mapping[int, Any], partial: bool) -> Any:
        """Store the rows in the order in which they can be stored, and return the errors in that of the request.

        NetBox calls this for a request that waits for its answer and for one that runs in the background.
        """
        # NetBox reads the rows when it has locked them, and only then the generator starts.
        rows = self._in_save_order(objects, update_data, partial)
        updated, errors, error_status = super().perform_bulk_update(  # type: ignore[misc]
            rows, update_data, partial=partial
        )
        positions = {pk: position for position, pk in enumerate(update_data)}
        errors.sort(key=lambda error: positions.get(error.get("id"), len(positions)))
        self._stored = list(update_data)
        return updated, errors, error_status

    def _in_save_order(
        self, objects: Iterable[Model], update_data: Mapping[int, Any], partial: bool
    ) -> Iterator[Model]:
        """Yield the rows of an update."""
        rows = list(objects)
        changes = [self._intended(row, update_data.get(row.pk, {}), partial) for row in rows]
        yield from (rows[position] for position in save_order(changes))

    def _intended(self, row: Model, data: Mapping[str, Any], partial: bool) -> Change:
        """Return what an entry of the request is to change; a value that cannot be read is left out.

        Nothing is judged here: NetBox validates the entry afterwards and reports such a value. The
        exceptions are those with which a field reports it there.
        """
        fields = self.get_serializer(row, data=data, partial=partial).fields  # type: ignore[attr-defined]
        values = {}
        for name in ORDER_FIELDS[type(row)]:
            if name in fields and data.get(name) is not None:
                try:
                    values[name] = fields[name].to_internal_value(data[name])
                except (ValidationError, InvalidValue):
                    continue
        return changed(row, values)
