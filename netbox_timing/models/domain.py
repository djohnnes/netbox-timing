"""The timing domain: a set of clocks that work with one profile and one domain number."""

from typing import Any

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _
from netbox.models import PrimaryModel

from .. import MODEL_DOCS_URL, locking
from ..choices import DelayMechanismChoices, ProfileChoices, SynceOptionChoices, TransportChoices


class TimingDomain(PrimaryModel):
    """A set of clocks that work with one PTP profile and one domain number."""

    name = models.CharField(
        verbose_name=_("name"),
        max_length=100,
        unique=True,
        help_text=_("Unique name of the domain; upper and lower case differ"),
    )
    tenant = models.ForeignKey(
        to="tenancy.Tenant",
        on_delete=models.PROTECT,
        related_name="timing_domains",
        blank=True,
        null=True,
        verbose_name=_("tenant"),
    )
    profile = models.CharField(
        verbose_name=_("profile"),
        max_length=30,
        choices=ProfileChoices,
        help_text=_("The PTP profile; it cannot change while the domain has clocks"),
    )
    domain_number = models.PositiveSmallIntegerField(
        verbose_name=_("domain number"),
        validators=[MinValueValidator(0), MaxValueValidator(255)],
        help_text=_("0 to 255; separate networks may use the same number"),
    )
    transport = models.CharField(
        verbose_name=_("transport"),
        max_length=30,
        choices=TransportChoices,
        help_text=_("The protocol that carries PTP; it cannot change while the domain has clocks"),
    )
    delay_mechanism = models.CharField(
        verbose_name=_("delay mechanism"),
        max_length=30,
        choices=DelayMechanismChoices,
        help_text=_("How the path delay is measured; it cannot change while the domain has clocks"),
    )
    network_limit_ns = models.PositiveIntegerField(
        verbose_name=_("network limit (ns)"),
        validators=[MinValueValidator(1), MaxValueValidator(2**31 - 1)],
        blank=True,
        null=True,
        help_text=_("Highest time error of the network, only under G.8275.1 and together with the dynamic allowance"),
    )
    dynamic_allowance_ns = models.PositiveIntegerField(
        verbose_name=_("dynamic allowance (ns)"),
        validators=[MinValueValidator(1), MaxValueValidator(2**31 - 1)],
        blank=True,
        null=True,
        help_text=_("Part of the network limit kept for the dynamic time error; smaller than the limit"),
    )
    synce_option = models.CharField(
        verbose_name=_("SyncE option"),
        max_length=30,
        choices=SynceOptionChoices,
        blank=True,
        null=True,
        help_text=_("G.781 networking option, which decides the quality levels the ports can have"),
    )

    docs_url = f"{MODEL_DOCS_URL}#timing-domain"
    clone_fields = (
        "tenant",
        "profile",
        "domain_number",
        "transport",
        "delay_mechanism",
        "network_limit_ns",
        "dynamic_allowance_ns",
        "synce_option",
    )

    class Meta:
        """Order domains by their unique name."""

        ordering = ("name",)
        verbose_name = _("timing domain")
        verbose_name_plural = _("timing domains")

    def __str__(self) -> str:
        """Show the domain by its name."""
        return self.name

    def clone(self) -> dict[str, Any]:
        """Return the values a copy starts with, and name both limits also when they are empty.

        NetBox leaves out empty values, and the add form offers its defaults for limits it is not given.
        """
        return {"network_limit_ns": None, "dynamic_allowance_ns": None, **super().clone()}

    def clean(self) -> None:
        """Refuse a domain that breaks rule 1; a missing required value is reported by its field."""
        from .. import rules

        super().clean()
        if rules.is_complete(self, "profile", "domain_number", "transport", "delay_mechanism"):
            rules.domain.validate(self)

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Store the domain while it is locked, and judge again the values that clocks and ports freeze."""
        from .. import rules

        with locking.plan_transaction(self):
            rules.domain.refuse_on_save(self)
            super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        """Lock the domain, then look for its clocks, which protect it, and delete it."""
        with locking.plan_transaction(self):
            return super().delete(*args, **kwargs)
