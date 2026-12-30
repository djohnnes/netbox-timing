"""What all rules need: is a row complete enough to be judged, and what does the database hold."""

from django.core.exceptions import ObjectDoesNotExist
from django.db.models import Model


def is_complete(instance: Model, *fields: str) -> bool:
    """Return True when every named field has a value and every named foreign key an existing row.

    A field that fails is reported by Django's own field validation, so the rules skip the row.
    """
    for name in fields:
        try:
            value = getattr(instance, name)
        except ObjectDoesNotExist:
            return False
        if value is None or value == "":
            return False
    return True


def stored[ModelT: Model](instance: ModelT) -> ModelT | None:
    """Return the row as the database holds it now, or None for a row that is not stored yet."""
    if instance.pk is None:
        return None
    return type(instance)._base_manager.filter(pk=instance.pk).order_by("pk").first()
