# netbox-timing

Network timing: PTP and SyncE for [NetBox](https://github.com/netbox-community/netbox).

Independent project, not affiliated with or endorsed by NetBox Labs. NetBox is a trademark of NetBox Labs.

This plugin records the planned timing of a network in NetBox: which grandmaster each clock
follows, through which clocks, and with which profile, domain and priorities. It covers the
Precision Time Protocol (PTP) and, on the same ports, Synchronous Ethernet (SyncE). It holds the
plan only: it does not measure anything and does not connect to a device.

![Timing tree of a mobile network with the time-error budget of the clocks](docs/images/hero.png)

It is one of the [OPL NetBox plugins](https://github.com/djohnnes/opl-netbox-plugins).

## What it does

- Holds timing domains, clocks, timing ports and timing sources for ten PTP profiles.
- Checks input against the rules of the profile. How much is checked differs by profile; the
  three ITU-T telecom profiles are checked in most detail.
- Shows a domain as a tree of sources, activates planned clocks and changes the primary source.
- Adds up the time error of each clock and warns about weak points of the plan.
- Answers what happens when a clock fails.
- Compares observed port states with the plan.
- Comes with a config template for `ptp4l`.
- Imports and exports CSV files, and has a REST and a GraphQL API.

[The documentation](docs/index.md) starts with a first plan and describes every field, rule and page.
[Limits](docs/limits.md) says what the plugin does not do.

The [product page](docs/product-page.md) shows what the plugin looks like and who it is for. The
[tutorial](docs/tutorial.md) builds a first plan step by step.

## Compatibility

| Plugin version | NetBox version |
| -------------- | -------------- |
| 0.1.x (in development) | 4.7.0 to 4.7.99; tested on 4.7.6 only |

The plugin needs Python 3.12 or later and no other Python package.

## Installation

The package is not in a package registry yet; it is installed from a checkout of this repository.
Save the NetBox database first.

[Installation](docs/installation-runbook.md) has the commands to save the database and to install,
enable, check, upgrade and remove the plugin on a server, and says what is different in a container.

## Community

This project does not accept contributions (pull requests or patches); the code is
maintained by its author alone. See [CONTRIBUTING.md](CONTRIBUTING.md).

- **Questions and news:** [Discussions](https://github.com/djohnnes/opl-netbox-plugins/discussions) in the `opl-netbox-plugins` repository serve
  every plugin of the project. Discussions are off in this repository.
- **Bugs:** use the bug report form under **Issues**. The maintainer reads the reports and
  fixes confirmed bugs.
- **Security:** report privately through **Security and quality > Report a vulnerability**
  (see [SECURITY.md](SECURITY.md)), never in an issue.

The project's code of conduct, in the `opl-netbox-plugins` repository, applies in issues
and discussions.

## Licence

Apache License 2.0, see [LICENSE](LICENSE) and [NOTICE](NOTICE).
