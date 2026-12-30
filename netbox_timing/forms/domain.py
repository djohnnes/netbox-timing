"""Forms of the timing domain: add and edit, CSV import, bulk edit and filter."""

from collections.abc import Mapping
from typing import Any

from django import forms
from django.utils.translation import gettext_lazy as _
from netbox.forms import (
    PrimaryModelBulkEditForm,
    PrimaryModelFilterSetForm,
    PrimaryModelForm,
    PrimaryModelImportForm,
)
from tenancy.forms import TenancyForm
from tenancy.models import Tenant
from utilities.forms.fields import (
    CSVChoiceField,
    CSVModelChoiceField,
    DynamicModelChoiceField,
    DynamicModelMultipleChoiceField,
    TagFilterField,
)
from utilities.forms.rendering import FieldSet
from utilities.forms.widgets import HTMXSelect

from ..choices import DelayMechanismChoices, ProfileChoices, SynceOptionChoices, TransportChoices
from ..collisions import RefuseCollisionFormMixin
from ..models import TimingDomain
from ..profiles import BUDGET_PROFILES, DEFAULT_DYNAMIC_ALLOWANCE_NS, DEFAULT_NETWORK_LIMIT_NS, PROFILES
from .fields import with_empty_choice

_BUDGET_OFFER = {
    "network_limit_ns": DEFAULT_NETWORK_LIMIT_NS,
    "dynamic_allowance_ns": DEFAULT_DYNAMIC_ALLOWANCE_NS,
}
_INT32_MAX = 2**31 - 1


class TimingDomainForm(RefuseCollisionFormMixin, TenancyForm, PrimaryModelForm):
    """Add and edit one timing domain.

    The form is loaded again when the profile changes. It then offers the default domain number of
    the new profile and, when a domain is added, the two limits of the time-error budget. With the
    profile of a copied domain it offers the values of that domain instead, also when its limits are empty.
    """

    fieldsets = (
        FieldSet(
            "name",
            "profile",
            "domain_number",
            "transport",
            "delay_mechanism",
            "description",
            "tags",
            name=_("Timing domain"),
        ),
        FieldSet("network_limit_ns", "dynamic_allowance_ns", name=_("Time-error budget")),
        FieldSet("synce_option", name=_("SyncE")),
        FieldSet("tenant_group", "tenant", name=_("Tenancy")),
    )

    class Meta:
        """The fields the user can write."""

        model = TimingDomain
        fields = (
            "name",
            "tenant",
            "profile",
            "domain_number",
            "transport",
            "delay_mechanism",
            "network_limit_ns",
            "dynamic_allowance_ns",
            "synce_option",
            "description",
            "comments",
            "owner",
            "tags",
        )
        widgets = {"profile": HTMXSelect()}

    def __init__(self, *args: Any, handed_over: Mapping[str, Any] | None = None, **kwargs: Any) -> None:
        """Offer the values of a profile that comes with the initial data.

        A form that is loaded again brings the chosen profile; an edit form that is only opened does not.
        ``handed_over`` holds the values that came with this profile; they take the place of its defaults.
        """
        super().__init__(*args, **kwargs)
        self._handed_over = handed_over or {}
        profile = (kwargs.get("initial") or {}).get("profile")
        if not self.is_bound and isinstance(profile, str):
            self._offer_domain_number(profile)
            if self.instance.pk is None:
                self._offer_budget_limits(profile)

    def _offer_domain_number(self, profile: str) -> None:
        """Offer the default number of the profile unless the user has chosen a number of their own."""
        defaults = {rules.default_domain_number for rules in PROFILES.values()} - {None}
        offered = PROFILES[profile].default_domain_number if profile in PROFILES else None
        offered = self._handed_over.get("domain_number") or offered
        if offered is not None and (self._is_empty("domain_number") or self._holds("domain_number", defaults)):
            self.initial["domain_number"] = offered

    def _offer_budget_limits(self, profile: str) -> None:
        """Offer both limits while they are empty, and withdraw them for a profile without a budget."""
        if profile in BUDGET_PROFILES:
            if all(self._is_empty(name) for name in _BUDGET_OFFER):
                self.initial.update({name: self._handed_over.get(name, value) for name, value in _BUDGET_OFFER.items()})
        elif all(self._holds(name, {value}) for name, value in _BUDGET_OFFER.items()):
            self.initial.update(dict.fromkeys(_BUDGET_OFFER))

    def _is_empty(self, name: str) -> bool:
        """Return True when a field has no initial value."""
        return self.initial.get(name) in (None, "")

    def _holds(self, name: str, numbers: set) -> bool:
        """Return True when the initial value of a field, a number or its text, is one of these numbers."""
        return str(self.initial.get(name)).strip() in {str(number) for number in numbers}


class TimingDomainImportForm(PrimaryModelImportForm):
    """Read one row of a CSV file as a timing domain."""

    tenant = CSVModelChoiceField(
        label=_("Tenant"),
        queryset=Tenant.objects.all(),
        required=False,
        to_field_name="name",
        help_text=_("Name of the assigned tenant"),
    )
    profile = CSVChoiceField(
        label=_("Profile"),
        choices=ProfileChoices,
        help_text=_("PTP profile"),
    )
    transport = CSVChoiceField(
        label=_("Transport"),
        choices=TransportChoices,
        help_text=_("The protocol that carries PTP"),
    )
    delay_mechanism = CSVChoiceField(
        label=_("Delay mechanism"),
        choices=DelayMechanismChoices,
        help_text=_("How the path delay is measured"),
    )
    synce_option = CSVChoiceField(
        label=_("SyncE option"),
        choices=SynceOptionChoices,
        required=False,
        help_text=_("G.781 networking option"),
    )

    class Meta:
        """The columns, in the order of the export for import."""

        model = TimingDomain
        fields = (
            "name",
            "tenant",
            "profile",
            "domain_number",
            "transport",
            "delay_mechanism",
            "network_limit_ns",
            "dynamic_allowance_ns",
            "synce_option",
            "description",
            "comments",
            "owner",
            "tags",
        )
        error_messages = {
            "name": {
                "required": _(
                    "Enter the name of the domain. The export for import leaves this cell empty when another value "
                    "of the row could not be written."
                )
            }
        }

    field_order = Meta.fields


class TimingDomainBulkEditForm(PrimaryModelBulkEditForm):
    """Change several timing domains at once."""

    model = TimingDomain

    tenant = DynamicModelChoiceField(label=_("Tenant"), queryset=Tenant.objects.all(), required=False)
    profile = forms.ChoiceField(label=_("Profile"), choices=with_empty_choice(ProfileChoices), required=False)
    domain_number = forms.IntegerField(label=_("Domain number"), min_value=0, max_value=255, required=False)
    transport = forms.ChoiceField(label=_("Transport"), choices=with_empty_choice(TransportChoices), required=False)
    delay_mechanism = forms.ChoiceField(
        label=_("Delay mechanism"), choices=with_empty_choice(DelayMechanismChoices), required=False
    )
    network_limit_ns = forms.IntegerField(
        label=_("Network limit (ns)"), min_value=1, max_value=_INT32_MAX, required=False
    )
    dynamic_allowance_ns = forms.IntegerField(
        label=_("Dynamic allowance (ns)"), min_value=1, max_value=_INT32_MAX, required=False
    )
    synce_option = forms.ChoiceField(
        label=_("SyncE option"), choices=with_empty_choice(SynceOptionChoices), required=False
    )
    description = forms.CharField(label=_("Description"), max_length=200, required=False)

    fieldsets = (
        FieldSet(
            "profile", "domain_number", "transport", "delay_mechanism", "tenant", "description", name=_("Timing domain")
        ),
        FieldSet("network_limit_ns", "dynamic_allowance_ns", name=_("Time-error budget")),
        FieldSet("synce_option", name=_("SyncE")),
    )
    nullable_fields = ("tenant", "network_limit_ns", "dynamic_allowance_ns", "synce_option", "description")


class TimingDomainFilterForm(PrimaryModelFilterSetForm):
    """Filter the list of timing domains."""

    model = TimingDomain

    profile = forms.MultipleChoiceField(label=_("Profile"), choices=ProfileChoices, required=False)
    domain_number = forms.IntegerField(label=_("Domain number"), min_value=0, max_value=255, required=False)
    transport = forms.MultipleChoiceField(label=_("Transport"), choices=TransportChoices, required=False)
    delay_mechanism = forms.MultipleChoiceField(
        label=_("Delay mechanism"), choices=DelayMechanismChoices, required=False
    )
    synce_option = forms.MultipleChoiceField(label=_("SyncE option"), choices=SynceOptionChoices, required=False)
    tenant_id = DynamicModelMultipleChoiceField(
        label=_("Tenant"), queryset=Tenant.objects.all(), required=False, null_option="None"
    )
    tag = TagFilterField(model)

    fieldsets = (
        FieldSet("q", "filter_id", "tag"),
        FieldSet("profile", "domain_number", "transport", "delay_mechanism", "synce_option", name=_("Timing domain")),
        FieldSet("tenant_id", name=_("Tenancy")),
        FieldSet("owner_group_id", "owner_id", name=_("Ownership")),
    )
    selector_fields = ("filter_id", "q", "profile", "domain_number")
