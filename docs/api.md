# REST and GraphQL

## REST

The endpoints are `domains`, `clocks`, `ports` and `sources` below `/api/plugins/timing/`. They work like
every endpoint of NetBox: list, create, read, update and delete, for one row or several.

```bash
curl -X POST \
-H "Authorization: Bearer $TOKEN" \
-H "Content-Type: application/json" \
https://netbox.example.com/api/plugins/timing/clocks/ \
--data '{
  "device": {"name": "gm1"},
  "domain": {"name": "Metro"},
  "role": "t-gm",
  "primary_reference": "prtc-a"
}'
```

- The example uses a token of version 2, which begins with `nbt_`. An older token of version 1 is sent with the
  word `Token` instead: `Authorization: Token $TOKEN`.
- Choices are written with their [stored values](models.md). The answer holds `value` and `label`.
- `clock_accuracy` and `offset_scaled_log_variance` are integers. A text such as `"0x21"` is refused.
- `domain_number` of a domain and `master_only` of a port are required.
- An input that breaks a [rule](rules.md) answers with status 400.
- A row you may not view cannot be named: its ID is refused like an ID that does not exist. This holds for
  `tenant`, `device`, `domain`, `clock`, `interface`, `ip_address`, `port` and `upstream`.
- A deletion refused by a protected row answers with status 409, and one refused by rule 13 with
  status 400.

### Actions

| Action | Method and path | Body |
| --- | --- | --- |
| Timing tree | `GET domains/{id}/tree/` | – |
| Activate | `POST domains/{id}/activate/` | optional `clocks`, a list of IDs |
| Failure question | `POST domains/{id}/failure/` | `clock`, an ID |
| Drift check | `POST domains/{id}/drift/` | the [list of entries](drift.md#input) |
| Make primary | `POST sources/{id}/make-primary/` | – |

The answers name a row by its ID and its display text:

```json
{"id": 12, "display": "gm1 (Metro)"}
```

**Refusal.** An action that the rules refuse answers with status 400 and changes nothing. The body has
`detail`, a text, and `failures`, a list of rows with `id`, `display` and `reason`. The list is empty when
no single row is at fault. A missing permission answers with status 403, or with 404 when you may not
view the domain or source.

**Activate.** Without `clocks`, all planned clocks of the domain are chosen. An ID that is not a planned
clock of the domain and an empty list are refused. The answer has `activated`, the list of the clocks
that were set to active.

```json
{"clocks": [12, 13]}
```

**Make primary.** The answer has `changed`, the list of the sources whose rank changed and that you may view, each
with its new `rank`. It is empty when the source has rank 1 already.

**Timing tree.** The answer has these keys:

| Key | Value |
| --- | --- |
| `domain` | The domain |
| `tree` | The clocks at the top, as a list of nodes |
| `warnings` | A list with `code`, `message` and `objects`, the rows the warning names. A line that says "not judged" is listed here too, with the code `hop-without-ptp`; only its message tells it apart. |
| `hidden_rows` | True when the plan has rows you may not view |

A node is a clock with `id`, `display`, `status`, `budget`, `upstream_hidden` and `children`, the list of
the nodes below it. `upstream_hidden` is true when the clock stands at the top because you may not view
its upstream clock. `budget` is null when the domain has no budget. Otherwise it has

| Key | Value |
| --- | --- |
| `state` | `within`, `over` or `not_judged` |
| `sum_ns` | The sum in nanoseconds |
| `remaining_ns` | What remains; negative when the budget is exceeded |
| `over_by_ns` | By how much the budget is exceeded |
| `missing_links` | The number of links with an unknown time error |
| `reasons` | Why the clock is not judged |

**Failure question.** The answer has `clock`, the failed clock, the lists `primary`, `fallback` and
`holdover`, and `hidden_rows`. Each clock in a list has `free_running`, and in `fallback` also `rank`.

```json
{"clock": 12}
```

**Drift check.** The answer has the lists `primary`, `fallback`, `not_in_plan`, `no_slave_port`,
`no_entries`, `unknown_entries` and `not_judged`, the number `ignored` and `hidden_rows`. The page
[Drift check](drift.md#result) says what they mean.

## GraphQL

GraphQL is read-only. Each model has a query for one row and one for a list:

| Model | One row | List |
| --- | --- | --- |
| Timing domain | `timing_domain` | `timing_domain_list` |
| Clock | `clock_node` | `clock_node_list` |
| Port | `timing_port` | `timing_port_list` |
| Source | `timing_source` | `timing_source_list` |

The fields have the names of the [models](models.md). A domain also has `clocks`, a clock `ports` and
`sources`, and a port `sources` and `downstream_sources`, the sources that take time from it. A NetBox
device has no field that leads to its clocks.

This query reads the source plan of every clock:

```graphql
{
  timing_source_list {
    rank
    clock { device { name } domain { name } }
    port { interface { name } }
    upstream { clock { device { name } } interface { name } }
  }
}
```

Every field can be filtered with lookups. Integers use `filter_lookup`. The values of choices are
enumerations whose names start with `Timing`, for example `TimingClockStatusEnum` with `STATUS_ACTIVE`.
This query reads the primary sources of the planned clocks of one domain:

```graphql
{
  timing_source_list(
    filters: {
      rank: {filter_lookup: {exact: 1}}
      clock: {status: {exact: STATUS_PLANNED}, domain: {name: {exact: "Metro"}}}
    }
  ) {
    display
    link_time_error_ns
  }
}
```

A domain is filtered by its tenant through `tenant`. There is no shortcut for the tenant group:

```graphql
{
  timing_domain_list(filters: {tenant: {name: {exact: "Example"}}}) {
    name
  }
}
```

A related object you may not view is null. See [Permissions](permissions.md#rows-you-may-not-view).
