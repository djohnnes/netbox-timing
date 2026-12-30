# Network timing for NetBox

**See where every clock in your network takes its time from, and what happens when one fails.**

![Timing tree of a mobile network with the time-error budget of the clocks](images/hero.png)

*A clock is indented below the clock it takes time from; grandmasters stand at the left. `ru-103` is 30 ns over its budget.*

`netbox-timing` · NetBox 4.7.6 · Apache License 2.0

## The problem

A mobile network, a power grid or a broadcast plant depends on exact time, sent over the network with PTP (Precision Time Protocol) and SyncE (Synchronous Ethernet). The plan behind it often sits in drawings and spreadsheets: which grandmaster feeds which site, through which devices, and with how much error left. When a clock fails or a site is added, somebody has to work it out by hand.

## What you get

| You want to | The plugin gives you |
| --- | --- |
| see the whole chain from grandmaster to end device | a [timing tree](pages.md) for each domain |
| know whether a site stays inside its limit | a [time-error budget](budget-and-warnings.md) for the clocks of a G.8275.1 domain |
| find mistakes in the plan | [warnings](budget-and-warnings.md), such as a missing SyncE setting or a device in between that is not in the plan; three of the seven kinds are for G.8275.1 only |
| know what a failure means | the [failure question](failure.md): who keeps its source, who moves to its second source, and who goes into holdover, that is, runs on its own |
| compare the plan with the network | a [drift check](drift.md) of observed port states |
| avoid values that do not fit the profile | [rules](rules.md) for ten PTP profiles, checked most closely for the three ITU-T telecom profiles |

## See it

### What does not fit in the plan?

![Warnings of a timing plan, each with the clocks and ports it concerns](images/warnings.png)

The plugin reads the plan and names what does not fit: a clock over its budget, a port without SyncE, a cable that leads somewhere else than the plan says. Every warning links to the clock or port it concerns.

### What happens if this clock fails?

![Answer to the failure of a grandmaster](images/failure.png)

Choose a clock and read the answer: eight clocks keep their primary source, one moves to its fallback, none is left without time.

### Does the network match the plan?

![Drift check with differences sorted into groups](images/drift.png)

Paste or upload the port states as JSON; your own script collects them from the devices. The plugin sorts them: right source, fallback in use, source not in the plan.

## Who it is for

| Role | Typical question | Where the answer is |
| --- | --- | --- |
| Synchronisation or transport planner | "Can I add a site behind this router?" | Timing tree, budget |
| Mobile network engineer (5G, open radio networks) | "Which radio units hang on this grandmaster?" | Timing tree |
| Operations team | "This clock is down. Who is affected?" | Failure question |
| Engineer in a power utility or broadcast plant | "Where is our timing plan written down?" | Domains, clocks, ports (recorded; the values of these profiles are not checked) |
| Automation engineer | "How do I get the plan into my tools?" | REST, GraphQL, `ptp4l` template |

**It is not for you if** you want to measure time error or monitor clocks live. The plugin holds the plan; it does not connect to a device.

## Start in a few minutes

1. [Install the plugin](installation-runbook.md).
2. Follow the [tutorial](tutorial.md): four clocks, one tree, one failure answered.
3. Bring in your own plan with [CSV files](csv.md) or the [REST API](api.md).

## Good to know

- **Works with:** NetBox 4.7.0 to 4.7.99 by declaration; tested on 4.7.6 only.
- **Does not do:** no measuring, no live monitoring, no simulation of how clocks elect their master. [All limits](limits.md).
- **Your data:** the plan is stored in NetBox. Devices, interfaces, IP addresses and tenants are not changed, but NetBox refuses to delete one that the plan uses.
- **Profiles for power, broadcast and others** (IEEE C37.238, SMPTE ST 2059-2, IEEE 802.1AS, IEEE 1588) can be recorded, but their values are not checked against the text of the standard.

## Questions and bugs

Questions: [Discussions](https://github.com/djohnnes/opl-netbox-plugins/discussions). Bugs: the form under **Issues**. Security: report privately, as the file `SECURITY.md` of the repository says.

Independent project, not affiliated with or endorsed by NetBox Labs. NetBox is a trademark of NetBox Labs.
