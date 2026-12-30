"""Signal receivers of netbox-timing."""

from typing import Any

from django.db.models import Model, QuerySet

from .models import TimingSource
from .rules.active import refuse_source_deletion


def protect_primary_source(
    sender: type[Model], instance: TimingSource, origin: Model | QuerySet | None = None, **kwargs: Any
) -> None:
    """Judge the deletion of a source by rule 13; a receiver of ``pre_delete`` for ``TimingSource``."""
    refuse_source_deletion(instance, origin)
