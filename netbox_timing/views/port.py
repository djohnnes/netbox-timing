"""Pages of the timing port."""

from typing import Any

from django.db.models import Model
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _
from extras.ui.panels import CustomFieldsPanel, TagsPanel
from netbox.ui import actions, layout
from netbox.ui.panels import ObjectsTablePanel
from netbox.views import generic
from utilities.views import register_model_view

from ..deletion_order import sort_ports
from ..filtersets import TimingPortFilterSet
from ..forms import TimingPortBulkEditForm, TimingPortFilterForm, TimingPortForm, TimingPortImportForm
from ..models import TimingPort
from ..tables import TimingPortTable
from .base import (
    DownstreamFirstBulkDeleteView,
    NamedDependentsDeleteView,
    TimingBulkEditView,
    TimingBulkImportView,
    TimingListView,
    VisibleChoicesEditView,
    handed_over,
)
from .panels import IntervalsPanel, SyncePanel, TimingPortPanel


@register_model_view(TimingPort, "list", path="", detail=False)
class TimingPortListView(TimingListView):
    """List timing ports."""

    queryset = TimingPort.objects.all()
    filterset = TimingPortFilterSet
    filterset_form = TimingPortFilterForm
    table = TimingPortTable


@register_model_view(TimingPort)
class TimingPortView(generic.ObjectView):
    """Show one timing port with the sources at both its ends."""

    queryset = TimingPort.objects.all()
    layout = layout.SimpleLayout(
        left_panels=[TimingPortPanel(), CustomFieldsPanel(), TagsPanel()],
        right_panels=[IntervalsPanel(), SyncePanel()],
        bottom_panels=[
            ObjectsTablePanel(
                model="netbox_timing.TimingSource",
                title=_("Sources received on this port"),
                filters={"port_id": lambda context: context["object"].pk},
                exclude_columns=["port"],
                actions=[
                    actions.AddObject(
                        "netbox_timing.TimingSource",
                        url_params={
                            "clock": lambda context: context["object"].clock_id,
                            "port": lambda context: context["object"].pk,
                        },
                    ),
                ],
            ),
            ObjectsTablePanel(
                model="netbox_timing.TimingSource",
                title=_("Sources that use this port as upstream"),
                filters={"upstream_id": lambda context: context["object"].pk},
                exclude_columns=["upstream"],
            ),
        ],
    )


@register_model_view(TimingPort, "add", detail=False)
@register_model_view(TimingPort, "edit")
class TimingPortEditView(VisibleChoicesEditView):
    """Add or edit one timing port."""

    queryset = TimingPort.objects.all()
    form = TimingPortForm

    def alter_object(self, obj: Model, request: HttpRequest, url_args: Any, url_kwargs: Any) -> Model:
        """Let the clock decide on ``master_only``, unless the page was opened with a value for this clock."""
        obj = super().alter_object(obj, request, url_args, url_kwargs)
        if request.method == "GET" and obj.pk is None:
            handed = handed_over(request, "clock", "master_only")
            request.GET.pop("master_only", None)
            request.GET.update(handed)
        return obj


@register_model_view(TimingPort, "delete")
class TimingPortDeleteView(NamedDependentsDeleteView):
    """Delete one timing port."""

    queryset = TimingPort.objects.all()


@register_model_view(TimingPort, "bulk_import", path="import", detail=False)
class TimingPortBulkImportView(TimingBulkImportView):
    """Import timing ports from CSV data."""

    queryset = TimingPort.objects.all()
    model_form = TimingPortImportForm
    template_name = "netbox_timing/bulk_import.html"


@register_model_view(TimingPort, "bulk_edit", path="edit", detail=False)
class TimingPortBulkEditView(TimingBulkEditView):
    """Change several timing ports at once."""

    queryset = TimingPort.objects.all()
    filterset = TimingPortFilterSet
    table = TimingPortTable
    form = TimingPortBulkEditForm


@register_model_view(TimingPort, "bulk_delete", path="delete", detail=False)
class TimingPortBulkDeleteView(DownstreamFirstBulkDeleteView):
    """Delete several timing ports at once, each before the ports its sources come from."""

    queryset = TimingPort.objects.all()
    filterset = TimingPortFilterSet
    table = TimingPortTable
    sort_rows = staticmethod(sort_ports)
