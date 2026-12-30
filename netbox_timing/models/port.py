"""The timing port: one interface on which a clock speaks PTP."""

from collections.abc import Iterable
from typing import Any

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _
from netbox.models import NetBoxModel

from .. import MODEL_DOCS_URL, locking
from ..choices import MulticastAddressChoices, QualityLevelChoices

_INTERVAL_VALIDATORS = [MinValueValidator(-128), MaxValueValidator(127)]
_INT32_VALIDATORS = [MinValueValidator(-(2**31)), MaxValueValidator(2**31 - 1)]


class TimingPort(NetBoxModel):
    """One interface on which a clock speaks PTP, with or without SyncE."""

    clock = models.ForeignKey(
        to="netbox_timing.ClockNode",
        on_delete=models.CASCADE,
        related_name="ports",
        verbose_name=_("clock"),
        help_text=_("It cannot change while a source uses the port"),
    )
    interface = models.ForeignKey(
        to="dcim.Interface",
        on_delete=models.PROTECT,
        related_name="timing_ports",
        verbose_name=_("interface"),
        help_text=_("An interface of the clock's device or of a member of its virtual chassis"),
    )
    master_only = models.BooleanField(
        verbose_name=_("master only"),
        help_text=_("Yes when the port only sends time (timeTransmitterOnly), no when it may also receive it"),
    )
    local_priority = models.PositiveSmallIntegerField(
        verbose_name=_("local priority"),
        validators=[MinValueValidator(1), MaxValueValidator(255)],
        blank=True,
        null=True,
        help_text=_(
            "1 to 255, ranks what is received on this port; only under G.8275.1 and G.8275.2, "
            "where an empty value becomes 128"
        ),
    )
    ip_address = models.ForeignKey(
        to="ipam.IPAddress",
        on_delete=models.PROTECT,
        related_name="timing_ports",
        blank=True,
        null=True,
        verbose_name=_("IP address"),
        help_text=_("The address with which the port sends and receives PTP; only for the UDP transports"),
    )
    multicast_address = models.CharField(
        verbose_name=_("multicast address"),
        max_length=17,
        choices=MulticastAddressChoices,
        blank=True,
        null=True,
        help_text=_("Destination address of the PTP messages; only under G.8275.1"),
    )
    log_announce_interval = models.SmallIntegerField(
        verbose_name=_("log announce interval"),
        validators=_INTERVAL_VALIDATORS,
        blank=True,
        null=True,
        help_text=_("logAnnounceInterval, the base-2 logarithm of the interval in seconds"),
    )
    log_sync_interval = models.SmallIntegerField(
        verbose_name=_("log sync interval"),
        validators=_INTERVAL_VALIDATORS,
        blank=True,
        null=True,
        help_text=_("logSyncInterval, the base-2 logarithm of the interval in seconds"),
    )
    log_min_delay_req_interval = models.SmallIntegerField(
        verbose_name=_("log minimum delay request interval"),
        validators=_INTERVAL_VALIDATORS,
        blank=True,
        null=True,
        help_text=_("logMinDelayReqInterval, the base-2 logarithm of the interval in seconds; only with E2E"),
    )
    log_min_pdelay_req_interval = models.SmallIntegerField(
        verbose_name=_("log minimum peer delay request interval"),
        validators=_INTERVAL_VALIDATORS,
        blank=True,
        null=True,
        help_text=_("logMinPdelayReqInterval, the base-2 logarithm of the interval in seconds; only with P2P"),
    )
    delay_asymmetry_ns = models.IntegerField(
        verbose_name=_("delay asymmetry (ns)"),
        validators=_INT32_VALIDATORS,
        blank=True,
        null=True,
        help_text=_(
            "The correction configured on the port; positive when the path from the timeTransmitter "
            "to the timeReceiver is the longer one"
        ),
    )
    synce_enabled = models.BooleanField(
        verbose_name=_("SyncE enabled"),
        default=False,
        help_text=_("The port takes part in Synchronous Ethernet"),
    )
    synce_ql_out = models.CharField(
        verbose_name=_("SyncE quality level sent"),
        max_length=30,
        choices=QualityLevelChoices,
        blank=True,
        null=True,
        help_text=_("The quality level the port is planned to send; a level of the domain's SyncE option"),
    )
    synce_ql_in_expected = models.CharField(
        verbose_name=_("SyncE quality level expected"),
        max_length=30,
        choices=QualityLevelChoices,
        blank=True,
        null=True,
        help_text=_("The lowest quality level the plan accepts on this port; a level of the domain's SyncE option"),
    )

    docs_url = f"{MODEL_DOCS_URL}#timing-port"
    clone_fields = (
        "clock",
        "master_only",
        "local_priority",
        "multicast_address",
        "log_announce_interval",
        "log_sync_interval",
        "log_min_delay_req_interval",
        "log_min_pdelay_req_interval",
        "delay_asymmetry_ns",
        "synce_enabled",
        "synce_ql_out",
        "synce_ql_in_expected",
    )
    prerequisite_models = ("netbox_timing.ClockNode", "dcim.Interface")

    class Meta:
        """Order ports by clock and interface; a clock has one port per interface."""

        ordering = ("clock", "interface", "pk")
        constraints = (
            models.UniqueConstraint(
                fields=("clock", "interface"), name="%(app_label)s_%(class)s_unique_clock_interface"
            ),
        )
        verbose_name = _("timing port")
        verbose_name_plural = _("timing ports")

    def __str__(self) -> str:
        """Show the port as its clock, followed by the name of its interface."""
        return f"{self.clock} {self.interface}"

    def clone(self) -> dict[str, Any]:
        """Return the values a copy starts with, with a ``master_only`` of no written out.

        NetBox puts an empty text for False into the address of the add form, which there means that no answer is given.
        """
        return {**super().clone(), "master_only": str(self.master_only)}

    def clean(self) -> None:
        """Fill the empty values the profile prescribes, then refuse a port that breaks rules 6 to 8 or 11."""
        from .. import rules

        super().clean()
        if rules.is_complete(self, "clock", "interface", "master_only"):
            rules.filling.fill_port(self)
            rules.port.validate(self)

    def save(self, *args: Any, update_fields: Iterable[str] | None = None, **kwargs: Any) -> None:
        """Fill the empty values the profile prescribes, then store the port while its domain is locked.

        The rules that compare the port with other rows are judged again behind the lock, so that
        two saves at the same time cannot break them together.
        """
        from .. import rules

        filled = rules.filling.fill_port(self)
        if update_fields is not None:
            update_fields = {*update_fields, *filled}
        with locking.plan_transaction(self):
            rules.port.refuse_on_save(self)
            super().save(*args, update_fields=update_fields, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        """Lock the domain, then collect and delete the port with the sources that receive on it."""
        with locking.plan_transaction(self):
            return super().delete(*args, **kwargs)
