# Configuration for ptp4l

This page contains one NetBox config template. It writes the configuration file of `ptp4l`, the
PTP daemon of linuxptp, from the planned clocks, ports and sources of a device. It covers domains
with the profiles G.8275.1 and G.8275.2.

The plugin does not install the template. You copy it into NetBox once and change it there as you
need.

Read two points before you use a file:

- **The ranks of the plan are not in the file.** `ptp4l` does not know them and chooses its source itself.
  See [Ranks and local priorities](#ranks-and-local-priorities).
- **On a grandmaster the file holds a fixed clock class.** It does not change when the reference is lost.
  See [Grandmasters](#grandmasters).

## Requirements

- The template needs linuxptp 4.2 or later.
- All option names of the template were compared with the manual of linuxptp 4.2. This covers the names
  only. It does not show that `ptp4l` works with the file, so try each rendered file with your own version
  before you use it.
- The names of the interfaces in NetBox are the names the operating system of the device uses.

## Use

1. In NetBox, open **Provisioning > Config Templates** and add a template. Paste the block below
   as its template code. Leave the environment parameters empty.
2. Assign the template to a device, a device role or a platform.
3. Open the **Render Config** tab of the device, or send a POST request to
   `/api/dcim/devices/<id>/render-config/` with a token that may write. NetBox asks for its own
   permission `render_config` on the device.
4. Save each section that starts with a line `# Clock ...` as a file of its own.
5. Add the settings of the host that the plan does not hold. See
   [Options the plan does not hold](#options-the-plan-does-not-hold).

```jinja
{#- Configuration of ptp4l (linuxptp 4.2 or later) for every planned and active clock of a device
    in a G.8275.1 or G.8275.2 domain. Every line of the output is written by the macros "line" and
    "option", so the result does not depend on the environment parameters of the template. -#}
{%- set profiles = ["g8275-1", "g8275-2"] -%}
{%- set statuses = ["planned", "active"] -%}
{%- set transports = {"ethernet": "L2", "udp-ipv4": "UDPv4", "udp-ipv6": "UDPv6"} -%}
{%- set receiving_roles = ["t-tsc", "t-tsc-p", "t-tsc-a"] -%}

{#- A name on one line: every line break in it becomes a space. -#}
{%- macro one_line(name) -%}
  {{- ((name ~ "|").splitlines() | join(" "))[:-1] -}}
{%- endmacro -%}

{%- macro line(text="") -%}
  {{- text ~ "\n" -}}
{%- endmacro -%}

{#- One option; an empty value writes nothing, zero is a value. -#}
{%- macro option(name, value) -%}
  {%- if value is not none and value ~ "" != "" -%}
    {{- line(name ~ " " ~ value) -}}
  {%- endif -%}
{%- endmacro -%}

{%- set clocks = device.timing_clocks.select_related("domain", "device").order_by("domain__name") -%}

{#- Clocks that are left out, each with the reason. -#}
{%- for clock in clocks -%}
  {%- set reasons = [] -%}
  {%- if clock.status not in statuses -%}
    {%- set reasons = reasons + ["its status is " ~ clock.get_status_display()] -%}
  {%- endif -%}
  {%- if clock.domain.profile not in profiles -%}
    {%- set reasons = reasons + ["its profile is " ~ clock.domain.get_profile_display()] -%}
  {%- endif -%}
  {%- if reasons -%}
    {{- line("# Left out: clock " ~ one_line(clock.device) ~ ", domain " ~ one_line(clock.domain)
             ~ ", because " ~ reasons | join(" and ")) -}}
  {%- endif -%}
{%- endfor -%}

{%- for clock in clocks if clock.status in statuses and clock.domain.profile in profiles -%}
  {%- set domain = clock.domain -%}
  {%- set unicast = domain.profile == "g8275-2" -%}
  {%- set ports = clock.ports.select_related("interface").order_by("interface__name", "pk") -%}
  {#- Everything the loops below read about the sources is read here at once, and not port by port. -#}
  {%- if unicast -%}
    {%- set ports = ports.prefetch_related("sources__upstream__ip_address", "sources__upstream__interface",
                                           "sources__upstream__clock__device", "sources__upstream__clock__domain") -%}
  {%- endif -%}
  {%- set table_ids = {} -%}

  {{- line("# Clock " ~ one_line(clock.device) ~ ", domain " ~ one_line(domain)
           ~ ": save this section as a separate file") -}}
  {{- line("[global]") -}}
  {{- option("domainNumber", domain.domain_number) -}}
  {{- option("dataset_comparison", "G.8275.x") -}}
  {{- option("network_transport", transports[domain.transport]) -}}
  {{- option("delay_mechanism", domain.delay_mechanism | upper) -}}
  {{- option("clockClass", clock.clock_class) -}}
  {{- option("clockAccuracy", clock.clock_accuracy_hex) -}}
  {{- option("offsetScaledLogVariance", clock.offset_scaled_log_variance_hex) -}}
  {{- option("priority1", clock.priority1) -}}
  {{- option("priority2", clock.priority2) -}}
  {{- option("G.8275.defaultDS.localPriority", clock.local_priority) -}}
  {%- if clock.role in receiving_roles -%}
    {{- option("clientOnly", 1) -}}
  {%- elif clock.role == "t-tc" -%}
    {{- option("clock_type", "E2E_TC") -}}
  {%- endif -%}
  {%- if unicast -%}
    {{- option("inhibit_multicast_service", 1) -}}
    {{- option("unicast_listen", 1) -}}
    {{- option("hybrid_e2e", 1) -}}
  {%- endif -%}

  {#- One table for each receiving port that has at least one upstream address. -#}
  {%- if unicast -%}
    {%- for port in ports -%}
      {%- set addresses = [] -%}
      {%- for source in port.sources.all() | sort(attribute="rank") -%}
        {%- if source.upstream.ip_address -%}
          {%- set address = source.upstream.ip_address.address -%}
          {%- set entry = "UDPv" ~ address.version ~ " " ~ address.ip -%}
          {%- if entry not in addresses -%}
            {%- set _ = addresses.append(entry) -%}
          {%- endif -%}
        {%- endif -%}
      {%- endfor -%}
      {%- if addresses -%}
        {%- set _ = table_ids.update({port.pk: table_ids | length + 1}) -%}
        {{- line() -}}
        {{- line("[unicast_master_table]") -}}
        {{- option("table_id", table_ids[port.pk]) -}}
        {{- option("logQueryInterval", 2) -}}
        {%- for entry in addresses -%}
          {{- line(entry) -}}
        {%- endfor -%}
      {%- endif -%}
    {%- endfor -%}
  {%- endif -%}

  {%- for port in ports -%}
    {{- line() -}}
    {{- line("[" ~ one_line(port.interface.name) ~ "]") -}}
    {{- option("serverOnly", 1 if port.master_only else 0) -}}
    {%- if clock.role != "t-tc" -%}
      {{- option("G.8275.portDS.localPriority", port.local_priority) -}}
    {%- endif -%}
    {%- if domain.transport == "ethernet" -%}
      {{- option("ptp_dst_mac", (port.multicast_address or "") | replace("-", ":")) -}}
    {%- endif -%}
    {{- option("logAnnounceInterval", port.log_announce_interval) -}}
    {{- option("logSyncInterval", port.log_sync_interval) -}}
    {{- option("logMinDelayReqInterval", port.log_min_delay_req_interval) -}}
    {{- option("delayAsymmetry", port.delay_asymmetry_ns) -}}
    {%- if unicast -%}
      {{- option("unicast_master_table", table_ids.get(port.pk)) -}}
      {%- for source in port.sources.all() | sort(attribute="rank") if not source.upstream.ip_address -%}
        {{- line("# Source of rank " ~ source.rank ~ " is not in a table: upstream port "
                 ~ one_line(source.upstream) ~ " has no IP address") -}}
      {%- endfor -%}
    {%- endif -%}
  {%- endfor -%}
  {%- if not loop.last -%}
    {{- line() -}}
  {%- endif -%}
{%- endfor -%}
```

## What is written

| Plugin field | Option of ptp4l | Section |
| --- | --- | --- |
| `domain_number` | `domainNumber` | `[global]` |
| `profile` | `dataset_comparison`, always `G.8275.x` | `[global]` |
| `transport` | `network_transport`: `L2`, `UDPv4` or `UDPv6` | `[global]` |
| `delay_mechanism` | `delay_mechanism`, always `E2E` | `[global]` |
| `clock_class` | `clockClass` | `[global]` |
| `clock_accuracy` | `clockAccuracy`, with `0x` | `[global]` |
| `offset_scaled_log_variance` | `offsetScaledLogVariance`, with `0x` | `[global]` |
| `priority1`, `priority2` | `priority1`, `priority2` | `[global]` |
| `local_priority` of the clock | `G.8275.defaultDS.localPriority` | `[global]` |
| `role` | `clientOnly 1` for a T-TSC, T-TSC-P or T-TSC-A; `clock_type E2E_TC` for a T-TC | `[global]` |
| `master_only` | `serverOnly`: `1` for yes, `0` for no | the interface |
| `local_priority` of the port | `G.8275.portDS.localPriority`; left out for a T-TC | the interface |
| `multicast_address` | `ptp_dst_mac`, with colons; only with `L2` | the interface |
| `log_announce_interval` | `logAnnounceInterval` | the interface |
| `log_sync_interval` | `logSyncInterval` | the interface |
| `log_min_delay_req_interval` | `logMinDelayReqInterval` | the interface |
| `delay_asymmetry_ns` | `delayAsymmetry` | the interface |
| `ip_address` of the upstream ports | one line per address, only under G.8275.2 | `[unicast_master_table]` |

An empty field is left out, so that the default of `ptp4l` applies. The value 0 is written.

Under G.8275.2 the template also writes `inhibit_multicast_service 1`, `unicast_listen 1` and
`hybrid_e2e 1` in `[global]`. The example configuration for G.8275.2 that comes with linuxptp 4.2
sets the same three options.

### Ranks and local priorities

`ptp4l` chooses the source of a clock with its best-master algorithm. The rank of a source is not passed
to it. Under G.8275.2 the addresses of a table stand in the order of the ranks, but the file does not say
that this order is a preference.

What the plan can pass on is the `local_priority` of the receiving ports. The template always writes it, except
for a T-TC: the plugin fills an empty local priority of a port with 128 under both profiles. As long as you
change nothing, all ports of a clock have the same value, and the file prefers none of its sources.

So give the receiving ports of a clock local priorities that match the ranks. **`ptp4l` prefers the lower
value**, so the port of rank 1 gets the lowest. This is how linuxptp 4.2 compares them (function `telecom_dscmp`
in the file `telecom.c` of its source code). Keep in mind:

- The local priority is compared after the class, accuracy, variance and `priority2` of the grandmasters. It
  decides only between sources that are equal in these.
- There is one value for each port. It cannot tell two sources on the same port apart.
- **Make primary** and other changes of ranks do not change local priorities. Adjust them as well and render
  the file again.

### Grandmasters

The file holds the `clock_class` of the plan as a fixed value, for example 6 for a T-GM that is locked to its
reference. A T-GM that loses its reference has to announce [another class](models.md#clockclass). Neither the
plugin nor the template changes the class then.

**Do not use the file on a grandmaster as it is.** First make sure that something on the device changes the
announced class when the reference is lost and when it returns. Otherwise the grandmaster can go on
announcing the class of the file, and other clocks can go on following it. Check in the manual of your version
how the class is changed while `ptp4l` is running. The same holds for every other clock with a reference of its
own.

### Order of the sections

1. A comment line that names the clock and its domain.
2. `[global]`.
3. Under G.8275.2, one `[unicast_master_table]` for each receiving port with at least one upstream
   address. It holds `table_id`, `logQueryInterval 2` and one line per source in the order of the
   ranks. An address that several sources share is written once.
4. One section per port, headed by the name of its interface. Under G.8275.2 the section names its
   table with `unicast_master_table`.

Ports are written in the order in which NetBox sorts interface names: `eth2` comes before `eth10`.
The `table_id` counts from 1 in the same order.

### Comments

- A clock with the status Decommissioning, or with a profile other than G.8275.1 and G.8275.2, is
  left out. The output then starts with one line for each such clock that says why.
- Under G.8275.2, a source whose upstream port has no IP address cannot be in a table. The section
  of the receiving port then has a comment line for it. A receiving port without any upstream
  address has no table.
- A line break in a name is written as a space, so that a name never adds a line to the file.

A device without a clock gives an empty output.

## Example

The device `edge1` has the planned T-BC-P of the domain `Metro` with the profile G.8275.2, domain
number 44 and UDP over IPv4. It receives on `eth1` from two clocks and sends on `eth2`. The upstream
port of the source with rank 2 has no IP address yet.

```ini
# Clock edge1, domain Metro: save this section as a separate file
[global]
domainNumber 44
dataset_comparison G.8275.x
network_transport UDPv4
delay_mechanism E2E
clockClass 248
clockAccuracy 0xFE
offsetScaledLogVariance 0xFFFF
priority1 128
priority2 128
G.8275.defaultDS.localPriority 128
inhibit_multicast_service 1
unicast_listen 1
hybrid_e2e 1

[unicast_master_table]
table_id 1
logQueryInterval 2
UDPv4 192.0.2.1

[eth1]
serverOnly 0
G.8275.portDS.localPriority 128
logAnnounceInterval 0
logSyncInterval -4
logMinDelayReqInterval -4
unicast_master_table 1
# Source of rank 2 is not in a table: upstream port gm2 (Metro) eth1 has no IP address

[eth2]
serverOnly 1
G.8275.portDS.localPriority 128
```

## Options the plan does not hold

The template writes only the options listed above. Some settings depend on the host, and you have to add them
yourself. Check the names and the meaning in the manual of your version:

- **Several files on one host.** When several instances of `ptp4l` run on one host, each may need a socket address of
  its own. Look for `uds_address`.
- **Ports on several hardware clocks.** When the ports of a boundary clock do not share one hardware clock,
  `ptp4l` may need to be told so. Look for `boundary_clock_jbod`. The plan does not hold which hardware clock a port uses.

## Limits

- **Permissions.** NetBox's own page and REST action that render a config template show what the
  template reads, whatever rows the user may view. A user who may render the configuration of a
  device therefore sees its clocks, ports and sources, and the addresses of the upstream ports,
  also without the view permission for them. See [Permissions](permissions.md).
- **Members of a virtual chassis.** The template writes the clocks of the rendered device, with all
  their ports, also those on interfaces of other members. Two ports of one clock whose interfaces
  have the same name on two members give two sections with the same heading.
- **IPv6.** The example configurations of linuxptp 4.2 show address lines with IPv4 addresses only.
  The template writes an IPv6 address in the same form, as `UDPv6` and the address. This form has
  not been confirmed.
- **SyncE.** The template writes no SyncE settings.
- **Other programs.** There is no template for `ts2phc`, because the plan does not hold its pin and
  receiver settings, and none for routers, because their syntax belongs to each vendor.
