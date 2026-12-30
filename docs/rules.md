# Rules

The rules hold for every way of entering data: the forms, bulk edit, the CSV import and the REST API.
An input that breaks a rule is refused with a message, and nothing is stored. A form keeps what you
typed and shows the message. The REST API answers with status 400 and the message.

Some conditions are only [warnings](budget-and-warnings.md#warnings). They never refuse an input.

## What is checked for each profile

The role of a clock has to belong to the profile under all ten profiles. What else is checked
depends on the profile. The three ITU-T telecom profiles are checked in most detail.

| Profile | Domain number | Transport | Delay mechanism | Interval ranges | PTP attributes |
| --- | --- | --- | --- | --- | --- |
| `g8275-1` | yes | yes | yes | yes | by role |
| `g8275-2` | yes | yes | yes | yes | by role |
| `g8265-1` | yes | yes | yes | yes | by role |
| `enterprise` | no | yes | yes | yes | `local_priority` only |
| `ieee1588-e2e` | no | no | yes | no | `local_priority` only |
| `ieee1588-p2p` | no | no | yes | no | `local_priority` only |
| `ieee1588-ha` | no | no | no | no | `local_priority` only |
| `smpte-2059-2` | no | no | no | no | `local_priority` only |
| `ieee-c37-238` | no | no | no | no | `local_priority` only |
| `ieee-802-1as` | no | no | no | no | `local_priority` only |

"No" means that any value of the field is accepted. "`local_priority` only" means that this field has
to be empty and the other attributes are not checked. A `transparent` clock has all six attributes
empty.

## Domain

**Rule 1. The values match the profile.**

- Domain number, transport and delay mechanism are those of the [profile table](models.md#profiles).
- `profile`, `transport` and `delay_mechanism` cannot change while the domain has clocks.
- `network_limit_ns` and `dynamic_allowance_ns` are set together, only for G.8275.1, and the allowance
  is smaller than the limit.
- `synce_option` cannot change while a port of the domain has a quality level.

## Clocks

**Rule 2. The role belongs to the profile.** See the table of [roles](models.md#roles).

- `domain` and `device` cannot change while the clock has ports.
- A change of `role` or `slave_only` is refused when a port or source of the clock would then break
  rule 6 or 9, or when a source of another clock would break rule 9.
- Some roles need opposite values of `master_only`, for example a T-GM and a T-TSC-P under G.8275.2. To
  change between them, delete the ports first and enter them again.
- `slave_only` can be yes only for the role `ordinary`.

**Rule 3. The PTP attributes match the profile.** Empty values are filled first. A value that is
still empty then passes; rule 12 says which values an active clock needs.

| Profile and role | Allowed values |
| --- | --- |
| G.8275.1 and G.8275.2, all roles except T-TC | `priority1` is 128 |
| T-GM | `clock_class` 6, 7, 140, 150, 160 or 248 |
| T-BC under G.8275.1 | `clock_class` 135, 140, 150, 160, 165 or 248; accuracy 0xFE; variance 0xFFFF |
| T-BC-P, T-BC-A | `clock_class` 135, 165 or 248 |
| T-TSC under G.8275.1 | `clock_class` 255; accuracy 0xFE; variance 0xFFFF; `priority2` 255 |
| T-TSC-P, T-TSC-A | `clock_class` 255 or 248; `priority2` 255 |
| Packet master | `clock_class` 80 to 110 |
| Packet slave | `clock_class` 255 |
| T-TC, `transparent` | all six fields empty |
| G.8265.1 | all fields but `clock_class` empty |
| all other profiles and roles | `local_priority` empty; the rest is not checked |

A T-TSC-P or T-TSC-A may have class 248 when it has several ports. The number of ports is not checked.

**Rule 4. The performance class belongs to the role.**

| Role | Classes |
| --- | --- |
| T-BC, T-TSC | A, B, C, D |
| T-TC | A, B, C |
| T-BC-P, T-BC-A, T-TSC-P, T-TSC-A | A, B |
| all others | none |

**Rule 5. Only some roles have a primary reference.** These are T-GM, T-BC, T-BC-A, T-TSC-A, packet
master, `grandmaster`, `ordinary` and `boundary`. A clock with `slave_only` has none.

A device has at most one clock per domain.

## Ports

**Rule 6. Interface and direction fit the clock.**

- The interface belongs to the clock's device or to a member of the same virtual chassis.
- An interface carries at most one port per domain.
- `master_only` is no for T-TSC, T-TSC-P, T-TSC-A, packet slave, T-TC, `transparent` and slave-only
  clocks.
- `master_only` is yes for a T-GM under G.8275.2 and for a packet master.
- `master_only` cannot become yes while the port is the receiving port of a source.
- A T-TSC has one port.

**Rule 7. The message intervals match the profile.**

| Profile | Announce | Sync | Delay request |
| --- | --- | --- | --- |
| G.8275.1 | −3 | −4 | −4 |
| G.8275.2 | −3 to 0 | −7 to 0 | −7 to 0 |
| G.8265.1 | −3 to 4 | −7 to 4 | −7 to 4 |
| Enterprise (RFC 9760) | 0 | −7 to 7 | −7 to 7 |
| all others | not checked | not checked | not checked |

`log_min_pdelay_req_interval` is set only with P2P, and `log_min_delay_req_interval` only with E2E.

**Rule 8. Address and quality levels fit.**

- `ip_address` is set only for the two UDP transports. It is assigned to an interface of the clock's
  device or of a member of its virtual chassis, and has the address family of the transport.
- The quality levels are set only when `synce_enabled` is yes and the domain has a `synce_option`. They
  are levels of that option.
- `multicast_address` is set only for G.8275.1, and `local_priority` only for G.8275.1 and G.8275.2.

## Sources

**Rule 9. A source joins a receiving and a sending port.**

- The receiving port belongs to the clock and is not `master_only`.
- The upstream port belongs to another clock of the same domain.
- A T-GM, packet master or `grandmaster` has no sources.
- A T-TSC, T-TSC-P, T-TSC-A, packet slave or slave-only clock is never an upstream.

**Rule 10. The rank 1 sources form no loop.** Following them never leads back to the start. This
also counts the sources of clocks with a primary reference. Fallback sources may point at each other,
as they do in a ring. A clock with a reference and only a backup source can have that source with
rank 2.

**Rule 11. Some fields are fixed.** The `clock` of a source cannot change. The `clock` and the
`interface` of a port cannot change while a source uses the port, at either end.

A rank is unique for the clock. A write that gives a source a rank in use at that moment is refused.
A bulk write can move ranks up or down, but cannot exchange the ranks of two sources. Use
[Make primary](pages.md#make-primary) for that.

## Active clocks

**Rule 12. An active clock has a supply.** A clock can be active only when

- it has a primary reference, or a rank 1 source whose upstream clock is active;
- a T-GM or packet master has a primary reference;
- a T-GM has `clock_class`, `clock_accuracy` and `offset_scaled_log_variance`, and a packet master has
  `clock_class`.

A `grandmaster` needs neither a reference nor a source, because it may run free. The rule is checked
again when an active clock or its rank 1 source changes.

**Rule 13. An active clock keeps its supply.**

- A clock cannot leave the status active while it is the upstream of the rank 1 source of an active
  clock without a primary reference.
- The rank 1 source of such an active clock, and the receiving port of that source, cannot be
  deleted. They can go together with their own clock.

## Deletion

These rows are protected:

- a device, interface, IP address, tenant or owner that the plan uses;
- a domain with clocks;
- a port that is the upstream of a source of another clock, and the clock of that port.

To delete a whole plan:

1. Delete the sources with rank 2 and higher.
2. Delete all clocks in one bulk delete, or one by one from the far ends towards the grandmaster. Their
   ports and rank 1 sources go with them.
3. Delete the domain.

A bulk delete of clocks or ports takes the downstream rows first. When one row of the selection cannot
be deleted, nothing is deleted.

The REST API answers with status 409 when a protected row is in use, and with status 400 when
rule 13 refuses the deletion.

## Bulk changes

Bulk edit, a bulk update over REST and a CSV file that updates rows are judged row by row. The plugin
stores the rows in an order that suits the rules, whatever their names are:

- Clocks that become active follow their upstream clock, and clocks that leave the status active follow
  the clocks they supply.
- Rank 1 sources are stored from the top of their new chain down.
- A row that gives up a name, a device, an interface or a rank is stored before the row that takes it.

When one row cannot be stored, nothing is stored. Three changes are refused in every order, because no
order keeps the rules on the way: two rows that exchange a name, a device, an interface or a rank; an
active clock without a reference that gets another rank 1 source by a change of ranks; and a change of
the profile, transport or delay mechanism of a domain with clocks. Make primary does the second of them.
The answer of the REST API lists the rows in the order of the request.

## Messages

These are the messages of the rules. Words in `<>` stand for the values of the row.

| Rule | Message |
| --- | --- |
| 1 | `The profile <profile> allows the domain numbers <lowest> to <highest>.` |
| 1 | `The profile <profile> allows only this transport: <allowed>.` |
| 1 | `The profile <profile> allows only this delay mechanism: <allowed>.` |
| 1 | `The profile cannot change while the domain has clocks.` |
| 1 | `The transport cannot change while the domain has clocks.` |
| 1 | `The delay mechanism cannot change while the domain has clocks.` |
| 1 | `The profile <profile> has no time-error budget, so this field has to be empty.` |
| 1 | `The network limit and the dynamic allowance are set together.` |
| 1 | `The dynamic allowance has to be smaller than the network limit.` |
| 1 | `The SyncE option cannot change while a port of the domain has a quality level.` |
| unique clock | `The device already has a clock in this domain.` |
| 2 | `The profile <profile> does not have the role <role>.` |
| 2 | `Only a clock with the role Ordinary can be set to slave only.` |
| 2 | `The domain cannot change while the clock has ports.` |
| 2 | `The device cannot change while the clock has ports.` |
| 2 | `Every port of such a clock is master only, but a port of this clock is not.` |
| 2 | `No port of such a clock is master only, but a port of this clock is.` |
| 2 | `Such a clock has one port only, but this clock has several.` |
| 2 | `Such a clock has no sources, but this clock has.` |
| 2 | `Such a clock is never an upstream, but another clock has this one as a source.` |
| 3 | `Under the profile <profile>, the role <role> allows only: <allowed>.` |
| 3 | `Under the profile <profile>, this field has to be empty for the role <role>.` |
| 4 | `The role <role> allows only the performance classes <allowed>.` |
| 4 | `The role <role> has no performance class.` |
| 5 | `A slave-only clock has no primary reference.` |
| 5 | `The role <role> has no primary reference.` |
| 6 | `The clock already has a port on this interface.` |
| 6 | `Another clock of the same domain already has a port on this interface.` |
| 6 | `The interface belongs neither to the device of the clock nor to a member of its virtual chassis.` |
| 6 | `A port of a slave-only clock cannot be master only.` |
| 6 | `A port of a clock with the role <role> cannot be master only.` |
| 6 | `A port of a clock with the role <role> has to be master only under <profile>.` |
| 6 | `The port cannot be master only while it is the receiving port of a source.` |
| 6 | `A clock with the role <role> has one port only.` |
| 7 | `Under <profile> the value has to be <low>.` |
| 7 | `Under <profile> the value has to be from <low> to <high>.` |
| 7 | `This interval is not used with the delay mechanism <mechanism>.` |
| 8 | `A port has an IP address only with a UDP transport.` |
| 8 | `The IP address is assigned neither to an interface of the clock's device nor to one of a member of its virtual chassis.` |
| 8 | `The transport <transport> needs an IPv<version> address.` |
| 8 | `A quality level needs SyncE to be enabled on the port.` |
| 8 | `A quality level needs a SyncE option on the domain.` |
| 8 | `<option>, the SyncE option of the domain, does not have this quality level.` |
| 8 | `A port has no local priority under <profile>.` |
| 8 | `A port has no multicast address under <profile>.` |
| 9 | `The receiving port has to belong to the clock of the source.` |
| 9 | `A port that is master only cannot receive time.` |
| 9 | `The upstream port has to belong to another clock.` |
| 9 | `The upstream port has to belong to a clock of the same domain.` |
| 9 | `A clock with the role <role> has no sources.` |
| 9 | `A clock with the role <role> cannot be an upstream.` |
| 9 | `A slave-only clock cannot be an upstream.` |
| 10 | `This source would close a loop: the rank 1 sources of the upstream clock lead back to the clock itself.` |
| 11 | `The clock of a source cannot change.` |
| 11 | `The clock cannot change while a source uses the port.` |
| 11 | `The interface cannot change while a source uses the port.` |
| unique rank | `Another source of the clock already has rank <rank>.` |
| 12 | `An active clock needs a primary reference or a rank 1 source.` |
| 12 | `The upstream clock of the rank 1 source is not active.` |
| 12 | `An active <role> needs a primary reference.` |
| 12 | `An active <role> needs a value for <field>.` |
| 12 | `The clock of this source is active and has to stay supplied.` |
| 13 | `The clock cannot leave the active status, because it is the rank 1 upstream of <count> active clocks without a primary reference.` |
| 13 | `The rank 1 source of an active clock without a primary reference cannot be deleted, and neither can its receiving port. Make another source primary or take the clock out of the active status first.` |
