"""The timing source: one planned upstream of a clock."""

from typing import Any

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _
from netbox.models import NetBoxModel

from .. import MODEL_DOCS_URL, locking


class TimingSource(NetBoxModel):
    """One planned upstream of a clock; the sources of a clock, ordered by rank, are its source plan."""

    clock = models.ForeignKey(
        to="netbox_timing.ClockNode",
        on_delete=models.CASCADE,
        related_name="sources",
        verbose_name=_("clock"),
        help_text=_("The clock that receives time; it cannot change"),
    )
    rank = models.PositiveIntegerField(
        verbose_name=_("rank"),
        validators=[MinValueValidator(1), MaxValueValidator(2**31 - 1)],
        help_text=_("1 is the primary source, higher ranks are fallbacks; unique for the clock"),
    )
    port = models.ForeignKey(
        to="netbox_timing.TimingPort",
        on_delete=models.CASCADE,
        related_name="sources",
        verbose_name=_("receiving port"),
        help_text=_("The port of the clock that receives time"),
    )
    upstream = models.ForeignKey(
        to="netbox_timing.TimingPort",
        on_delete=models.PROTECT,
        related_name="downstream_sources",
        verbose_name=_("upstream port"),
        help_text=_("The sending port on the next PTP clock towards the grandmaster"),
    )
    link_time_error_ns = models.PositiveIntegerField(
        verbose_name=_("link time error (ns)"),
        validators=[MinValueValidator(0), MaxValueValidator(2**31 - 1)],
        blank=True,
        null=True,
        help_text=_("Constant time error left on the link after the asymmetry correction; empty when not known"),
    )

    docs_url = f"{MODEL_DOCS_URL}#timing-source"
    clone_fields = ("clock", "port", "upstream")
    prerequisite_models = ("netbox_timing.TimingPort",)

    class Meta:
        """Order sources by clock and rank; the rank is checked at the end of the transaction."""

        ordering = ("clock", "rank", "pk")
        constraints = (
            models.UniqueConstraint(
                fields=("clock", "rank"),
                name="%(app_label)s_%(class)s_unique_clock_rank",
                deferrable=models.Deferrable.DEFERRED,
            ),
        )
        verbose_name = _("timing source")
        verbose_name_plural = _("timing sources")

    def __str__(self) -> str:
        """Show the source as its clock, followed by its rank."""
        return f"{self.clock} rank {self.rank}"

    def clean(self) -> None:
        """Refuse a source that breaks rules 9 to 12 or takes a rank that is in use."""
        from .. import rules

        super().clean()
        if rules.is_complete(self, "clock", "rank", "port", "upstream"):
            rules.source.validate(self)
            rules.active.validate_source(self)

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Store the source while the row of its domain is locked, so that two saves cannot close a loop.

        An active clock has to be supplied by what is stored then.
        """
        from .. import rules

        with locking.plan_transaction(self):
            rules.source.refuse_loop_on_save(self)
            super().save(*args, **kwargs)
            rules.active.refuse_unsupplied_clock(self)
