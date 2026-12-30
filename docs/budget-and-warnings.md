# Budget and warnings

Budget results and warnings are computed when you open a page or read the tree action. They are not
stored and never refuse an input.

## Time-error budget

The budget is a planning figure for normal operation. It adds the limits of the standards and not
measured values. Holdover and rearrangements are not part of it.

A clock is judged when its domain has the profile G.8275.1 and both limits, `network_limit_ns` and
`dynamic_allowance_ns`. A domain without them, or with another profile, has no budget result.

### The sum

The constant time error of a clock is the sum over its primary chain of

- the accuracy of the reference at the end of the chain:

    | Reference | Accuracy |
    | --- | --- |
    | PRTC-A | 100 ns |
    | PRTC-B | 40 ns |
    | ePRTC | 30 ns |

- the limit of each clock on the chain, the judged clock included and a T-GM left out:

    | Performance class | Limit |
    | --- | --- |
    | A | 50 ns |
    | B | 20 ns |
    | C | 10 ns |

- `link_time_error_ns` of each rank 1 source on the chain.

A T-BC with its own reference at the end of a chain counts its own limit as well. A clock with the
status Decommissioning counts on the chain of another clock as any other clock.

The sum may be at most `network_limit_ns` minus `dynamic_allowance_ns`. With the offered values 1100
and 200 that is 900 ns.

The plugin keeps nothing back for holdover and rearrangements, and the offered values contain nothing for
them either. If the plan needs such a reserve, enter a lower `network_limit_ns`.

**Example.** A T-GM with a PRTC-A is followed by two T-BC of class B and a T-TSC of class B. Each of
the three links has 10 ns. The sum for the T-TSC is 100 + 3 × 20 + 3 × 10 = 190 ns. Of 900 ns, 710 ns
remain.

### The basis

The sum is based on G.8271.1 Appendix V and differs from it in two points. A separate T-GM adds nothing,
because it is taken as built into its reference. A judged T-TSC adds its own limit, while the example of
the appendix counts it with the end application.

1100 ns is the network limit at reference point C of G.8271.1, and 200 ns is the dynamic error in its
example budget. G.8271.1 also has limits of 600 ns and 100 ns for more demanding networks. Enter those
by hand, with an allowance that suits them.

### The result

| Result | Meaning |
| --- | --- |
| Within budget | The sum and what remains are shown. Every link error is known. |
| Within budget, N links unknown | The same, but the errors of N links are missing from the sum, so the real sum can be larger. |
| Over budget | The sum is shown, and "over by N ns". |
| Not judged | Every reason is listed. |

A clock is not judged when

- a clock on its chain other than a T-GM has no performance class;
- a clock on its chain has class D, because its constant time error is for further study in G.8273.2;
- the reference at the end of the chain is `gnss` or `other`;
- the chain does not reach a reference;
- the clock itself has the status Decommissioning;
- you may not view a part of the chain. The reason is then "Part of the chain is not visible to you".

An unknown link error counts as 0. The result then says how many links are missing from the sum. A clock
that is within its budget only without them is not shown in green but in yellow, with their number beside
the words. In the [REST answer for the timing tree](api.md) its state is `within` all the same, and
`missing_links` gives the number. GraphQL does not give the budget.

Where no clock on a page has a budget, the timing tree and the Timing tab of a device have no budget
column. When only some clocks of a device have one, the tab says for the others why there is none.

## Warnings

Warnings are shown on the page of the domain, in the timing tree, on the Timing tab of a device and in
the answer of the tree action. Only planned and active clocks are judged. For a warning about a source,
the status of the receiving clock decides.

Under **Concerns** each line gives one row the warning is about, with its kind and a link. For a source
these are the source with its rank, the receiving port and the upstream port.

| Warning | Code | Condition |
| --- | --- | --- |
| Equal grandmasters | `equal-grandmasters` | Two T-GM or `grandmaster` clocks of a domain have the same values in the fields the best-master algorithm compares. |
| Unusual quality values | `unusual-quality` | The accuracy or variance of a T-GM with a PRTC-A, PRTC-B or ePRTC differs from the [recommended value](models.md#values-that-are-filled). An empty value raises no warning. |
| SyncE missing | `synce-missing` | Under G.8275.1, `synce_enabled` is no on at least one port of a rank 1 source. |
| Hop without PTP | `hop-without-ptp` | Under G.8275.1, the cabling in NetBox does not connect the receiving interface of a rank 1 source to its upstream interface. |
| Quality level too low | `quality-too-low` | On a rank 1 source with SyncE on both ports, the upstream port sends a worse level than the receiving port expects. Empty values and PROV are not judged. |
| Budget exceeded | `budget-exceeded` | The clock is over its budget. |
| Moved in NetBox | `moved` | The interface or IP address of a port no longer satisfies rule 6 or 8, because it was changed elsewhere in NetBox. |

**Equal grandmasters.** Under G.8275.1 and G.8275.2 the compared fields are `clock_class`,
`clock_accuracy`, `offset_scaled_log_variance` and `priority2`. For a class of 127 or less the warning
says that this may be intended: if the local priorities are equal too, each clock follows the nearest T-GM. For the other profiles
`priority1` is compared as well. The warning says that the compared values prefer neither clock, and that
the ranks of the plan are not part of that comparison. A pair with an empty field is not judged. G.8265.1 is left out, because each slave ranks its masters itself.

**Hop without PTP.** NetBox follows patch panels, so they do no harm. An interface for which NetBox
knows no connected endpoint gets a line of its own with the kind "Hop not judged" in grey. A receiving interface connected
through a virtual circuit always gets this warning, also when the upstream port is at the other end, because
the network in between is not known to support timing. If the circuit has no other end in NetBox, the
interface is not judged.
