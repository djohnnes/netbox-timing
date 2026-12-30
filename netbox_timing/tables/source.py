"""The table of timing sources."""

from netbox.tables import NetBoxTable, columns

from ..models import TimingSource
from .columns import CLOCK_TEXT, PORT_TEXT, PortOfClockColumn, RelatedRowColumn, RelatedRowsAtOnce


class TimingSourceTable(RelatedRowsAtOnce, NetBoxTable):
    """List timing sources; every field is a column."""

    clock = RelatedRowColumn("clock", CLOCK_TEXT)
    port = PortOfClockColumn("port", PORT_TEXT)
    upstream = RelatedRowColumn("upstream", PORT_TEXT)
    tags = columns.TagColumn(url_name="plugins:netbox_timing:timingsource_list")

    class Meta(NetBoxTable.Meta):
        """All columns, and those shown at first."""

        model = TimingSource
        fields = (
            "pk",
            "id",
            "clock",
            "rank",
            "port",
            "upstream",
            "link_time_error_ns",
            "tags",
            "created",
            "last_updated",
            "actions",
        )
        default_columns = (
            "pk",
            "id",
            "clock",
            "rank",
            "port",
            "upstream",
            "link_time_error_ns",
        )
