"""GraphQL filters of netbox-timing.

A filter on a related object looks only at the related objects the user may view. Without that, a
user could learn the values of a hidden clock by asking which visible ports belong to a clock with
this or that value.
"""

from typing import Annotated, Any

import strawberry
import strawberry_django
from django.apps import apps
from django.db.models import Q, QuerySet
from netbox.graphql.filter_lookups import IntegerLookup
from netbox.graphql.filters import NetBoxModelFilter, PrimaryModelFilter
from strawberry import ID
from strawberry.types import Info
from strawberry_django import BaseFilterLookup, FilterLookup, StrFilterLookup, process_filters

from .. import models
from .enums import (
    TimingClockRoleEnum,
    TimingClockStatusEnum,
    TimingDelayMechanismEnum,
    TimingMulticastAddressEnum,
    TimingPerformanceClassEnum,
    TimingPrimaryReferenceEnum,
    TimingProfileEnum,
    TimingQualityLevelEnum,
    TimingSynceOptionEnum,
    TimingTransportEnum,
)

__all__ = (
    "ClockNodeFilter",
    "TimingDomainFilter",
    "TimingPortFilter",
    "TimingSourceFilter",
)


def _condition(queryset: QuerySet, prefix: str, relation: str, related: QuerySet) -> Q:
    """Return the condition that a row is related to one of the given rows.

    A relation to many rows is asked in a query of its own, so that a row with several matching
    related rows is found once.
    """
    if queryset.model._meta.get_field(relation).many_to_one:
        return Q(**{f"{prefix}{relation}__in": related})
    rows = queryset.model.objects.filter(**{f"{relation}__in": related})
    return Q(**{f"{prefix}pk__in": rows.order_by().values("pk")})


def _by_related(relation: str, model: str, filter_type: str, module: str) -> Any:
    """Return a filter by the fields of a related object, limited to the objects the user may view.

    Args:
        relation: name of the relation on the filtered model.
        model: label of the related model, such as ``dcim.Device``.
        filter_type: name of the filter class of the related model.
        module: module that holds the filter class; it is imported when the schema is built.

    """

    def related(self: Any, info: Info, queryset: QuerySet, value: Any, prefix: str) -> tuple[QuerySet, Q]:
        """Apply the filter to the visible related objects, and keep the rows that lead to them."""
        visible = apps.get_model(model).objects.restrict(info.context.request.user, "view")
        visible, condition = process_filters(value, visible, info)
        return queryset, _condition(queryset, prefix, relation, visible.filter(condition))

    related.__annotations__["value"] = Annotated[filter_type, strawberry.lazy(module)]
    return strawberry_django.filter_field(related)


def _by_id(relation: str) -> Any:
    """Return a filter by the ID of a related object; the ID of a hidden object finds nothing."""

    def related_id(self: Any, info: Info, queryset: QuerySet, value: ID, prefix: str) -> tuple[QuerySet, Q]:
        """Keep the rows that lead to the visible related object with this ID."""
        model = queryset.model._meta.get_field(relation).related_model
        visible = model.objects.restrict(info.context.request.user, "view").filter(pk=value)
        return queryset, _condition(queryset, prefix, relation, visible)

    return strawberry_django.filter_field(related_id)


@strawberry_django.filter_type(models.TimingDomain, lookups=True)
class TimingDomainFilter(PrimaryModelFilter):
    """Filters for timing domains."""

    name: StrFilterLookup | None = strawberry_django.filter_field()
    tenant = _by_related("tenant", "tenancy.Tenant", "TenantFilter", "tenancy.graphql.filters")
    tenant_id = _by_id("tenant")
    profile: BaseFilterLookup[TimingProfileEnum] | None = strawberry_django.filter_field()
    domain_number: IntegerLookup | None = strawberry_django.filter_field()
    transport: BaseFilterLookup[TimingTransportEnum] | None = strawberry_django.filter_field()
    delay_mechanism: BaseFilterLookup[TimingDelayMechanismEnum] | None = strawberry_django.filter_field()
    network_limit_ns: IntegerLookup | None = strawberry_django.filter_field()
    dynamic_allowance_ns: IntegerLookup | None = strawberry_django.filter_field()
    synce_option: BaseFilterLookup[TimingSynceOptionEnum] | None = strawberry_django.filter_field()
    owner = _by_related("owner", "users.Owner", "OwnerFilter", "users.graphql.filters")
    owner_id = _by_id("owner")
    clocks = _by_related("clocks", "netbox_timing.ClockNode", "ClockNodeFilter", "netbox_timing.graphql.filters")
    tags = _by_related("tags", "extras.Tag", "TagFilter", "extras.graphql.filters")
    journal_entries = _by_related(
        "journal_entries", "extras.JournalEntry", "JournalEntryFilter", "extras.graphql.filters"
    )


@strawberry_django.filter_type(models.ClockNode, lookups=True)
class ClockNodeFilter(PrimaryModelFilter):
    """Filters for clocks."""

    device = _by_related("device", "dcim.Device", "DeviceFilter", "dcim.graphql.filters")
    device_id = _by_id("device")
    domain = _by_related("domain", "netbox_timing.TimingDomain", "TimingDomainFilter", "netbox_timing.graphql.filters")
    domain_id = _by_id("domain")
    status: BaseFilterLookup[TimingClockStatusEnum] | None = strawberry_django.filter_field()
    role: BaseFilterLookup[TimingClockRoleEnum] | None = strawberry_django.filter_field()
    slave_only: FilterLookup[bool] | None = strawberry_django.filter_field()
    primary_reference: BaseFilterLookup[TimingPrimaryReferenceEnum] | None = strawberry_django.filter_field()
    clock_class: IntegerLookup | None = strawberry_django.filter_field()
    clock_accuracy: IntegerLookup | None = strawberry_django.filter_field()
    offset_scaled_log_variance: IntegerLookup | None = strawberry_django.filter_field()
    priority1: IntegerLookup | None = strawberry_django.filter_field()
    priority2: IntegerLookup | None = strawberry_django.filter_field()
    local_priority: IntegerLookup | None = strawberry_django.filter_field()
    performance_class: BaseFilterLookup[TimingPerformanceClassEnum] | None = strawberry_django.filter_field()
    holdover_spec: StrFilterLookup | None = strawberry_django.filter_field()
    owner = _by_related("owner", "users.Owner", "OwnerFilter", "users.graphql.filters")
    owner_id = _by_id("owner")
    ports = _by_related("ports", "netbox_timing.TimingPort", "TimingPortFilter", "netbox_timing.graphql.filters")
    sources = _by_related(
        "sources", "netbox_timing.TimingSource", "TimingSourceFilter", "netbox_timing.graphql.filters"
    )
    tags = _by_related("tags", "extras.Tag", "TagFilter", "extras.graphql.filters")
    journal_entries = _by_related(
        "journal_entries", "extras.JournalEntry", "JournalEntryFilter", "extras.graphql.filters"
    )


@strawberry_django.filter_type(models.TimingPort, lookups=True)
class TimingPortFilter(NetBoxModelFilter):
    """Filters for timing ports."""

    clock = _by_related("clock", "netbox_timing.ClockNode", "ClockNodeFilter", "netbox_timing.graphql.filters")
    clock_id = _by_id("clock")
    interface = _by_related("interface", "dcim.Interface", "InterfaceFilter", "dcim.graphql.filters")
    interface_id = _by_id("interface")
    master_only: FilterLookup[bool] | None = strawberry_django.filter_field()
    local_priority: IntegerLookup | None = strawberry_django.filter_field()
    ip_address = _by_related("ip_address", "ipam.IPAddress", "IPAddressFilter", "ipam.graphql.filters")
    ip_address_id = _by_id("ip_address")
    multicast_address: BaseFilterLookup[TimingMulticastAddressEnum] | None = strawberry_django.filter_field()
    log_announce_interval: IntegerLookup | None = strawberry_django.filter_field()
    log_sync_interval: IntegerLookup | None = strawberry_django.filter_field()
    log_min_delay_req_interval: IntegerLookup | None = strawberry_django.filter_field()
    log_min_pdelay_req_interval: IntegerLookup | None = strawberry_django.filter_field()
    delay_asymmetry_ns: IntegerLookup | None = strawberry_django.filter_field()
    synce_enabled: FilterLookup[bool] | None = strawberry_django.filter_field()
    synce_ql_out: BaseFilterLookup[TimingQualityLevelEnum] | None = strawberry_django.filter_field()
    synce_ql_in_expected: BaseFilterLookup[TimingQualityLevelEnum] | None = strawberry_django.filter_field()
    sources = _by_related(
        "sources", "netbox_timing.TimingSource", "TimingSourceFilter", "netbox_timing.graphql.filters"
    )
    downstream_sources = _by_related(
        "downstream_sources", "netbox_timing.TimingSource", "TimingSourceFilter", "netbox_timing.graphql.filters"
    )
    tags = _by_related("tags", "extras.Tag", "TagFilter", "extras.graphql.filters")
    journal_entries = _by_related(
        "journal_entries", "extras.JournalEntry", "JournalEntryFilter", "extras.graphql.filters"
    )


@strawberry_django.filter_type(models.TimingSource, lookups=True)
class TimingSourceFilter(NetBoxModelFilter):
    """Filters for timing sources."""

    clock = _by_related("clock", "netbox_timing.ClockNode", "ClockNodeFilter", "netbox_timing.graphql.filters")
    clock_id = _by_id("clock")
    rank: IntegerLookup | None = strawberry_django.filter_field()
    port = _by_related("port", "netbox_timing.TimingPort", "TimingPortFilter", "netbox_timing.graphql.filters")
    port_id = _by_id("port")
    upstream = _by_related("upstream", "netbox_timing.TimingPort", "TimingPortFilter", "netbox_timing.graphql.filters")
    upstream_id = _by_id("upstream")
    link_time_error_ns: IntegerLookup | None = strawberry_django.filter_field()
    tags = _by_related("tags", "extras.Tag", "TagFilter", "extras.graphql.filters")
    journal_entries = _by_related(
        "journal_entries", "extras.JournalEntry", "JournalEntryFilter", "extras.graphql.filters"
    )
