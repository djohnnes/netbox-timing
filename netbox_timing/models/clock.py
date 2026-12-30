"""The clock node: one PTP clock on a device."""

from collections.abc import Iterable
from typing import Any

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _
from netbox.models import PrimaryModel

from .. import MODEL_DOCS_URL, locking
from ..choices import ClockStatusChoices, PerformanceClassChoices, PrimaryReferenceChoices, RoleChoices
from ..utils import format_hex


class ClockNode(PrimaryModel):
    """One PTP clock; a device has at most one clock per domain.

    The fields from ``clock_class`` to ``local_priority`` hold the values planned for normal
    operation, not the ones the clock announces in holdover.
    """

    device = models.ForeignKey(
        to="dcim.Device",
        on_delete=models.PROTECT,
        related_name="timing_clocks",
        verbose_name=_("device"),
        help_text=_("It cannot change while the clock has ports"),
    )
    domain = models.ForeignKey(
        to="netbox_timing.TimingDomain",
        on_delete=models.PROTECT,
        related_name="clocks",
        verbose_name=_("domain"),
        help_text=_("It cannot change while the clock has ports"),
    )
    status = models.CharField(
        verbose_name=_("status"),
        max_length=30,
        choices=ClockStatusChoices,
        default=ClockStatusChoices.PLANNED,
        help_text=_("A clock can be active only when it has a time reference or an active upstream"),
    )
    role = models.CharField(
        verbose_name=_("role"),
        max_length=30,
        choices=RoleChoices,
        help_text=_("The type of clock; the profile of the domain decides which roles are possible"),
    )
    slave_only = models.BooleanField(
        verbose_name=_("slave only"),
        default=False,
        help_text=_("Only for an ordinary clock; the telecom slave roles are slave only by definition"),
    )
    primary_reference = models.CharField(
        verbose_name=_("primary reference"),
        max_length=30,
        choices=PrimaryReferenceChoices,
        blank=True,
        null=True,
        help_text=_("The clock's own time reference; empty when it follows another PTP clock"),
    )
    clock_class = models.PositiveSmallIntegerField(
        verbose_name=_("clock class"),
        validators=[MinValueValidator(0), MaxValueValidator(255)],
        blank=True,
        null=True,
        help_text=_(
            "clockClass planned for normal operation. Under G.8275.1 and G.8275.2: 6 T-GM locked to a PRTC; "
            "7 T-GM in holdover within specification; 140, 150, 160 T-GM in holdover out of specification, "
            "traceable to a category 1, 2 or 3 frequency source; 135 T-BC in holdover within specification; "
            "165 T-BC in holdover out of specification; 248 T-GM or T-BC in free run; 255 T-TSC"
        ),
    )
    clock_accuracy = models.PositiveSmallIntegerField(
        verbose_name=_("clock accuracy"),
        validators=[MinValueValidator(0), MaxValueValidator(255)],
        blank=True,
        null=True,
        help_text=_("clockAccuracy, 0 to 255 (0x00 to 0xFF)"),
    )
    offset_scaled_log_variance = models.PositiveIntegerField(
        verbose_name=_("offset scaled log variance"),
        validators=[MinValueValidator(0), MaxValueValidator(65535)],
        blank=True,
        null=True,
        help_text=_("offsetScaledLogVariance, 0 to 65535 (0x0000 to 0xFFFF)"),
    )
    priority1 = models.PositiveSmallIntegerField(
        verbose_name=_("priority 1"),
        validators=[MinValueValidator(0), MaxValueValidator(255)],
        blank=True,
        null=True,
        help_text=_("0 to 255; the lower value is preferred"),
    )
    priority2 = models.PositiveSmallIntegerField(
        verbose_name=_("priority 2"),
        validators=[MinValueValidator(0), MaxValueValidator(255)],
        blank=True,
        null=True,
        help_text=_("0 to 255; the lower value is preferred"),
    )
    local_priority = models.PositiveSmallIntegerField(
        verbose_name=_("local priority"),
        validators=[MinValueValidator(1), MaxValueValidator(255)],
        blank=True,
        null=True,
        help_text=_("1 to 255, used by the clock itself and not transmitted; only under G.8275.1 and G.8275.2"),
    )
    performance_class = models.CharField(
        verbose_name=_("performance class"),
        max_length=1,
        choices=PerformanceClassChoices,
        blank=True,
        null=True,
        help_text=_("Class of a telecom boundary, slave or transparent clock; the time-error budget uses its limit"),
    )
    holdover_spec = models.CharField(
        verbose_name=_("holdover specification"),
        max_length=200,
        blank=True,
        help_text=_("Free text, for example 1.5 µs for 4 h"),
    )

    docs_url = f"{MODEL_DOCS_URL}#clock"
    clone_fields = (
        "domain",
        "role",
        "slave_only",
        "primary_reference",
        "clock_class",
        "clock_accuracy",
        "offset_scaled_log_variance",
        "priority1",
        "priority2",
        "local_priority",
        "performance_class",
        "holdover_spec",
    )
    prerequisite_models = ("netbox_timing.TimingDomain", "dcim.Device")

    class Meta:
        """Order clocks by domain and device; a device has one clock per domain."""

        ordering = ("domain", "device", "pk")
        constraints = (
            models.UniqueConstraint(fields=("device", "domain"), name="%(app_label)s_%(class)s_unique_device_domain"),
        )
        verbose_name = _("clock")
        verbose_name_plural = _("clocks")

    def __str__(self) -> str:
        """Show the clock as its device, followed by its domain in parentheses."""
        return f"{self.device} ({self.domain})"

    @property
    def clock_accuracy_hex(self) -> str:
        """Return the accuracy as in ``0x21``, or an empty text."""
        return format_hex(self.clock_accuracy, 2)

    @property
    def offset_scaled_log_variance_hex(self) -> str:
        """Return the variance as in ``0x4E5D``, or an empty text."""
        return format_hex(self.offset_scaled_log_variance, 4)

    def get_status_color(self) -> str | None:
        """Return the colour NetBox shows the status in."""
        return ClockStatusChoices.colors.get(self.status)

    def clean(self) -> None:
        """Fill empty PTP attributes, then refuse a clock that breaks rules 2 to 5, 12 or 13."""
        from .. import rules

        super().clean()
        if rules.is_complete(self, "device", "domain", "status", "role"):
            rules.filling.fill_clock(self)
            rules.clock.validate(self)
            rules.active.validate_clock(self)

    def save(self, *args: Any, update_fields: Iterable[str] | None = None, **kwargs: Any) -> None:
        """Fill the empty PTP attributes the profile gives a value for, then store the clock while its domain is locked.

        The rules that compare the clock with other rows are judged again behind the lock, so that
        two changes at the same time cannot break them together.
        """
        from .. import rules

        filled = rules.filling.fill_clock(self)
        if update_fields is not None:
            update_fields = {*update_fields, *filled}
        with locking.plan_transaction(self):
            rules.active.refuse_clock_on_save(self)
            super().save(*args, update_fields=update_fields, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        """Lock the domain, then collect and delete the clock with its ports and sources."""
        with locking.plan_transaction(self):
            return super().delete(*args, **kwargs)
