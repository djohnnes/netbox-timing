"""The table of timing domains."""

import django_tables2 as tables
from netbox.tables import PrimaryModelTable, columns
from tenancy.tables import TenancyColumnsMixin

from ..models import TimingDomain
from .columns import RelatedRowsAtOnce


class TimingDomainTable(RelatedRowsAtOnce, TenancyColumnsMixin, PrimaryModelTable):
    """List timing domains; every field is a column."""

    name = tables.Column(linkify=True)
    profile = columns.ChoiceFieldColumn()
    transport = columns.ChoiceFieldColumn()
    delay_mechanism = columns.ChoiceFieldColumn()
    synce_option = columns.ChoiceFieldColumn()
    tags = columns.TagColumn(url_name="plugins:netbox_timing:timingdomain_list")

    class Meta(PrimaryModelTable.Meta):
        """All columns, and those shown at first."""

        model = TimingDomain
        fields = (
            "pk",
            "id",
            "name",
            "tenant",
            "tenant_group",
            "profile",
            "domain_number",
            "transport",
            "delay_mechanism",
            "network_limit_ns",
            "dynamic_allowance_ns",
            "synce_option",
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
            "name",
            "profile",
            "domain_number",
            "transport",
            "tenant",
        )
