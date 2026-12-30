"""Pages of the timing domain."""

from collections.abc import Collection, Iterator, Sequence
from functools import partial
from typing import Any

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Model
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.utils.translation import gettext, ngettext
from django.utils.translation import gettext_lazy as _
from extras.ui.panels import CustomFieldsPanel, TagsPanel
from netbox.ui import actions, layout
from netbox.ui.panels import CommentsPanel, ObjectsTablePanel, TemplatePanel
from netbox.views import generic
from utilities.views import ViewTab, register_model_view

from ..actions import ActionRefused, activate, activation_failures
from ..analysis.budget import PLANNING_NOTE, has_budget
from ..analysis.drift import DriftResult, compare, load_text
from ..analysis.failure import FailureEntry, FailureResult, answer_failure, find_failed_clock
from ..analysis.tree import TreeNode, domain_tree
from ..analysis.warnings import domain_warnings
from ..choices import ClockStatusChoices
from ..filtersets import TimingDomainFilterSet
from ..forms import TimingDomainBulkEditForm, TimingDomainFilterForm, TimingDomainForm, TimingDomainImportForm
from ..models import ClockNode, TimingDomain
from ..reading import named_clocks
from ..tables import TimingDomainTable
from .base import (
    NamedDependentsDeleteView,
    QuestionView,
    TimingBulkEditView,
    TimingBulkImportView,
    TimingListView,
    VisibleChoicesEditView,
    handed_over,
)
from .panels import BudgetLimitsPanel, TimingDomainPanel
from .question_forms import DriftForm, FailureForm


@register_model_view(TimingDomain, "list", path="", detail=False)
class TimingDomainListView(TimingListView):
    """List timing domains."""

    queryset = TimingDomain.objects.all()
    filterset = TimingDomainFilterSet
    filterset_form = TimingDomainFilterForm
    table = TimingDomainTable


@register_model_view(TimingDomain)
class TimingDomainView(generic.ObjectView):
    """Show one timing domain with its clocks and warnings."""

    queryset = TimingDomain.objects.all()
    layout = layout.SimpleLayout(
        left_panels=[TimingDomainPanel(), CustomFieldsPanel()],
        right_panels=[BudgetLimitsPanel(), TagsPanel(), CommentsPanel()],
        bottom_panels=[
            TemplatePanel("netbox_timing/inc/warnings_panel.html"),
            ObjectsTablePanel(
                model="netbox_timing.ClockNode",
                title=_("Clocks"),
                filters={"domain_id": lambda context: context["object"].pk},
                exclude_columns=["domain"],
                actions=[
                    actions.AddObject(
                        "netbox_timing.ClockNode", url_params={"domain": lambda context: context["object"].pk}
                    ),
                ],
            ),
        ],
    )

    def get_extra_context(self, request: HttpRequest, instance: TimingDomain) -> dict[str, Any]:
        """Return the warnings about the domain that the user may see."""
        report = domain_warnings(instance, request.user)
        return {"warnings": report.warnings, "warnings_hidden": report.hidden}


@register_model_view(TimingDomain, "add", detail=False)
@register_model_view(TimingDomain, "edit")
class TimingDomainEditView(VisibleChoicesEditView):
    """Add or edit one timing domain."""

    queryset = TimingDomain.objects.all()
    form: Any = TimingDomainForm

    def alter_object(self, obj: Model, request: HttpRequest, url_args: Any, url_kwargs: Any) -> Model:
        """Give the add form the values the page was opened with for the profile, before NetBox builds the form."""
        obj = super().alter_object(obj, request, url_args, url_kwargs)
        if obj.pk is None:
            handed = handed_over(request, "profile", "domain_number", "network_limit_ns", "dynamic_allowance_ns")
            self.form = partial(self.form, handed_over=handed)
        return obj


@register_model_view(TimingDomain, "delete")
class TimingDomainDeleteView(NamedDependentsDeleteView):
    """Delete one timing domain."""

    queryset = TimingDomain.objects.all()


@register_model_view(TimingDomain, "bulk_import", path="import", detail=False)
class TimingDomainBulkImportView(TimingBulkImportView):
    """Import timing domains from CSV data."""

    queryset = TimingDomain.objects.all()
    model_form = TimingDomainImportForm
    template_name = "netbox_timing/bulk_import.html"


@register_model_view(TimingDomain, "bulk_edit", path="edit", detail=False)
class TimingDomainBulkEditView(TimingBulkEditView):
    """Change several timing domains at once."""

    queryset = TimingDomain.objects.all()
    filterset = TimingDomainFilterSet
    table = TimingDomainTable
    form = TimingDomainBulkEditForm


@register_model_view(TimingDomain, "bulk_delete", path="delete", detail=False)
class TimingDomainBulkDeleteView(generic.BulkDeleteView):
    """Delete several timing domains at once."""

    queryset = TimingDomain.objects.all()
    filterset = TimingDomainFilterSet
    table = TimingDomainTable


# The most dots before the name of a clock in the timing tree.
_DEEPEST_INDENTATION = 12


def tree_rows(nodes: Sequence[TreeNode]) -> Iterator[dict[str, Any]]:
    """Return the clocks of a tree from top to bottom, each with its level, its dots and the clock above it.

    A clock is indented by one dot per level. From ``_DEEPEST_INDENTATION`` on the page writes the
    level as a number instead of more dots, so that a long line of clocks stays readable and the page
    does not grow with the square of its length.
    """
    stack: list[tuple[TreeNode, int, ClockNode | None]] = [(node, 0, None) for node in reversed(nodes)]
    while stack:
        node, level, upstream = stack.pop()
        yield {
            "node": node,
            "clock": node.clock,
            "level": level,
            "dots": range(min(level, _DEEPEST_INDENTATION)),
            "upstream": upstream,
        }
        stack.extend((child, level + 1, node.clock) for child in reversed(node.children))


@register_model_view(TimingDomain, "tree", path="tree")
class TimingDomainTreeView(generic.ObjectView):
    """Show the clocks of a domain under their rank 1 upstream clocks."""

    queryset = TimingDomain.objects.all()
    template_name = "netbox_timing/timingdomain_tree.html"
    tab = ViewTab(label=_("Timing tree"), weight=1000)

    def get_extra_context(self, request: HttpRequest, instance: TimingDomain) -> dict[str, Any]:
        """Return the tree with its budget results and warnings as the user may see it."""
        tree = domain_tree(instance, request.user)
        return {
            "tree": tree,
            "rows": list(tree_rows(tree.tree)),
            "warnings": tree.warnings,
            "warnings_hidden": tree.warnings_hidden,
            "hidden_rows": tree.hidden_rows,
            "has_budget": has_budget(instance),
            "planning_note": PLANNING_NOTE,
        }


@register_model_view(TimingDomain, "activate", path="activate")
class TimingDomainActivateView(QuestionView):
    """Choose planned clocks of a domain and set them to active."""

    queryset = TimingDomain.objects.all()
    additional_permissions = ("netbox_timing.view_clocknode", "netbox_timing.change_clocknode")
    template_name = "netbox_timing/timingdomain_activate.html"

    def get(self, request: HttpRequest, **kwargs: Any) -> HttpResponse:
        """Show the planned clocks, all of them chosen, with the reasons of those that cannot be activated."""
        domain = self.get_object(**kwargs)
        return self.respond(request, domain, **self.selection(request, domain))

    def post(self, request: HttpRequest, **kwargs: Any) -> HttpResponse:
        """Activate the chosen clocks; a refusal is shown on the same page with the selection as it was sent."""
        domain = self.get_object(**kwargs)
        # A text that is no ID becomes 0, an ID no clock has, so that it is refused and not passed over.
        chosen = [int(pk) if pk.isdecimal() and len(pk) < 19 else 0 for pk in request.POST.getlist("clocks")]
        try:
            activated = activate(domain, request.user, chosen)
        except ActionRefused as refusal:
            return self.respond(request, domain, **self.selection(request, domain, chosen, refusal))
        text = ngettext("%(count)d clock is now active.", "%(count)d clocks are now active.", len(activated))
        messages.success(request, text % {"count": len(activated)})
        return redirect(domain.get_absolute_url())

    @staticmethod
    def selection(
        request: HttpRequest,
        domain: TimingDomain,
        chosen: Collection[int] | None = None,
        refusal: ActionRefused | None = None,
    ) -> dict[str, Any]:
        """Return the planned clocks that the user may view, whether each is chosen, and why it cannot be activated.

        Without ``chosen``, all clocks are chosen that the user may change.
        """
        planned = ClockNode.objects.filter(domain=domain, status=ClockStatusChoices.PLANNED)
        clocks = named_clocks(planned.restrict(request.user, "view"))
        changeable = set(planned.restrict(request.user, "change").order_by().values_list("pk", flat=True))
        listed = {clock.pk for clock in clocks}
        if chosen is None:
            chosen = [clock.pk for clock in clocks if clock.pk in changeable]
        if refusal is not None:
            failures = refusal.failures
        else:
            failures = tuple(activation_failures(domain, request.user, chosen)) if chosen else ()
        reasons = {failure.id: failure.reason for failure in failures}
        return {
            "rows": [
                {
                    "clock": clock,
                    "chosen": clock.pk in chosen,
                    "changeable": clock.pk in changeable,
                    "reason": reasons.get(clock.pk, ""),
                }
                for clock in clocks
            ],
            "all_chosen": bool(changeable & listed) and changeable & listed <= set(chosen),
            "refusal": refusal,
            "other_failures": [failure for failure in failures if failure.id not in listed],
            "hidden_rows": len(clocks) < planned.count(),
        }


@register_model_view(TimingDomain, "failure", path="failure")
class TimingDomainFailureView(QuestionView):
    """Answer what happens when a clock of the domain fails."""

    queryset = TimingDomain.objects.all()
    template_name = "netbox_timing/timingdomain_failure.html"
    tab = ViewTab(label=_("Failure question"), weight=1100)

    def get(self, request: HttpRequest, **kwargs: Any) -> HttpResponse:
        """Show the active clocks to choose from."""
        domain = self.get_object(**kwargs)
        return self.respond(request, domain, form=FailureForm(clocks=self.active_clocks(request, domain)))

    def post(self, request: HttpRequest, **kwargs: Any) -> HttpResponse:
        """Show what the other clocks do when the chosen one fails."""
        domain = self.get_object(**kwargs)
        form = FailureForm(request.POST, clocks=self.active_clocks(request, domain))
        try:
            failed = find_failed_clock(domain, request.user, request.POST.get("clock"))
        except ValidationError as error:
            form.refuse("clock", error)
            return self.respond(request, domain, form=form)
        result = answer_failure(failed, request.user)
        return self.respond(request, domain, form=form, result=result, groups=self.groups(result))

    @staticmethod
    def active_clocks(request: HttpRequest, domain: TimingDomain) -> list[ClockNode]:
        """Return the active clocks of the domain that the user may view."""
        rows = ClockNode.objects.restrict(request.user, "view").filter(domain=domain, status=ClockStatusChoices.ACTIVE)
        return named_clocks(rows)

    @staticmethod
    def groups(result: FailureResult) -> list[dict[str, Any]]:
        """Return the three groups of clocks with their headings; a hidden upstream clock is not named."""

        def row(entry: FailureEntry) -> dict[str, Any]:
            """Return one clock with the clock it follows, or None in its place when that one is hidden."""
            source = entry.source
            return {
                "clock": entry.clock,
                "rank": entry.rank,
                "source": source,
                "upstream": source.upstream.clock if source is not None and not entry.source_hidden else None,
                "free_running": entry.free_running,
            }

        return [
            {
                "title": gettext("Keep their primary source"),
                "color": "green",
                "empty": gettext("No clock keeps its primary source."),
                "rows": [row(entry) for entry in result.primary],
            },
            {
                "title": gettext("Move to a fallback"),
                "color": "yellow",
                "empty": gettext("No clock moves to a fallback."),
                "rows": [row(entry) for entry in result.fallback],
            },
            {
                "title": gettext("Go into holdover"),
                "color": "red",
                "empty": gettext("No clock goes into holdover."),
                "rows": [row(entry) for entry in result.holdover],
            },
        ]


@register_model_view(TimingDomain, "drift", path="drift")
class TimingDomainDriftView(QuestionView):
    """Compare a list of observed port states with the plan of the domain."""

    queryset = TimingDomain.objects.all()
    template_name = "netbox_timing/timingdomain_drift.html"
    tab = ViewTab(label=_("Drift check"), weight=1200)

    def get(self, request: HttpRequest, **kwargs: Any) -> HttpResponse:
        """Show the form that takes the list."""
        return self.respond(request, self.get_object(**kwargs), form=DriftForm())

    def post(self, request: HttpRequest, **kwargs: Any) -> HttpResponse:
        """Show how the list differs from the plan; nothing is stored."""
        domain = self.get_object(**kwargs)
        form = DriftForm(request.POST, request.FILES)
        if not form.is_valid():
            return self.respond(request, domain, form=form)
        try:
            result = compare(domain, load_text(form.cleaned_data["content"]), request.user)
        except ValidationError as error:
            form.refuse(form.cleaned_data["origin"], error)
            return self.respond(request, domain, form=form)
        return self.respond(request, domain, form=form, result=result, groups=self.groups(result))

    @staticmethod
    def groups(result: DriftResult) -> list[dict[str, Any]]:
        """Return the five groups of clocks with their headings; the last one has no entries to show."""
        return [
            {"title": title, "color": color, "clocks": clocks, "ranks": ranks, "entries": entries}
            for title, color, clocks, ranks, entries in (
                (gettext("Follow their primary source"), "green", result.primary, False, True),
                (gettext("Follow a fallback"), "yellow", result.fallback, True, True),
                (gettext("Follow a parent that is not in their source plan"), "red", result.not_in_plan, False, True),
                (gettext("Have no port in state slave"), "orange", result.no_slave_port, False, True),
                (gettext("Have no entries"), "gray", result.no_entries, False, False),
            )
        ]
