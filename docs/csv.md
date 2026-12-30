# CSV import and export

Each model has a CSV import. Import a plan in the order domains, clocks, ports, sources, because each file
names rows of the files before it.

## Columns

| Model | Columns |
| --- | --- |
| Timing domain | `name`, `tenant`, `profile`, `domain_number`, `transport`, `delay_mechanism`, `network_limit_ns`, `dynamic_allowance_ns`, `synce_option`, `description`, `comments`, `owner` |
| Clock | `domain`, `device`, `status`, `role`, `slave_only`, `primary_reference`, `clock_class`, `clock_accuracy`, `offset_scaled_log_variance`, `priority1`, `priority2`, `local_priority`, `performance_class`, `holdover_spec`, `description`, `comments`, `owner` |
| Port | `domain`, `device`, `interface`, `master_only`, `local_priority`, `ip_address`, `multicast_address`, `log_announce_interval`, `log_sync_interval`, `log_min_delay_req_interval`, `log_min_pdelay_req_interval`, `delay_asymmetry_ns`, `synce_enabled`, `synce_ql_out`, `synce_ql_in_expected` |
| Source | `domain`, `device`, `rank`, `interface`, `upstream_device`, `upstream_interface`, `link_time_error_ns` |

All models also have the column `tags` and one column for each custom field, as in NetBox's own imports.
Choices are written with their [stored values](models.md).

- `master_only` is required. A new row without a value is refused, also when the column is missing. A row with an `id`
  may leave the column out.
- `clock_accuracy` and `offset_scaled_log_variance` are written in decimal or with `0x`, for example `33` or `0x21`. Any other
  way to write a number is refused, for example `33.0`, `+33` or `1_0`.
- A row with an `id` column updates the existing row. Only the columns of the file are changed, and
  the plugin fills empty fields as it does [whenever a row is saved](models.md#values-that-are-filled).

## Names in a file

- A clock is named by its domain and its device. In a clock file the device needs a name that only one
  device has. In a port or source file the name has to fit exactly one clock of the domain.
- A device without a name cannot be named in a CSV file.
- A port is named by domain, device and interface. The interface is searched on the device of the clock
  first and then on the other members of its virtual chassis. A name found on several of those members is
  refused. In a source file, only the members count on which the clock has a port.
- An IP address is written with its prefix length, for example `10.0.0.1/32`. A value that matches several
  addresses is refused.
- Rows you may not view count as not there, see [Permissions](permissions.md#names).

## Example

The files describe a T-GM with a PRTC-A and a T-TSC that follows it. The devices and interfaces exist in
NetBox. The columns that are left out stay empty or are filled by the plugin.

Domains:

```csv
name,profile,domain_number,transport,delay_mechanism,network_limit_ns,dynamic_allowance_ns
Metro,g8275-1,24,ethernet,e2e,1100,200
```

Clocks:

```csv
domain,device,status,role,primary_reference,performance_class
Metro,gm1,planned,t-gm,prtc-a,
Metro,ru1,planned,t-tsc,,B
```

Ports:

```csv
domain,device,interface,master_only,multicast_address
Metro,gm1,eth1,true,01-80-C2-00-00-0E
Metro,ru1,eth0,false,01-80-C2-00-00-0E
```

Sources:

```csv
domain,device,rank,interface,upstream_device,upstream_interface,link_time_error_ns
Metro,ru1,1,eth0,gm1,eth1,10
```

Then open the domain and activate the clocks. A clock can also be imported as active when it satisfies
[rule 12](rules.md#active-clocks) at that moment. A clock that needs a source does not, because its
source is imported later.

## Two exports

- **NetBox's export** works as for every other model, and so do export templates.
- **The export for import** writes exactly the columns of the CSV import, in the same forms, so that the
  file can be imported again. Every list has a link to it. Its address is the address of the list with
  `?export=import`, and the filters of the list apply. An export template with the name `import` is
  hidden by it, and the export menu leaves it out.

The export for import has no `id` column, so the import creates the rows.

**Both exports hold only rows you may view**, as every list of NetBox does. The file does not say that rows are
missing. When you need the whole plan, export as a superuser, or as a user who may view all rows of the four
models, and set no filter.

### Rows that cannot be named

No row of the list is left out. But where a value cannot be written so that the import finds exactly the same one,
its cell is empty, for example when a device has no name or several devices have the same name. The import then
refuses the whole file with a message that names the row. When the import would accept the empty cell, as for a tenant, the `device`
cell of the row is empty as well, or for a domain the `name` cell.

The same happens to values of custom fields:

- A value the import would change has an empty cell. Examples are an empty text and an empty list, which the import
  stores as null, a text with a space at its start or end, and several objects in another order than the one in which
  NetBox lists them.
- A custom field that cannot be edited in the UI has no column in the file, and a new row gets its default. A row
  that holds another value there has an empty `device` cell, or for a domain an empty `name` cell. Read this value
  through REST under `custom_fields` while the plan is still there. Write it through REST when the row exists again.

A number of a custom field can come back with decimal places, such as 100 as 100.0, and a date with a time in
another way to write the same moment.

To find these rows, look for empty cells in the columns that are always filled otherwise:

| File | Columns |
| --- | --- |
| Timing domains | `name` |
| Clocks | `domain`, `device` |
| Ports | `domain`, `device`, `interface` |
| Sources | `domain`, `device`, `interface`, `upstream_device`, `upstream_interface` |

The file does not say which device, interface or other object was meant. Find the row in its list in NetBox while the plan is
still there, and write down what is missing. The other cells of the row help, but when devices share a name, they can be
the same in several rows. Then count: the file has the rows in the order of the list, as long as the list has the same
filters and is not sorted by a column. NetBox remembers a sorting, and `?sort=` at the end of the address of the list, or
`&sort=` after filters, takes it away. The first row of the list is the first one below the column names. Count in a
spreadsheet, because a comment can take several lines of the file. Take the row out of the file before you import it, and enter it in the form or
through REST before you import a file that names it.

## Move a whole plan

The other NetBox has to hold what the files name, written in the same way:

- the devices with their interfaces, their IP addresses and their virtual chassis;
- the tenants and the owners;
- the tags, which are found by their slug;
- the custom fields of the four models. A custom field that names an object holds the ID of this object, and the ID can
  belong to another object in the other NetBox. Correct these cells by hand.

Then move the plan:

1. Export the four lists with the export for import, as a user who may view all rows and without a filter.
   Compare the number of rows in each file with the list, and look for
   [rows that cannot be named](#rows-that-cannot-be-named).
2. Keep a copy of the clock file as it was exported. Its column `status` says which clocks were active.
3. In the file you import, set `status` to `planned` for every active clock without a primary reference. These
   clocks need their sources first.
4. Import the domains, clocks, ports and sources, in this order. Where you took a row that cannot be named out of a
   file, enter it in the form before you import the next file.
5. Open each domain and choose [Activate](pages.md#activate). Choose the clocks that have the status `active` in the copy, and leave
   out those that were planned.
6. Compare the numbers of rows and the clocks that are active with the old NetBox.

This moves the plan only. Journal entries, the change log and other notes about its rows stay behind.
