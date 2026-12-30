# Installation

This page installs, upgrades and removes the plugin. There are two variants of NetBox:

- **Bare metal:** NetBox is installed directly on a server, as the NetBox installation guide describes.
  This page has all commands for it.
- **Container:** NetBox runs from a container image. This page says only [what is different](#container-variant).

## Before you start (both variants)

| Part | Version |
| --- | --- |
| Plugin | 0.1.0.dev0 |
| NetBox | 4.7.0 to 4.7.99; tested on 4.7.6 only |
| Python | 3.12 or later |

When the version of NetBox is outside this range, NetBox starts without the plugin and writes the warning
`Unable to load plugin netbox_timing`. A stored plan stays in the database, but NetBox no longer knows that it uses
a device or an interface, and deleting one of these ends with a database error. So check the range before you upgrade
NetBox itself.

The package is not in a package registry. You install it from a copy of its repository,
<https://github.com/djohnnes/netbox-timing>: the folder that holds `pyproject.toml`, `netbox_timing` and `docs`.
This page calls it the checkout. Take the branch `main`, for an installation and for an upgrade.

The plugin needs no other Python package. Building it needs `setuptools`, which comes from your package
index. A server without a package index can [install a built file](#install-from-a-built-file).

Save the database before you install, upgrade or remove the plugin, each time in a file of its own. The commands
under [Save the database](#save-the-database) do that.

## Bare-metal variant

The commands expect NetBox in `/opt/netbox`, the services `netbox` and `netbox-rq`, and a local
PostgreSQL database with the name `netbox`. If your server differs, change these names.

Put the checkout in `/opt/netbox-timing`, so that `pyproject.toml` lies directly in that folder.

### Save the database

```bash
export DUMP=~/netbox-db-$(date +%Y%m%d-%H%M%S).dump
(umask 077; sudo -u postgres pg_dump --format=custom netbox > "$DUMP") && sudo -u postgres pg_restore --file=/dev/null < "$DUMP" && echo "Saved and readable: $DUMP"
```

The name of the file holds the date and the time, so a new save never replaces an earlier one. The second command
saves the database and then reads it back once. Go on only when it prints `Saved and readable:` and
the name of the file. Write the name down, with the reason for the save: before the installation, before an
upgrade of the plugin, before an upgrade of NetBox or before the removal.

The file holds the whole database of NetBox, but not the program, the plugin or the configuration.
[Restore the saved database](#restore-the-saved-database) says how to go back to it.

### Install

Install the package into the Python environment of NetBox:

```bash
sudo /opt/netbox/venv/bin/python3 -m pip install /opt/netbox-timing
```

The upgrade script of NetBox builds this environment again and installs what `local_requirements.txt`
lists. Add the plugin to that file, and keep the folder `/opt/netbox-timing`:

```bash
sudo touch /opt/netbox/local_requirements.txt
sudo sed -i '$a\' /opt/netbox/local_requirements.txt
grep -qE '^/opt/netbox-timing(/|[[:space:]]|$)' /opt/netbox/local_requirements.txt || echo /opt/netbox-timing | sudo tee -a /opt/netbox/local_requirements.txt
grep -n '^/opt/netbox-timing' /opt/netbox/local_requirements.txt
```

The second command adds a line break at the end of the file when it is missing. The third adds the plugin only
when it is not there yet. The last one prints the line of the plugin; there has to be exactly one.

#### Install from a built file

A server that cannot reach a package index can use a file that was built elsewhere. Any machine with a
package index, Python 3.12 or later and `pip` will do; it needs no NetBox. Go to the folder of the
checkout on that machine and build the file:

```bash
python3 -m pip wheel --no-deps --wheel-dir dist .
```

The file is then in the folder `dist` of the checkout. Its name contains the version of the plugin. The server needs
the checkout in `/opt/netbox-timing` too, because going back after an upgrade uses it. Create the folder `dist` in it
with `sudo mkdir -p /opt/netbox-timing/dist`, copy the file there and install it. Do this instead of the first command
under [Install](#install):

```bash
sudo /opt/netbox/venv/bin/python3 -m pip install --force-reinstall --no-deps /opt/netbox-timing/dist/netbox_timing-0.1.0.dev0-py3-none-any.whl
```

Add the plugin to `local_requirements.txt` as shown under [Install](#install). Then let the line name the file
instead of the folder:

```bash
sudo sed -i 's#^/opt/netbox-timing$#/opt/netbox-timing/dist/netbox_timing-0.1.0.dev0-py3-none-any.whl#' /opt/netbox/local_requirements.txt
```

### Enable

Add the plugin to the list `PLUGINS` in `/opt/netbox/netbox/netbox/configuration.py`:

```python
PLUGINS = [
    "netbox_timing",
]
```

This command does it when the file has a line that begins with `PLUGINS = [`. Other plugins in the list
stay:

```bash
grep -q '^ *"netbox_timing",$' /opt/netbox/netbox/netbox/configuration.py || sudo sed -i 's/^PLUGINS = \[/PLUGINS = [\n    "netbox_timing",\n/' /opt/netbox/netbox/netbox/configuration.py
grep -n '"netbox_timing"' /opt/netbox/netbox/netbox/configuration.py
```

The second command prints the new line. When it prints nothing, the list is written in another form: add the
plugin by hand. The plugin has no settings, so it needs no entry in
`PLUGINS_CONFIG`.

### Create the tables

```bash
sudo /opt/netbox/venv/bin/python3 /opt/netbox/netbox/manage.py migrate
```

The plugin has no static files, so `collectstatic` is not needed for it.

### Restart

NetBox keeps the description of its REST API in the cache for 24 hours. Clear the cache, so that the
description contains the plugin at once, and restart the services:

```bash
sudo systemctl restart netbox netbox-rq
sudo /opt/netbox/venv/bin/python3 /opt/netbox/netbox/manage.py shell -c "from django.core.cache import cache; cache.clear()"
```

### Check

```bash
sudo /opt/netbox/venv/bin/python3 -m pip show netbox-timing
sudo /opt/netbox/venv/bin/python3 /opt/netbox/netbox/manage.py showmigrations netbox_timing
sudo /opt/netbox/venv/bin/python3 /opt/netbox/netbox/manage.py shell -c "from netbox_timing.models import TimingDomain; print(TimingDomain.objects.count(), 'timing domains')"
```

The first command shows the version. The second shows each migration with `[X]`. The last one prints
`0 timing domains` after a first installation. In the browser, the navigation menu has the entry
**Network timing**, and an administrator finds the plugin under **Admin > Plugins**.

Users other than superusers need [permissions](permissions.md) to see anything.

### Upgrade

1. Read the changelog of the new version.
2. [Save the database](#save-the-database).
3. Put the folder of the new version on the server, beside the old one and not into it. The commands expect it
   in `~/netbox-timing-new`, so that `pyproject.toml` lies directly in that folder.

The first command shows the version that is installed now. The others move the folder of this version aside, with
the date and the time in its name, and put the new folder in its place:

```bash
sudo /opt/netbox/venv/bin/python3 -m pip show netbox-timing
export NEW=~/netbox-timing-new
export OLD=/opt/netbox-timing-before-$(date +%Y%m%d-%H%M%S)
test -f "$NEW/pyproject.toml" && sudo mv /opt/netbox-timing "$OLD" && sudo cp -r "$NEW" /opt/netbox-timing && echo "The earlier version is kept in $OLD"
```

Go on only when the last command prints `The earlier version is kept in` and the name of the folder. Write this name
down beside the name of the saved database. You need both to go back. If the command prints no such line, do not run
the lines again as they are. Look with `ls -d "$OLD"` whether this folder exists. If it does, the installed version
has been moved there: delete what is left of `/opt/netbox-timing`, move the folder `$OLD` back to
`/opt/netbox-timing` and start over. If you installed a built file, the file of
the earlier version is in the folder `dist` below it.

Install the new version:

```bash
sudo rm -rf /opt/netbox-timing/build /opt/netbox-timing/netbox_timing.egg-info
sudo /opt/netbox/venv/bin/python3 -m pip install --force-reinstall --no-deps /opt/netbox-timing
```

`--force-reinstall` also replaces the package when the version number is the same.

**Without a package index.** The second command needs `setuptools` from a package index. On a server without
one, [build the file](#install-from-a-built-file) of the new version on another machine. Its name is
`netbox_timing-`, the new version and `-py3-none-any.whl`. Create the folder on the server with
`sudo mkdir -p /opt/netbox-timing/dist` and copy the file there, as the only file
of this kind in that folder. Then use this command instead of the second one. It installs the file, and
when that succeeds it changes the line in `local_requirements.txt` if it names an earlier file:

```bash
sudo /opt/netbox/venv/bin/python3 -m pip install --force-reinstall --no-deps /opt/netbox-timing/dist/netbox_timing-*.whl &&
sudo sed -i "s#^/opt/netbox-timing/dist/.*#$(ls /opt/netbox-timing/dist/netbox_timing-*.whl)#" /opt/netbox/local_requirements.txt
```

Change the tables and restart:

```bash
sudo /opt/netbox/venv/bin/python3 /opt/netbox/netbox/manage.py migrate
sudo systemctl restart netbox netbox-rq
sudo /opt/netbox/venv/bin/python3 /opt/netbox/netbox/manage.py shell -c "from django.core.cache import cache; cache.clear()"
```

Afterwards, do the [check](#check) again. To go back, see
[Saved before an upgrade](#saved-before-an-upgrade).

Before you upgrade NetBox itself, check that the new version is in the range of the plugin and
[save the database](#save-the-database). The upgrade script of NetBox installs the plugin again from
`local_requirements.txt`. Afterwards, do the [check](#check).

### Remove

Removing the plugin deletes the whole plan: all timing domains, clocks, timing ports and timing sources.
Devices, interfaces, IP addresses and tenants stay as they are.

First, while NetBox still runs, [save the database](#save-the-database). Only this file brings everything back.
Keep the folder `/opt/netbox-timing` as long as you may want to go back.

To enter the plan again later or in another NetBox, also [export](csv.md#two-exports) the four lists for import:

- The export holds only the rows that the user who exports may view, and it does not say when rows are missing.
  Export as a superuser, who may view all rows, and set no filter on the lists.
- Compare the number of rows of each list in the browser with the numbers this command prints. The export has one
  row for each of them, below the line with the names of the columns.
- Look for [empty cells](csv.md#rows-that-cannot-be-named). Such a row does not say which device or interface it
  belongs to, and nothing else says it once the plan is deleted.
- A custom field that cannot be edited in the UI is not in the files. A row that holds a value other than the default
  there has an empty `device` cell, or for a domain an empty `name` cell. Read this value through REST under
  `custom_fields` and keep it. When the row exists again, write it through REST.
- To import the files later, follow [Move a whole plan](csv.md#move-a-whole-plan). The file of the clocks
  cannot be imported as it is when it holds an active clock that needs a source, because the sources come later.

```bash
sudo /opt/netbox/venv/bin/python3 /opt/netbox/netbox/manage.py shell -c "from netbox_timing import models; [print(row.objects.count(), row._meta.verbose_name_plural) for row in (models.TimingDomain, models.ClockNode, models.TimingPort, models.TimingSource)]"
```

Then look in NetBox for objects that name a model of the plugin: custom fields,
saved filters, table configurations, export templates, custom links, event rules and permissions. If you want to
enter the plan again, first write down how each custom field of the four models is defined: the same fields have to
exist before you import the files. Then delete these objects, or take the model out of them. Without the plugin, the
pages of some of them answer with an error.
Also delete a config template made from the [template for ptp4l](config-template.md).

Then do the steps in this order, because the command that drops the tables needs the plugin.

Stop NetBox. Then delete what NetBox itself keeps about rows of the plugin: journal entries, tag
assignments, bookmarks, subscriptions and notifications. If they stayed, the pages that list them would answer
with an error, and they would come back on new rows if you installed the plugin again.

```bash
sudo systemctl stop netbox netbox-rq
sudo /opt/netbox/venv/bin/python3 /opt/netbox/netbox/manage.py shell -c "
from extras.models import Bookmark, JournalEntry, Notification, Subscription, TaggedItem
JournalEntry.objects.filter(assigned_object_type__app_label='netbox_timing').delete()
TaggedItem.objects.filter(content_type__app_label='netbox_timing').delete()
Bookmark.objects.filter(object_type__app_label='netbox_timing').delete()
Notification.objects.filter(object_type__app_label='netbox_timing').delete()
Subscription.objects.filter(object_type__app_label='netbox_timing').delete()
"
```

Drop the tables of the plugin:

```bash
sudo /opt/netbox/venv/bin/python3 /opt/netbox/netbox/manage.py migrate netbox_timing zero
```

Take the plugin out of the configuration and out of `local_requirements.txt`:

```bash
sudo sed -i '/^ *"netbox_timing",$/d' /opt/netbox/netbox/netbox/configuration.py
sudo sed -i '\#^/opt/netbox-timing#d' /opt/netbox/local_requirements.txt
```

These commands remove only entries in the form this page uses. Another form stays, for example several plugins
on one line. NetBox does not start when `PLUGINS` names a plugin that is not installed, so check the list before
you uninstall:

```bash
sudo /opt/netbox/venv/bin/python3 /opt/netbox/netbox/manage.py shell -c "import sys; from django.conf import settings; sys.exit('STOP: PLUGINS still names netbox_timing') if 'netbox_timing' in settings.PLUGINS else print('PLUGINS no longer names netbox_timing')"
```

When it prints `STOP: PLUGINS still names netbox_timing`, take the entry out of the configuration by hand and
run the check again. Go on only when it prints `PLUGINS no longer names netbox_timing`. Look into
`local_requirements.txt` too: the upgrade script of NetBox would install the plugin again from there.

Uninstall the package, remove its entries from the search and start NetBox:

```bash
sudo /opt/netbox/venv/bin/python3 -m pip uninstall --yes netbox-timing
sudo /opt/netbox/venv/bin/python3 /opt/netbox/netbox/manage.py reindex
sudo systemctl start netbox netbox-rq
sudo /opt/netbox/venv/bin/python3 /opt/netbox/netbox/manage.py shell -c "from django.core.cache import cache; cache.clear()"
```

The change log keeps its entries about the deleted plan until NetBox removes old entries itself. The folder
`/opt/netbox-timing` stays; delete it if you no longer need it. The database also keeps a few internal
rows of NetBox that name the models of the plugin and their standard permissions. They hold nothing of the plan.

If you only take the plugin out of `PLUGINS`, its tables and the plan stay, and the plan is there again
when you enable the plugin again. Do not leave it like this for long: NetBox then no longer knows that the plan
uses a device or an interface, and deleting one ends with a database error.

### Restore the saved database

This puts the whole database back to the moment it was saved. **Everything that was entered in NetBox since
then is lost**, not only the plan. The commands expect that the database belongs to the PostgreSQL user
`netbox`, as in the NetBox installation guide.

Choose the file. These commands list all files and take the newest one:

```bash
ls -l ~/netbox-db-*.dump
export DUMP=$(ls ~/netbox-db-*.dump | tail -n 1)
echo "$DUMP"
```

When you want another file, set its name before you go on, for example
`export DUMP=~/netbox-db-20260131-080000.dump`.

Stop NetBox and replace the database. The second command first reads the file. When the file is cut off in its data,
or its data cannot be unpacked, it stops there, and nothing is dropped. This check does not find every damage, so
use only a file that was not changed since it was saved, and keep a second copy of it until NetBox runs again:

```bash
sudo systemctl stop netbox netbox-rq
sudo -u postgres pg_restore --file=/dev/null < "$DUMP" &&
sudo -u postgres dropdb netbox &&
sudo -u postgres createdb --owner=netbox netbox &&
sudo -u postgres pg_restore --exit-on-error --dbname=netbox < "$DUMP" &&
echo "Restored: $DUMP"
```

Go on only when it prints `Restored:` and the name of the file. When it stops after the database was dropped, do not
start NetBox. Remove the cause and run the lines again. If `dropdb` then says that the database does not exist, leave
out its line.

The plugin has to fit the restored database before NetBox starts again. So do **one** of the next three parts, the
one that fits the moment of the save. The database also has to fit NetBox: when NetBox itself was upgraded after the
save, go back to its earlier version too. For a save made before an upgrade of NetBox, when the plugin was not installed,
upgraded or removed since, do none of the three parts: put the earlier NetBox back, with the plugin in its Python environment, and go on with
[Start NetBox again](#start-netbox-again).

#### Saved before the installation

The database has no tables of the plugin. Under [Remove](#remove), do the steps that take the plugin out of the
configuration and out of `local_requirements.txt`, the check of `PLUGINS` and the command that uninstalls the
package. Leave out the steps that delete rows and drop tables.

#### Saved before an upgrade

The database fits the version of the plugin that was installed when it was saved. The [upgrade](#upgrade) kept the
folder of this version. These commands take the newest folder that was kept, put it back and install it:

```bash
export OLD=$(ls -d /opt/netbox-timing-before-* | tail -n 1)
echo "$OLD"
test -f "$OLD/pyproject.toml" && sudo mv /opt/netbox-timing "/opt/netbox-timing-undone-$(date +%Y%m%d-%H%M%S)" && sudo mv "$OLD" /opt/netbox-timing && sudo /opt/netbox/venv/bin/python3 -m pip install --force-reinstall --no-deps /opt/netbox-timing
sudo /opt/netbox/venv/bin/python3 -m pip show netbox-timing
```

When you upgraded more than once, set `OLD` to the folder that belongs to the saved database, in place of the first
command. The last command has to show the earlier version. When both versions have the same number, the folder that
`echo` printed tells you which one is installed again.

On a server without a package index, the installation fails after the folder has been put back. Then use the
command for the built file under [Upgrade](#upgrade). It takes the file of the earlier version, which is in
`/opt/netbox-timing/dist` now, and corrects the line in `local_requirements.txt`.

#### Saved before the removal

The database has the tables and the plan again, but the plugin is neither installed nor enabled. The folder
`/opt/netbox-timing` has to hold the version that was removed. Do all commands under [Install](#install), which
also put the plugin back into `local_requirements.txt`, and then those under [Enable](#enable). For a built file,
do what is said under [Install from a built file](#install-from-a-built-file).

#### Start NetBox again

When the plugin fits the database, start NetBox and clear the cache:

```bash
sudo systemctl start netbox netbox-rq
sudo /opt/netbox/venv/bin/python3 /opt/netbox/netbox/manage.py shell -c "from django.core.cache import cache; cache.clear()"
```

If the plugin is installed now, do the [check](#check) too.

## Container variant

This page has no commands for containers that you can copy as they are, because they depend on how your
containers are named and started. This part says for each step what is different.

**Install.** Install the package when you build your own image from the NetBox image. An installation in a running
container is lost with the container. The image `netboxcommunity/netbox` for NetBox 4.7.6 has no `pip` in the Python
environment of NetBox, but it has `uv`. With the checkout in the folder `netbox-timing` beside it, this Dockerfile is enough:

```dockerfile
FROM netboxcommunity/netbox:v4.7.6
COPY netbox-timing /opt/netbox-timing
RUN uv pip install --python /opt/netbox/venv/bin/python3 /opt/netbox-timing
```

The build needs `setuptools` from a package index. Without one, put a [built file](#install-from-a-built-file) into the
folder `dist` of the checkout, as the only `.whl` file there, and replace the last line by this one:

```dockerfile
RUN uv pip install --python /opt/netbox/venv/bin/python3 --no-deps /opt/netbox-timing/dist/netbox_timing-*.whl
```

Give every image you build a tag of its own, also when only the version of NetBox changes, and keep the earlier image. Use the image for the
web container and for the worker container. Both load the list `PLUGINS`. There is no `local_requirements.txt`.

**The other steps.** `manage.py` stands for `/opt/netbox/venv/bin/python3 /opt/netbox/netbox/manage.py`. Run it in the
NetBox container, without `sudo`.

| Step | What is different |
| --- | --- |
| Save the database | Run `pg_dump` and `pg_restore` where the database runs, with the user and the name of the database from your configuration instead of `sudo -u postgres` and `netbox`. Keep the file outside the container. |
| Enable | Write `PLUGINS` in the configuration that both containers read, for example `plugins.py`. |
| Create the tables | No command. The start script of the image for NetBox 4.7.6 applies the migrations itself. |
| Restart | Replace both containers by new ones from your image. The command that clears the cache is the same. |
| Check | In place of `pip show`, use `uv pip show --python /opt/netbox/venv/bin/python3 netbox-timing`. The two commands with `manage.py` are the same. |
| Upgrade | Save the database, build an image from the new version and replace both containers. No folder is moved, because the earlier image keeps the earlier version. Then clear the cache and do the check. |
| Upgrade NetBox itself | Check that the new version is in the range of the plugin and save the database. Change the version in the `FROM` line, build the image again with the plugin in it and replace both containers. Then clear the cache and do the check. |
| Restore the saved database | Make sure that the PostgreSQL user you use may create databases. A user who only owns the database can drop it, but cannot create it again. If `createdb` failed for this reason, give the user this right (`ALTER ROLE <user> CREATEDB;`, as a PostgreSQL administrator) and run the lines again without `dropdb`. Stop both containers. Read the file, drop, create and restore the database as shown, with the same differences as for saving. Then start both containers from the image that fits the saved database, with the `PLUGINS` that belong to it, and clear the cache. |

**Remove.**

1. Save the database, export the plan and look for objects that name a model of the plugin, as under
   [Remove](#remove).
2. Stop the web container and the worker container.
3. Start one container from the image that still has the plugin, with the same configuration and with a shell in place of
   the web server. In it, run the command that deletes journal entries, tag assignments, bookmarks, subscriptions and
   notifications, and then `manage.py migrate netbox_timing zero`. End this container. Do not start another one while
   `PLUGINS` still names the plugin: the start script would create the tables again.
4. Take `netbox_timing` out of `PLUGINS`.
5. Start both containers from an image without the plugin.
6. Run `manage.py reindex` in the web container, so that the search no longer finds the deleted rows, and clear the
   cache.
