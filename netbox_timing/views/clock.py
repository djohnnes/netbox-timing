"""Pages of the clock."""

from django.utils.translation import gettext_lazy as _
from extras.ui.panels import CustomFieldsPanel, TagsPanel
from netbox.ui import actions, layout
from netbox.ui.panels import CommentsPanel, ObjectsTablePanel
from netbox.views import generic
from utilities.views import register_model_view

from ..deletion_order import sort_clocks
from ..filtersets import ClockNodeFilterSet
from ..forms import ClockNodeBulkEditForm, ClockNodeFilterForm, ClockNodeForm, ClockNodeImportForm
from ..models import ClockNode
from ..tables import ClockNodeTable
from .base import (
    DownstreamFirstBulkDeleteView,
    NamedDependentsDeleteView,
    TimingBulkEditView,
    TimingBulkImportView,
    TimingListView,
    VisibleChoicesEditView,
)
from .panels import ClockAttributesPanel, ClockNodePanel


@register_model_view(ClockNode, "list", path="", detail=False)
class ClockNodeListView(TimingListView):
    """List clocks."""

    queryset = ClockNode.objects.all()
    filterset = ClockNodeFilterSet
    filterset_form = ClockNodeFilterForm
    table = ClockNodeTable


@register_model_view(ClockNode)
class ClockNodeView(generic.ObjectView):
    """Show one clock with its ports and its source plan."""

    queryset = ClockNode.objects.all()
    layout = layout.SimpleLayout(
        left_panels=[ClockNodePanel(), CustomFieldsPanel(), TagsPanel()],
        right_panels=[ClockAttributesPanel(), CommentsPanel()],
        bottom_panels=[
            ObjectsTablePanel(
                model="netbox_timing.TimingPort",
                title=_("Ports"),
                filters={"clock_id": lambda context: context["object"].pk},
                exclude_columns=["clock"],
                actions=[
                    actions.AddObject(
                        "netbox_timing.TimingPort", url_params={"clock": lambda context: context["object"].pk}
                    ),
                ],
            ),
            ObjectsTablePanel(
                model="netbox_timing.TimingSource",
                title=_("Sources"),
                filters={"clock_id": lambda context: context["object"].pk},
                exclude_columns=["clock"],
                actions=[
                    actions.AddObject(
                        "netbox_timing.TimingSource", url_params={"clock": lambda context: context["object"].pk}
                    ),
                ],
            ),
        ],
    )


@register_model_view(ClockNode, "add", detail=False)
@register_model_view(ClockNode, "edit")
class ClockNodeEditView(VisibleChoicesEditView):
    """Add or edit one clock."""

    queryset = ClockNode.objects.all()
    form = ClockNodeForm


@register_model_view(ClockNode, "delete")
class ClockNodeDeleteView(NamedDependentsDeleteView):
    """Delete one clock."""

    queryset = ClockNode.objects.all()


@register_model_view(ClockNode, "bulk_import", path="import", detail=False)
class ClockNodeBulkImportView(TimingBulkImportView):
    """Import clocks from CSV data."""

    queryset = ClockNode.objects.all()
    model_form = ClockNodeImportForm
    template_name = "netbox_timing/bulk_import.html"


@register_model_view(ClockNode, "bulk_edit", path="edit", detail=False)
class ClockNodeBulkEditView(TimingBulkEditView):
    """Change several clocks at once."""

    queryset = ClockNode.objects.all()
    filterset = ClockNodeFilterSet
    table = ClockNodeTable
    form = ClockNodeBulkEditForm


@register_model_view(ClockNode, "bulk_delete", path="delete", detail=False)
class ClockNodeBulkDeleteView(DownstreamFirstBulkDeleteView):
    """Delete several clocks at once, each before the clocks its sources come from."""

    queryset = ClockNode.objects.all()
    filterset = ClockNodeFilterSet
    table = ClockNodeTable
    sort_rows = staticmethod(sort_clocks)
