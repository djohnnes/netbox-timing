"""The table of timing ports."""

import django_tables2 as tables
from netbox.tables import NetBoxTable, columns

from ..models import TimingPort
from .columns import CLOCK_TEXT, RelatedRowColumn, RelatedRowsAtOnce


class TimingPortTable(RelatedRowsAtOnce, NetBoxTable):
    """List timing ports; every field is a column."""

    clock = RelatedRowColumn("clock", CLOCK_TEXT)
    interface = tables.Column(linkify=True)
    ip_address = tables.Column(linkify=True)
    multicast_address = columns.ChoiceFieldColumn()
    synce_ql_out = columns.ChoiceFieldColumn()
    synce_ql_in_expected = columns.ChoiceFieldColumn()
    master_only = columns.BooleanColumn()
    synce_enabled = columns.BooleanColumn()
    tags = columns.TagColumn(url_name="plugins:netbox_timing:timingport_list")

    class Meta(NetBoxTable.Meta):
        """All columns, and those shown at first."""

        model = TimingPort
        fields = (
            "pk",
            "id",
            "clock",
            "interface",
            "master_only",
            "local_priority",
            "ip_address",
            "multicast_address",
            "log_announce_interval",
            "log_sync_interval",
            "log_min_delay_req_interval",
            "log_min_pdelay_req_interval",
            "delay_asymmetry_ns",
            "synce_enabled",
            "synce_ql_out",
            "synce_ql_in_expected",
            "tags",
            "created",
            "last_updated",
            "actions",
        )
        default_columns = (
            "pk",
            "id",
            "clock",
            "interface",
            "master_only",
            "synce_enabled",
        )
