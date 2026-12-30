# Permissions

The plugin uses the object permissions of NetBox. Each model has the permissions view, add, change and
delete, and constraints limit them to some rows.

| Action | Permission |
| --- | --- |
| Timing tree | view on the domain |
| Failure question, drift check | view on the domain |
| Activate | view on the domain, and view and change on every chosen clock |
| Make primary | view on the source, and change on every source whose rank changes |
| Timing tab of a device | view on the device and on clocks |

- The permission to add does not stand in for the permission to change.
- A REST token without write access cannot use the four actions with POST, although the failure question
  and the drift check change nothing.
- When a permission is missing for one row that Activate or Make primary would change, nothing is changed.
- Activate through REST without a list of clocks chooses all planned clocks of the domain, also those you
  may not view. When you may not view and change each of them, it is refused with status 403.

## Entering a plan

To enter a plan, a user needs the permission to add timing domains, clocks, timing ports and timing sources.
The user also needs the permission to view every row that is chosen: the device of a clock, the interface and
the IP address of a port, the tenant of a domain, and the domains, clocks and ports entered before. A row the
user may not view is not offered in a form, and the CSV import and REST refuse it like one that does not exist.
To activate the clocks, the user needs the permission to change clocks as well.

## Rows you may not view

The analyses, the actions, the failure question and the drift check never list a clock, port or source you may
not view. They say that something is hidden. The text of a clock, port or source you may view still names its
device, its interface and its domain, also when you may not view those. Lists and detail pages show some
[linked rows](#linked-rows) by their text in the same way. Only GraphQL says there that a part is hidden.

| Where | What happens |
| --- | --- |
| Budget | A clock whose chain holds such a row is not judged, with the reason "Part of the chain is not visible to you". |
| Warnings | A warning that names such a row is left out, and the page says that warnings were left out. |
| Timing tree | A clock whose upstream clock you may not view stands at the top and is marked. |
| Failure question | The answer is computed over all rows and says that rows you may not view took part. |
| Drift check | Clocks and entries for such rows are left out, and the result says so. |
| CSV import | A name that only such rows have is reported as unknown. |

In GraphQL a related object you may not view is null, and lists of related objects leave it out. The
field `display` then says for example "hidden clock eth1" instead of a name. Filters through a relation
look only at rows you may view.

### Linked rows

In the lists, on the detail pages and in the brief objects of REST answers, the plugin behaves as NetBox
does everywhere: the text of a linked row is shown even if you may not open that row. A user who may view
ports but not clocks therefore sees in the list of ports the text of their clocks.

On the detail pages this holds for the device and the domain of a clock, for the clock and the interface of
a port, and for the clock of a source. The IP address of a port and the two ports of a source are shown there
only if you may view them.

The global search shows beside a found row only fields of the row itself and no linked rows. The text of a
port or source still names its clock.

### Names

The CSV import and the drift check find devices, clocks, interfaces, ports and IP addresses by names that
several rows can have. Rows you may not view count as not there:

- A name is refused as not unique only when you may view at least two of the rows that have it.
- When you may view one of them, that one is meant, as in NetBox's own imports. The plugin cannot say that
  there is another one, because that would tell of a hidden row. So import a file that somebody else has
  written only when you may view all devices and interfaces it can name.
- When you may view none of them, the CSV import calls the name unknown. The drift check leaves the entry
  out and says that something is hidden, for one such row as for several.
- An interface of the named device goes before one of another member of its virtual chassis even if you may
  not view it. The name is then unknown and does not stand for the interface of the other member, because
  the import would otherwise store the wrong interface.

The export for import follows the same rule: a cell is left empty because of a name that is not unique only
when you may view the other row.

### Editing a row with a hidden linked row

- An edit form shows the field of a linked row you may not view as empty. If you save the form like that,
  an optional field is emptied. NetBox does the same with its own objects, for example with the tenant of
  a site. In this plugin it concerns the tenant and the owner of a domain, the owner of a clock and the IP
  address of a port.
- A form that sends a linked row you may not view is refused and changes nothing.
- A PATCH request and an import with an `id` column keep a linked row in a field they do not name.

## Rendering a config template

NetBox's own page and REST action that render a config template show what the template reads, whatever
rows the user may view. This also holds for the [template for ptp4l](config-template.md). NetBox asks
for its permission `render_config` on the device. Give it only to users who may see the timing plan of
the device.
