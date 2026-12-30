"""Pages of the timing source."""

from typing import Any

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.utils.translation import gettext as _
from extras.ui.panels import CustomFieldsPanel, TagsPanel
from netbox.ui import layout
from netbox.views import generic
from utilities.views import register_model_view

from ..actions import ActionRefused, make_primary
from ..filtersets import TimingSourceFilterSet
from ..forms import TimingSourceBulkEditForm, TimingSourceFilterForm, TimingSourceForm, TimingSourceImportForm
from ..models import ClockNode, TimingPort, TimingSource
from ..tables import TimingSourceTable
from ..tables.columns import PORT_TEXT, SOURCE_TEXT
from .base import (
    NamedDependentsDeleteView,
    QuestionView,
    TimingBulkEditView,
    TimingBulkImportView,
    TimingListView,
    VisibleChoicesEditView,
    visible_ids,
)
from .panels import TimingSourcePanel


@register_model_view(TimingSource, "list", path="", detail=False)
class TimingSourceListView(TimingListView):
    """List timing sources."""

    queryset = TimingSource.objects.all()
    filterset = TimingSourceFilterSet
    filterset_form = TimingSourceFilterForm
    table = TimingSourceTable


@register_model_view(TimingSource)
class TimingSourceView(generic.ObjectView):
    """Show one timing source."""

    queryset = TimingSource.objects.all()
    layout = layout.SimpleLayout(
        left_panels=[TimingSourcePanel()],
        right_panels=[CustomFieldsPanel(), TagsPanel()],
    )


@register_model_view(TimingSource, "add", detail=False)
@register_model_view(TimingSource, "edit")
class TimingSourceEditView(VisibleChoicesEditView):
    """Add or edit one timing source."""

    queryset = TimingSource.objects.all()
    form = TimingSourceForm


@register_model_view(TimingSource, "delete")
class TimingSourceDeleteView(NamedDependentsDeleteView):
    """Delete one timing source."""

    queryset = TimingSource.objects.all()


@register_model_view(TimingSource, "bulk_import", path="import", detail=False)
class TimingSourceBulkImportView(TimingBulkImportView):
    """Import timing sources from CSV data."""

    queryset = TimingSource.objects.all()
    model_form = TimingSourceImportForm
    template_name = "netbox_timing/bulk_import.html"


@register_model_view(TimingSource, "bulk_edit", path="edit", detail=False)
class TimingSourceBulkEditView(TimingBulkEditView):
    """Change several timing sources at once."""

    queryset = TimingSource.objects.all()
    filterset = TimingSourceFilterSet
    table = TimingSourceTable
    form = TimingSourceBulkEditForm


@register_model_view(TimingSource, "bulk_delete", path="delete", detail=False)
class TimingSourceBulkDeleteView(generic.BulkDeleteView):
    """Delete several timing sources at once."""

    queryset = TimingSource.objects.all()
    filterset = TimingSourceFilterSet
    table = TimingSourceTable


@register_model_view(TimingSource, "make_primary", path="make-primary")
class TimingSourceMakePrimaryView(QuestionView):
    """Show how the ranks of a clock change when a source becomes the primary one, and do it on request."""

    queryset = TimingSource.objects.all()
    additional_permissions = ("netbox_timing.change_timingsource",)
    template_name = "netbox_timing/timingsource_make_primary.html"

    def get(self, request: HttpRequest, **kwargs: Any) -> HttpResponse:
        """Show the sources of the clock with their ranks before and after the change."""
        source = self.get_changeable(request, **kwargs)
        return self.respond(request, source, **self.preview(request, source))

    def post(self, request: HttpRequest, **kwargs: Any) -> HttpResponse:
        """Make the source primary; a refusal is shown on the same page."""
        source = self.get_changeable(request, **kwargs)
        try:
            changed = make_primary(source, request.user)
        except ActionRefused as refusal:
            return self.respond(request, source, refusal=refusal, **self.preview(request, source))
        if changed:
            messages.success(request, _("The source now has rank 1."))
        else:
            messages.info(request, _("The source already has rank 1; nothing was changed."))
        return redirect(source.get_absolute_url())

    def get_changeable(self, request: HttpRequest, **kwargs: Any) -> TimingSource:
        """Return the source; one the user may view but not change raises ``PermissionDenied``."""
        source = self.get_object(**kwargs)
        if not TimingSource.objects.restrict(request.user, "change").filter(pk=source.pk).exists():
            raise PermissionDenied
        return source

    @staticmethod
    def preview(request: HttpRequest, source: TimingSource) -> dict[str, Any]:
        """Return the sources of the clock that the user may view, each with its rank after the change."""
        plan = TimingSource.objects.filter(clock_id=source.clock_id)
        rows = list(
            plan.restrict(request.user, "view")
            .order_by("rank", "pk")
            .prefetch_related(*SOURCE_TEXT, *(f"upstream__{path}" for path in PORT_TEXT))
        )
        ports = visible_ids(request.user, TimingPort, (row.upstream_id for row in rows))
        clocks = visible_ids(request.user, ClockNode, (row.upstream.clock_id for row in rows))
        return {
            "rows": [
                {
                    "source": row,
                    "new_rank": 1 if row.pk == source.pk else row.rank + (row.rank < source.rank),
                    "upstream": row.upstream if row.upstream_id in ports and row.upstream.clock_id in clocks else None,
                }
                for row in rows
            ],
            "hidden_rows": len(rows) < plan.count(),
        }
