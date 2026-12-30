# Pages and actions

The plugin adds one menu with the entries **Timing domains**, **Clocks**, **Ports** and **Sources**.
The pages are below `/plugins/timing/`: `domains/`, `clocks/`, `ports/` and `sources/`.

Each model has a list, a detail page, add, edit and delete, a change log and a journal, CSV import and
export, bulk edit and bulk delete. The detail page of a domain also lists its warnings. The button **Help** of an add
or edit form opens the section of the model in [Models and fields](models.md) on GitHub, so your browser needs
access to the internet for it.

## Lists, filters and search

Every field can be chosen as a column of its list. Every list has a text search and filters for each
choice, each yes-or-no field, each related object and the tags. Domains are also filtered by domain
number, ports and sources by device and domain.

The button **Export** of a list has the entry **For import (CSV)**, the
[export for import](csv.md#two-exports).

- On ports and sources, `device` is the device of the clock. It is not the member of a virtual chassis
  that holds the interface.
- Domains and clocks have the filters `description` and `comments`. They match the whole text.
  `description__ic` and `comments__ic` find a part of it, in the address of the list and in REST.
- `clock_accuracy` and `offset_scaled_log_variance` are filtered by integers, not by `0x` values.
- Clocks of a device without a name are not found by the text that NetBox shows for the device.

In the list of sources the receiving port is shown by its interface, because the clock stands in the same row. The CSV
export of the list gives its full name.

The text search of a list and the global search of NetBox look at the same fields:

| Model | Fields |
| --- | --- |
| Timing domain | name, description, comments |
| Clock | name of the device, holdover specification, description, comments |
| Port | name of the interface |
| Source | name of the device of its clock |

## Bulk edit

| Model | Fields |
| --- | --- |
| Timing domain | `tenant`, `profile`, `transport`, `delay_mechanism`, `domain_number`, `network_limit_ns`, `dynamic_allowance_ns`, `synce_option`, `description`, `comments`, `owner` |
| Clock | `status`, `role`, `slave_only`, `primary_reference`, `clock_class`, `clock_accuracy`, `offset_scaled_log_variance`, `priority1`, `priority2`, `local_priority`, `performance_class`, `holdover_spec`, `description`, `comments`, `owner` |
| Port | `master_only`, `local_priority`, `multicast_address`, the four intervals, `delay_asymmetry_ns`, `synce_enabled`, `synce_ql_out`, `synce_ql_in_expected` |
| Source | `rank`, `link_time_error_ns` |

Tags and custom fields can be changed as well. Names and the related objects that identify a row cannot.

## Forms that react

- **Domain.** When you choose a profile, the form is loaded again and offers its default domain
  number. It does so only when the number is empty or is the default of another profile. A number you
  typed stays.
- **Domain, add form only.** With `g8275-1` and two empty limits, the form offers 1100 and 200. When
  you change to another profile and the fields still hold these two values, they are emptied.
- **Domain, copied.** **Clone** and **Create & Add Another** copy the domain number and both limits. An
  empty limit stays empty. When you choose another profile, the form offers the defaults of that profile as
  described above.
- **Port, add form only.** When you choose a clock, the form is loaded again and sets `master_only` to
  what the role of the clock suggests: yes, no or neither. The form is not saved without yes or no.
  **Clone** and **Create & Add Another** copy `master_only` together with the clock. When you choose another
  clock, the role of that clock decides again.
- **Source.** Once the clock is chosen, the form offers its ports as receiving ports and the ports of the
  other clocks of its domain as upstream ports.
- **Source and port.** When you choose a clock, a port, interface or IP address you chose before is emptied
  if it does not fit the clock. An edit form empties nothing that is stored: it shows the stored one again, even
  if that one does not fit the clock either. While the form shows the stored interface, a new IP address of that
  interface stays as well. Saving is refused with the reason as long as something does not fit.
- **Edit form of a source or port.** The clock of a source cannot change, nor that of a port that a source
  uses. The form then offers no other clock.
- **Port.** Once the clock is chosen, the two quality levels offer only the levels of the SyncE option of
  its domain. Without that option they offer none, and the form says why. A stored level can still be
  chosen.

A related object you may not view counts as not given when its ID stands in the address of a form.

## Timing tree

The tab **Timing tree** of a domain, at `tree/`, shows every clock under the upstream clock of its rank 1 source.
Clocks with a primary reference and clocks without a rank 1 source stand at the top. Clocks with the
status Decommissioning are shown too. Where you may not view the upstream clock, the tree says "Not
visible to you" in its place.

A clock is indented by one dot per level. More than 12 levels down the number of dots stays at 12, and
the level stands behind the name, for example "level 13".

Colour and text say whether a clock is within its [budget](budget-and-warnings.md), over it or not
judged, with the sum and what remains in ns. A clock within its budget is marked in yellow instead of green
while the error of a link on its chain is unknown, with the number of such links. A domain without a budget has no such column. The warnings of the
domain are listed below the tree.

The pages of one domain name a clock by its device only. Everywhere else the domain follows in parentheses.

## Activate

The button **Activate** on the page of a domain leads to a page that sets planned clocks to active. It is
shown when the domain has a planned clock that you may view, and when you may change clocks.

1. The page lists the planned clocks of the domain. All of them are chosen at first.
2. For each clock that breaks [rule 12](rules.md#active-clocks) it shows the reasons.
3. Take out the clocks that are to stay planned, and choose **Activate**.

A clock you may view but not change is listed and cannot be chosen. When the domain has planned clocks
that you may not view, the page says so; they stay planned.

The chosen clocks are set to active together, upstream clocks first. When one of them breaks rule 12,
nothing is changed, and every chosen clock that fails is listed with its reason. An empty selection is
refused.

## Make primary

The button **Make primary** on the page of a source shows the ranks of all sources of the clock before
and after the change. When you confirm, the source moves to rank 1. Every source of the clock that had
a lower number moves down by one. From the ranks 1, 2, 3 and 5, making 3 primary gives 2, 3, 1 and 5.

The same shift applies to a clock without a rank 1 source: from the ranks 2 and 3, making 3 primary
gives 3 and 1. A source that has rank 1 already stays as it is, and its page has no such button.

The action is refused when the result breaks rule 10 or 12. Only the end result counts, not the single
steps.

## Failure question and drift check

The tabs **Failure question** and **Drift check** of a domain, at `failure/` and `drift/`, are described on the pages
[Failure question](failure.md) and [Drift check](drift.md). They change nothing.

## Timing tab of a device

Every device page has a **Timing** tab with the clocks of the device, their ports, sources, budget
results and warnings. A device without clocks has the tab too, and the tab says that there are none.
The tab needs the view permission for clocks.

On a member of a virtual chassis the tab also shows the ports on the member's own interfaces that belong
to a clock of another member, with the sources received on them, the warnings about them and a link to
the clock. Budget results are shown only for the clocks of the device itself.
