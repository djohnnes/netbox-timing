"""The table of clocks."""

import django_tables2 as tables
from netbox.tables import PrimaryModelTable, columns

from ..models import ClockNode
from .columns import DEVICE_TEXT, HexColumn, RelatedRowColumn, RelatedRowsAtOnce


class ClockNodeTable(RelatedRowsAtOnce, PrimaryModelTable):
    """List clocks; every field is a column."""

    device = RelatedRowColumn("device", DEVICE_TEXT)
    domain = tables.Column(linkify=True)
    status = columns.ChoiceFieldColumn()
    role = columns.ChoiceFieldColumn()
    primary_reference = columns.ChoiceFieldColumn()
    clock_accuracy = HexColumn(digits=2)
    offset_scaled_log_variance = HexColumn(digits=4)
    performance_class = columns.ChoiceFieldColumn()
    slave_only = columns.BooleanColumn()
    tags = columns.TagColumn(url_name="plugins:netbox_timing:clocknode_list")

    class Meta(PrimaryModelTable.Meta):
        """All columns, and those shown at first."""

        model = ClockNode
        fields = (
            "pk",
            "id",
            "device",
            "domain",
            "status",
            "role",
            "slave_only",
            "primary_reference",
            "clock_class",
            "clock_accuracy",
            "offset_scaled_log_variance",
            "priority1",
            "priority2",
            "local_priority",
            "performance_class",
            "holdover_spec",
            "description",
            "comments",
            "owner",
            "owner_group",
            "tags",
            "created",
            "last_updated",
            "actions",
        )
        default_columns = (
            "pk",
            "id",
            "device",
            "domain",
            "status",
            "role",
            "primary_reference",
            "performance_class",
        )
