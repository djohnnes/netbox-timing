"""GraphQL query types of netbox-timing.

NetBox merges every class listed in ``schema`` into its own query type.
"""

import strawberry
import strawberry_django

from .types import ClockNodeType, TimingDomainType, TimingPortType, TimingSourceType


@strawberry.type(name="Query")
class TimingQuery:
    """One query for a single row and one for a list, for each model."""

    timing_domain: TimingDomainType = strawberry_django.field()
    timing_domain_list: list[TimingDomainType] = strawberry_django.field()

    clock_node: ClockNodeType = strawberry_django.field()
    clock_node_list: list[ClockNodeType] = strawberry_django.field()

    timing_port: TimingPortType = strawberry_django.field()
    timing_port_list: list[TimingPortType] = strawberry_django.field()

    timing_source: TimingSourceType = strawberry_django.field()
    timing_source_list: list[TimingSourceType] = strawberry_django.field()


schema: list[type] = [TimingQuery]
