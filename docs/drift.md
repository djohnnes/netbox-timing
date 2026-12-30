# Drift check

The page `drift/` below a domain compares the observed states of PTP ports with the plan. Upload a JSON
file or paste its text. The page shows an example with one entry. The size is limited like any upload to
NetBox. Nothing is stored.

The plugin comes without a collector: nothing in it fetches the data from the devices. You need a program of your own
for that. It has to write the form described under [Input](#input). For this it translates PTP port
identities into the names of devices and interfaces in NetBox, and port states into the four values of `state`.

## Input

The input is a list with one entry per PTP port:

```json
[
  {
    "device": "bc1",
    "interface": "eth1",
    "domain_number": 24,
    "state": "slave",
    "parent_device": "gm1",
    "parent_interface": "eth1"
  },
  {
    "device": "bc1",
    "interface": "eth2",
    "domain_number": 24,
    "state": "master"
  }
]
```

| Key | Value |
| --- | --- |
| `device` | Name of the device |
| `interface` | Name of the interface |
| `domain_number` | PTP domain number, an integer |
| `state` | `master`, `slave`, `passive` or `other` |
| `parent_device` | Name of the parent's device, only with the state `slave` and then required |
| `parent_interface` | Name of the parent's interface, only with the state `slave` and then required |

Entries with another domain number than that of the domain are ignored and counted. An interface is found
as in the [CSV import](csv.md#names-in-a-file): on the device first and then on the other members of its
virtual chassis.

The whole input is refused, and the message names the entry, when

- it is not a list of such entries;
- a key is missing or unknown, or a value has the wrong type;
- the `state` is unknown;
- an entry that is not `slave` has a parent;
- two entries have the same device, interface and domain number, or match the same port;
- the name of a device or interface fits several.

Only rows you may view count for the last two, see [Permissions](permissions.md#names).

## Result

A clock follows a source when an entry with the state `slave` names the receiving interface of the source
and, as parent, the interface of its upstream port. With several such entries the lowest rank counts.

Each active clock is in one of these groups:

| Group | Key in REST |
| --- | --- |
| Follows its rank 1 source | `primary` |
| Follows a fallback, with the rank | `fallback` |
| Follows a parent that is not in its source plan | `not_in_plan` |
| Has entries, but no port in the state `slave` | `no_slave_port` |
| Has no entries | `no_entries` |

Clocks with a primary reference, `grandmaster` clocks, transparent clocks and clocks that are planned or being
decommissioned are in none of them. They are not expected to report, so they are missing from "Have no entries"
as well, and the page says so. Entries for their ports are listed as not judged, with the reason.

The result also lists the entries whose device or interface is not in the plan. An entry for an interface
that is not a timing port is listed with them.

**Transparent clocks.** A transparent clock is never the PTP parent of another clock. When the upstream
clock of a source is transparent, the plugin follows the rank 1 sources of the transparent clocks to the
first clock that is not transparent, and compares the parent with that clock. When there is none, the
parent counts as not in the plan.

**Rows you may not view.** The check compares over all rows. Clocks and entries for rows you may not view
are left out of the result, and the result says so.
