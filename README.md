# netbox-timing

Network timing: PTP and SyncE for [NetBox](https://github.com/netbox-community/netbox).

Independent project, not affiliated with or endorsed by NetBox Labs. NetBox is a trademark of NetBox Labs.

This plugin is **OPL-02** of the OPL NetBox plugins. It is in its **design phase**: the
package loads in NetBox and has no data model yet.

## Compatibility

| Plugin version | NetBox version |
| -------------- | -------------- |
| 0.1.x (in development) | 4.7.x |

## Installation

Install the package into the Python environment NetBox runs in, then enable it in
`configuration.py`:

```python
PLUGINS = ["netbox_timing"]
```

Run `manage.py migrate` and restart NetBox. The package is not published yet.

## Development

```shell
pre-commit install
docker compose -f testing/compose.yaml -p timing-dev up -d --wait netbox
docker compose -f testing/compose.yaml -p timing-dev exec -T netbox python manage.py test netbox_timing
docker compose -f testing/compose.yaml -p timing-dev down -v
```

`testing/compose.yaml` starts NetBox 4.7 with this repository mounted and the plugin enabled.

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
