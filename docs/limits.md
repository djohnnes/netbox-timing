# Limits

- **Versions.** The plugin declares NetBox 4.7.0 to 4.7.99 and is tested on NetBox 4.7.6 only.
- **Plan only.** The plugin holds planned values. It does not measure, poll or configure devices.
- **IEEE and SMPTE profiles.** Domains with these profiles are checked much less than those with an ITU-T
  profile. For IEEE 1588 high accuracy, SMPTE ST 2059-2, IEEE C37.238 and IEEE 802.1AS, the domain number,
  transport and delay mechanism are stored without a check. Compare these values with the text of the
  standard yourself. The page on the rules shows
  [what is checked for each profile](rules.md#what-is-checked-for-each-profile).
- **Edition of the ITU-T profiles.** The values are those of G.8275.1 and G.8275.2 of 02/2026. Amendment 1
  of 08/2026 to both is restricted to ITU members and is not included.
- **SyncE.** SyncE is recorded only on ports that also carry PTP, and is assumed to follow the PTP links. A
  network that uses SyncE alone is not covered. Neither are option 3 networks. The codes of the
  synchronization status message are not stored.
- **Links.** The encapsulation of a single link is not recorded, and neither is one-way reception.
- **Budget.** The budget exists only for G.8275.1. It adds limits and no measured values.
- **Failure question.** The answer comes from the source plan and does not simulate the best-master
  algorithm. It is about one clock, not about a link or a port.
- **Linked rows.** Lists, detail pages and the brief objects of REST answers show the text of a linked clock,
  device, domain or interface even if the user may not open that row, as NetBox does everywhere. So do
  the analyses, the actions, the failure question and the drift check for the clocks, ports and sources the user may
  view. Only GraphQL says that such a part is hidden. See [Permissions](permissions.md#rows-you-may-not-view).
- **Changes at the same time.** Changes of one domain are stored one after the other. A request waits as
  long as the change ahead of it takes, without a time limit of its own. When two requests change several
  domains in opposite orders, one of them is refused with the request to try again.
- **Deleting long chains.** Deleting 300 clocks that depend on each other in one chain took 33 to 37 seconds on
  the test system.
- **Deletions in NetBox at the same time.** When a device, interface, IP address or tenant is deleted at the
  very moment a row of the plugin is stored on it, NetBox can answer the deletion with a server error, as
  it does for its own objects. Nothing is deleted then, and a second attempt is refused with the reason.
- **Moves in NetBox.** NetBox can change a virtual chassis or reassign an IP address without asking the
  plugin. The plan keeps its rows, and the warning [Moved in NetBox](budget-and-warnings.md#warnings) shows
  the ports of planned and active clocks that no longer fit.
- **Devices without a name.** Filters and searches do not find their clocks by the text NetBox shows for
  such a device, and a CSV file cannot name them.
- **Devices that share a name.** NetBox allows the same name at different sites or tenants. A clock
  cannot be imported from a CSV file when several devices have its name, and a port or source cannot when
  several clocks of the domain are on devices with that name. Enter these rows in the form or through REST, which
  can name a device or clock by its ID.
- **Right after a large import.** Until PostgreSQL has renewed its table statistics, NetBox's own lists, bulk
  pages, REST and GraphQL queries can take several seconds for a plan with more than a thousand clocks.
  PostgreSQL renews the statistics by itself, usually within minutes. The SQL command `ANALYZE;`, run in the
  database of NetBox by its owner, does it at once and changes no data.
- **Rendering.** NetBox's own page and REST action that render a config template show what the template
  reads, whatever rows the user may view. See [Permissions](permissions.md#rendering-a-config-template).
- **Config templates.** There is a template for `ptp4l` only. Its own limits are on the page
  [Configuration for ptp4l](config-template.md#limits).
