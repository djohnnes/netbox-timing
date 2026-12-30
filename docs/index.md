# netbox-timing

This plugin records the planned timing of a network in NetBox: which grandmaster each clock
follows, through which clocks, and with which profile, domain and priorities. It covers the
Precision Time Protocol (PTP) and, on the same ports, Synchronous Ethernet (SyncE).

The plugin holds the plan. It does not measure anything and does not connect to a device.

The [product page](product-page.md) shows what it looks like and who it is for. The [tutorial](tutorial.md) builds a
first plan with four clocks, step by step.

## What it changes in NetBox

- The navigation menu gets the entry **Network timing**.
- The page of a device gets the tab **Timing** for users who may view clocks.
- NetBox refuses to delete a device, an interface or an IP address that the plan uses, a tenant that a
  timing domain has, and an owner that a timing domain or a clock has. Delete the rows of the plan first, or change them.

The plugin does not change devices, interfaces, IP addresses or tenants.

## What it does

- It holds timing domains, clocks, timing ports and timing sources. See
  [Models and fields](models.md).
- It checks input against the rules of the domain's PTP profile. How much is checked differs by
  profile. See [Rules](rules.md#what-is-checked-for-each-profile).
- It shows a domain as a tree, activates clocks and makes another source the primary one. See
  [Pages and actions](pages.md).
- It adds up the time error of each clock and warns about weak points of the plan. See
  [Budget and warnings](budget-and-warnings.md).
- It answers what happens when a clock fails. See [Failure question](failure.md).
- It compares observed port states with the plan. See [Drift check](drift.md).
- It comes with a config template for `ptp4l`. See [Configuration for ptp4l](config-template.md).
- It imports and exports CSV files and has a REST and a GraphQL API. See
  [CSV import and export](csv.md) and [REST and GraphQL](api.md).

## Compatibility

The plugin declares the NetBox versions 4.7.0 to 4.7.99. It is built and tested on NetBox 4.7.6
only.

## Installation

[Installation](installation-runbook.md) has the commands to install, upgrade and remove the plugin. The plugin has
no settings.

## A first plan

Enter the rows in the order domain, clock, port, source:

1. Add a timing domain. Its profile decides which roles are possible and which values are checked.
2. Add a clock for each device that takes part. A new clock is planned. Give a T-GM or a packet master its
   primary reference; without one it cannot be activated. A T-GM also needs its class, accuracy and variance. The plugin
   [fills them](models.md#values-that-are-filled) for a PRTC-A, PRTC-B or ePRTC; for another reference, enter them. For a
   packet master, enter the class. [Active clocks](rules.md#active-clocks) lists all that an active clock needs,
   and rule 3 on the same page lists the values that are allowed.
3. Add a timing port for each interface on which a clock speaks PTP.
4. Add the sources of each clock that takes time from another one. The source with rank 1 is the primary
   source, higher ranks are fallbacks. A clock with the role T-GM, packet master or grandmaster has no sources.
5. Open the domain and choose **Activate** to set the planned clocks to active.

A plan can also be [imported from CSV files](csv.md) in the same order.

## Terms

| Term | Meaning |
| --- | --- |
| Domain | A set of clocks that work with one profile and one domain number |
| Upstream | The next PTP clock towards the grandmaster |
| Source plan | The sources of a clock, ordered by rank |
| Primary chain | The way from a clock along the rank 1 sources to the first clock that has a primary reference or no rank 1 source |
| Primary reference | The clock's own time reference, for example a primary reference time clock (PRTC) |

Current texts of the ITU say timeTransmitter and timeReceiver. The plugin keeps the older field name
`master_only` and the role names T-GM, T-BC, T-TSC and T-TC.
