"""GraphQL enumerations of the choice fields, used by the filters.

All plugins and NetBox itself share one GraphQL schema, so every name starts with ``Timing``.
"""

import strawberry

from ..choices import (
    ClockStatusChoices,
    DelayMechanismChoices,
    MulticastAddressChoices,
    PerformanceClassChoices,
    PrimaryReferenceChoices,
    ProfileChoices,
    QualityLevelChoices,
    RoleChoices,
    SynceOptionChoices,
    TransportChoices,
)

__all__ = (
    "TimingClockRoleEnum",
    "TimingClockStatusEnum",
    "TimingDelayMechanismEnum",
    "TimingMulticastAddressEnum",
    "TimingPerformanceClassEnum",
    "TimingPrimaryReferenceEnum",
    "TimingProfileEnum",
    "TimingQualityLevelEnum",
    "TimingSynceOptionEnum",
    "TimingTransportEnum",
)

TimingClockRoleEnum = strawberry.enum(RoleChoices.as_enum(name="TimingClockRoleEnum", prefix="role"))
TimingClockStatusEnum = strawberry.enum(ClockStatusChoices.as_enum(name="TimingClockStatusEnum", prefix="status"))
TimingDelayMechanismEnum = strawberry.enum(
    DelayMechanismChoices.as_enum(name="TimingDelayMechanismEnum", prefix="mechanism")
)
TimingMulticastAddressEnum = strawberry.enum(
    MulticastAddressChoices.as_enum(name="TimingMulticastAddressEnum", prefix="address")
)
TimingPerformanceClassEnum = strawberry.enum(
    PerformanceClassChoices.as_enum(name="TimingPerformanceClassEnum", prefix="class")
)
TimingPrimaryReferenceEnum = strawberry.enum(
    PrimaryReferenceChoices.as_enum(name="TimingPrimaryReferenceEnum", prefix="reference")
)
TimingProfileEnum = strawberry.enum(ProfileChoices.as_enum(name="TimingProfileEnum", prefix="profile"))
TimingQualityLevelEnum = strawberry.enum(QualityLevelChoices.as_enum(name="TimingQualityLevelEnum", prefix="level"))
TimingSynceOptionEnum = strawberry.enum(SynceOptionChoices.as_enum(name="TimingSynceOptionEnum"))
TimingTransportEnum = strawberry.enum(TransportChoices.as_enum(name="TimingTransportEnum", prefix="transport"))
