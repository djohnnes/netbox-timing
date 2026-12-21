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

## Contributing

Commit messages start with `OPL-02:` followed by a space, and carry a `Signed-off-by` line (DCO 1.1).
See the project's contributing guide in the `opl-netbox-plugins` repository.

## Licence

Apache License 2.0, see [LICENSE](LICENSE) and [NOTICE](NOTICE).
