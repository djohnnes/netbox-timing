# Models and fields

The plugin has four models. They hold the planned state and no measured values. A field is optional
and empty at first unless the tables say otherwise. The values in `code` are the stored values; CSV
files and the REST API use them.

All four models have tags, custom fields, a change log and a journal.

## Timing domain

A set of clocks that work with one profile and one domain number. A domain is shown by its name.

| Field | Values | Notes |
| --- | --- | --- |
| `name` | text, up to 100 characters | Required and unique. Upper and lower case differ. |
| `tenant` | a tenant | |
| `profile` | see [Profiles](#profiles) | Required. |
| `domain_number` | 0 to 255 | Required. Several domains may have the same number, because separate networks do. |
| `transport` | `ethernet`, `udp-ipv4`, `udp-ipv6` | Required. Shown as Ethernet, UDP over IPv4 and UDP over IPv6. |
| `delay_mechanism` | `e2e`, `p2p` | Required. E2E is delay request-response, P2P is peer delay. |
| `network_limit_ns` | 1 to 2147483647 | Only for G.8275.1, together with the next field. Used by the [budget](budget-and-warnings.md). |
| `dynamic_allowance_ns` | 1 to 2147483647 | Smaller than the network limit. |
| `synce_option` | `option-1`, `option-2` | The networking option of G.781. It decides which quality levels exist. |
| `description`, `comments`, `owner` | as in NetBox | |

### Profiles

| Profile | Shown as | Domain number | Transport | Delay mechanism |
| --- | --- | --- | --- | --- |
| `g8275-1` | G.8275.1 | 24 to 43, default 24 | Ethernet | E2E |
| `g8275-2` | G.8275.2 | 44 to 63, default 44 | UDP over IPv4 or IPv6 | E2E |
| `g8265-1` | G.8265.1 | 4 to 23, default 4 | UDP over IPv4 or IPv6 | E2E |
| `enterprise` | Enterprise (RFC 9760) | any | UDP over IPv4 or IPv6 | E2E |
| `ieee1588-e2e` | IEEE 1588 end-to-end | any | any | E2E |
| `ieee1588-p2p` | IEEE 1588 peer-to-peer | any | any | P2P |
| `ieee1588-ha` | IEEE 1588 high accuracy | any | any | any |
| `smpte-2059-2` | SMPTE ST 2059-2 | any | any | any |
| `ieee-c37-238` | IEEE C37.238 | any | any | any |
| `ieee-802-1as` | IEEE 802.1AS | any | any | any |

The form offers the default domain number of the chosen profile. The REST API and the CSV import need
the number.

G.8275.1 also allows PTP over OTN, MTN and FlexE. Record such a domain with the transport
`ethernet`. The encapsulation of a single link is not recorded.

## Clock

One PTP clock. A device has at most one clock per domain. A clock is shown as
`<device> (<domain>)`. For a device without a name, the text NetBox shows for it is used.

| Field | Values | Notes |
| --- | --- | --- |
| `device` | a device | Required. |
| `domain` | a timing domain | Required. |
| `status` | `planned`, `active`, `decommissioning` | A new clock is planned. |
| `role` | see [Roles](#roles) | Required. |
| `slave_only` | yes or no | No at first. Yes only for the role `ordinary`; the telecom slave roles are slave only by definition. |
| `primary_reference` | `prtc-a`, `prtc-b`, `eprtc`, `gnss`, `other` | The clock's own time reference. Empty when the clock follows another PTP clock. |
| `clock_class` | 0 to 255 | See [clockClass](#clockclass). |
| `clock_accuracy` | 0 to 255 | Shown as `0x21`. |
| `offset_scaled_log_variance` | 0 to 65535 | Shown as `0x4E5D`. |
| `priority1`, `priority2` | 0 to 255 | The lower value is preferred. |
| `local_priority` | 1 to 255 | Used by the clock itself and not transmitted. Only for G.8275.1 and G.8275.2. |
| `performance_class` | `A`, `B`, `C`, `D` | See rule 4 on the page [Rules](rules.md#clocks). |
| `holdover_spec` | text, up to 200 characters | Free text, for example "1.5 µs for 4 h". |
| `description`, `comments`, `owner` | as in NetBox | |

The references are shown as PRTC-A, PRTC-B, ePRTC, GNSS and Other. `gnss` is satellite timing without
a stated PRTC class.

Forms and CSV files take `clock_accuracy` and `offset_scaled_log_variance` in decimal or with `0x`.
The REST API and the filters take integers only. REST and GraphQL answer with integers.

### Roles

| Profile | Roles |
| --- | --- |
| G.8275.1 | `t-gm`, `t-bc`, `t-tsc`, `t-tc` |
| G.8275.2 | `t-gm`, `t-bc-p`, `t-bc-a`, `t-tsc-p`, `t-tsc-a` |
| G.8265.1 | `packet-master`, `packet-slave` |
| all others | `grandmaster`, `ordinary`, `boundary`, `transparent` |

- A telecom grandmaster (T-GM) is the source of time for the other clocks.
- A telecom boundary clock (T-BC) takes time on one port and passes it on through others.
- A telecom time slave clock (T-TSC) only takes time.
- A telecom transparent clock (T-TC) forwards PTP messages and corrects for the time they spend in it.
- T-BC-P and T-TSC-P are the forms for partial timing support, where not every node on the way takes
  part in PTP.
- T-BC-A and T-TSC-A are the forms for assisted partial timing support. A local time reference is the
  main source there, and PTP backs it up.
- A packet master and a packet slave are the clocks of the frequency profile G.8265.1.
- `grandmaster` means an ordinary or boundary clock that the plan uses as the start of the chain. In
  IEEE 1588, grandmaster is a state and not a type of clock.

The roles are shown as T-GM, T-BC, T-TSC, T-TC, T-BC-P, T-BC-A, T-TSC-P, T-TSC-A, Packet master,
Packet slave, Grandmaster, Ordinary, Boundary and Transparent.

### clockClass

The six fields from `clock_class` to `local_priority` hold the values planned for normal operation. A
clock changes its class itself in holdover; that is not recorded. Under G.8275.1 and G.8275.2 the
classes mean:

| clockClass | Meaning |
| --- | --- |
| 6 | T-GM connected to a PRTC in locked mode |
| 7 | T-GM in holdover, within specification |
| 140, 150, 160 | T-GM in holdover, out of specification, traceable to a category 1, 2 or 3 frequency source |
| 135 | T-BC in holdover, within specification |
| 165 | T-BC in holdover, out of specification |
| 248 | T-GM or T-BC in free run |
| 255 | T-TSC |

### Values that are filled

Under G.8275.1, G.8275.2 and G.8265.1 the plugin fills the six fields when they are empty and this
table gives a value:

| Role | clockClass | clockAccuracy | offsetScaledLogVariance | priority1 | priority2 | localPriority |
| --- | --- | --- | --- | --- | --- | --- |
| T-GM with PRTC-A | 6 | 0x21 | 0x4E5D | 128 | 128 | 128 |
| T-GM with PRTC-B | 6 | 0x21 | 0x4932 | 128 | 128 | 128 |
| T-GM with ePRTC | 6 | 0x20 | 0x448D | 128 | 128 | 128 |
| T-GM with another reference or none | – | – | – | 128 | 128 | 128 |
| T-BC, T-BC-P, T-BC-A | 248 | 0xFE | 0xFFFF | 128 | 128 | 128 |
| T-TSC, T-TSC-P, T-TSC-A | 255 | 0xFE | 0xFFFF | 128 | 255 | 128 |
| Packet slave | 255 | – | – | – | – | – |
| Packet master, T-TC | – | – | – | – | – | – |

The values come from these editions:

| Profile | Edition | Place |
| --- | --- | --- |
| G.8275.1 | 02/2026 | clauses 6.3.3 to 6.3.5 and Table A.1 |
| G.8275.2 | 02/2026 | clauses 6.7.3 to 6.7.7 and Tables 4 and A.1 |
| G.8265.1 | 11/2022 with Amendment 1 of 08/2024 | Table A.1 |

Other editions have not been compared. Compare the accuracy and the variance with the data sheet of the
grandmaster before you rely on them. You can change both for a T-GM. When they differ from the table, the warning [Unusual quality values](budget-and-warnings.md#warnings) says so.

A value that is not empty is never overwritten. After a change of the role or the reference, empty the
fields that are to be filled again. For the other profiles nothing is filled.

## Timing port

One interface on which a clock speaks PTP, with or without SyncE. A port is shown as
`<clock> <interface>`. Any interface of a device can carry a port, and clocks of different domains
may use the same interface.

| Field | Values | Notes |
| --- | --- | --- |
| `clock` | a clock | Required. The port is deleted with its clock. |
| `interface` | an interface | Required. |
| `master_only` | yes or no | Required, without a default. Yes when the port only sends time, no when it may also receive it. |
| `local_priority` | 1 to 255 | Only for G.8275.1 and G.8275.2, where an empty value becomes 128. It ranks what is received on this port. `ptp4l` prefers the lower value. |
| `ip_address` | an IP address | Only for the two UDP transports. The address with which the port sends and receives PTP. |
| `multicast_address` | `01-80-C2-00-00-0E`, `01-1B-19-00-00-00` | Only for G.8275.1. |
| `log_announce_interval` | −128 to 127 | The base-2 logarithm of the interval in seconds: −3 is 8 messages per second. |
| `log_sync_interval` | −128 to 127 | As above. |
| `log_min_delay_req_interval` | −128 to 127 | As above. Only with E2E. |
| `log_min_pdelay_req_interval` | −128 to 127 | As above. Only with P2P. |
| `delay_asymmetry_ns` | −2147483648 to 2147483647 | The correction configured on the port. Positive when the path from the timeTransmitter to the timeReceiver is the longer one. |
| `synce_enabled` | yes or no | No at first. |
| `synce_ql_out` | see [Quality levels](#quality-levels) | The level the port is planned to send. |
| `synce_ql_in_expected` | see [Quality levels](#quality-levels) | The lowest level the plan accepts on this port. |

The add form offers yes for `master_only` when the clock is a T-GM or packet master. For a T-BC,
T-BC-P, T-BC-A or `boundary` clock it offers neither, because the value differs from port to port. For
all other roles it offers no. A copied port brings its own value, which takes the place of the offer until
you choose another clock.

Under G.8275.1 empty intervals are filled on save: announce −3, sync −4, delay request −4.

### Quality levels

The names are those of ITU-T G.781. The levels of each option, best first, with the stored values:

- **Option 1:** ePRTC `eprtc`, PRTC `prtc`, ePRC `eprc`, PRC `prc`, SSU-A `ssu-a`, SSU-B `ssu-b`,
  eSEC `esec`, SEC `sec`, DNU `dnu`.
- **Option 2:** ePRTC `eprtc`, PRTC `prtc`, ePRC `eprc`, PRS `prs`, STU `stu`, ST2 `st2`, TNC `tnc`,
  ST3E `st3e`, eSEC `esec`, ST3 `st3`, SMC `smc`, PROV `prov`, DUS `dus`.

DNU and DUS say that the signal must not be used for synchronization. The operator can give PROV
another place in the order, so a comparison with PROV is not judged. ST4 is left out, and option 3
networks are not covered.

## Timing source

One planned upstream of a clock. The sources of a clock, ordered by rank, are its source plan. A source
is shown as `<clock> rank <n>`.

| Field | Values | Notes |
| --- | --- | --- |
| `clock` | a clock | Required. The clock that receives. The source is deleted with it. |
| `rank` | 1 to 2147483647 | Required, unique for the clock. 1 is the primary source, higher ranks are fallbacks. |
| `port` | a timing port | Required. The receiving port. The source is deleted with it. |
| `upstream` | a timing port | Required. The sending port on the next PTP clock towards the grandmaster. |
| `link_time_error_ns` | 0 to 2147483647 | The constant time error left on this link after the asymmetry correction. Empty when it is not known. |

- Two sources of a clock may name the same port and the same upstream port.
- A transparent clock is a clock of the plan. Enter it as a hop with a source of its own.
- A clock with a primary reference uses that reference before its PTP sources.
