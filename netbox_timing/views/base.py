"""What several pages of netbox-timing share."""

from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from copy import copy
from typing import Any

from django.db.models import (
    Model,
    ProtectedError,
    QuerySet,
    RestrictedError,
    prefetch_related_objects,
)
from django.forms import Form
from django.http import HttpRequest, HttpResponse, QueryDict
from django.shortcuts import render
from netbox.object_actions import AddObject, BulkDelete, BulkEdit, BulkExport, BulkImport
from netbox.views import generic
from users.models import User
from utilities.forms import restrict_form_fields
from utilities.htmx import htmx_partial
from utilities.querysets import RestrictedQuerySet

from ..collisions import refuse_collision_at_once
from ..csv_export import export_response
from ..locking import lock_plans_of
from ..models import ClockNode, TimingPort, TimingSource
from ..save_order import ORDER_FIELDS, Change, changed, in_order, save_order
from ..tables.columns import CLOCK_TEXT, PORT_TEXT, SOURCE_TEXT


def visible_ids(user: User, model: type[Model], ids: Iterable[int]) -> set[int]:
    """Return those of the given IDs whose rows the user may view."""
    visible = model.objects.restrict(user, "view").filter(pk__in=set(ids))
    return set(visible.order_by().values_list("pk", flat=True))


def handed_over(request: HttpRequest, parent: str, *names: str) -> dict[str, str]:
    """Return those of the named values that the page was opened with, for example by Clone, while they still hold.

    They hold as long as the row or choice in the field ``parent`` is the one they came with. When a form is loaded
    again, the browser sends the values it shows now; the address of the page still names those it was opened with.
    """
    opened = request.GET
    if htmx_partial(request):
        opened = QueryDict(request.headers.get("HX-Current-URL", "").partition("?")[2].partition("#")[0])
    if opened.get(parent) != request.GET.get(parent):
        return {}
    return {name: opened[name] for name in names if name in opened}


class ExportWithImportFile(BulkExport):
    """The export button of NetBox with a further entry: the file that the CSV import reads."""

    template_name = "netbox_timing/buttons/export.html"

    @classmethod
    def get_context(cls, context: Any, model: type[Model]) -> dict[str, Any]:
        """Leave out an export template named ``import``: its address answers with the export for import."""
        button = super().get_context(context, model)
        button["export_templates"] = button["export_templates"].exclude(name="import")
        return button


class TimingListView(generic.ObjectListView):
    """A list with the export for import; the rows have no name that could be changed in bulk."""

    actions = (AddObject, BulkImport, ExportWithImportFile, BulkEdit, BulkDelete)

    def get(self, request: HttpRequest) -> HttpResponse:
        """Answer ``?export=import`` with the filtered rows as an import file, and all else as NetBox does."""
        if request.GET.get("export") != "import":
            return super().get(request)
        rows = self.filterset(request.GET, self.queryset, request=request).qs
        return export_response(rows, request.user)


class VisibleChoicesEditView(generic.ObjectEditView):
    """Add or edit one row with a form that never works with a related row the user may not view.

    NetBox restricts the choices of a form only after the form is built. The forms of this plugin
    read the chosen clock while they are built and offer what suits it. So the IDs a request brings
    are checked before that.
    """

    def alter_object(self, obj: Model, request: HttpRequest, url_args: Any, url_kwargs: Any) -> Model:
        """Take hidden related rows out of the request; NetBox calls this before it builds the form."""
        obj = super().alter_object(obj, request, url_args, url_kwargs)
        if request.method == "POST":
            # An unknown ID stays in its place, so that the form refuses it and no stored value is lost.
            request.POST = self.without_hidden(request.POST, request.user, "0")
            return obj
        given = self.without_hidden(request.GET, request.user)
        for name, model in self.related_models().items():
            stored = getattr(obj, f"{name}_id", None)
            if name not in given and stored is not None and not visible_ids(request.user, model, [stored]):
                given[name] = ""
        request.GET = given
        return obj

    def related_models(self) -> dict[str, type[Model]]:
        """Return the fields of the form that name related rows with permissions, and their models."""
        fields = self.form.base_fields.items()
        return {
            name: field.queryset.model
            for name, field in fields
            if isinstance(getattr(field, "queryset", None), RestrictedQuerySet)
        }

    def without_hidden(self, given: QueryDict, user: User, instead: str | None = None) -> QueryDict:
        """Return a copy of the values in which every ID of a row the user may not view is left out or replaced.

        A text that is no ID is treated in the same way, so that hidden and unknown rows look alike.
        """
        values = given.copy()
        for field, model in self.related_models().items():
            # NetBox puts this prefix before the names in the window that adds a related row.
            for name in (field, f"quickadd-{field}"):
                sent = [value for value in values.getlist(name) if value]
                if not sent:
                    continue
                ids = {value: int(value) for value in sent if value.isdecimal() and len(value) < 19}
                visible = visible_ids(user, model, ids.values())
                kept = [value if ids.get(value) in visible else instead for value in sent]
                kept = [value for value in kept if value is not None]
                if kept:
                    values.setlist(name, kept)
                else:
                    del values[name]
        return values


class NamedDependentsDeleteView(generic.ObjectDeleteView):
    """Delete one row; the page names the rows that go with it or stand in the way.

    NetBox reads these rows without the clocks, devices and interfaces their texts are made of. Here
    those are read at once, and not row by row. NetBox offers no public method around either step.
    """

    @staticmethod
    def read_texts(rows: Iterable[Any]) -> None:
        """Read what the texts of the clocks, ports and sources among the rows need."""
        by_model: dict[type[Model], list[Model]] = defaultdict(list)
        for row in rows:
            by_model[type(row)].append(row)
        for model, paths in ((ClockNode, CLOCK_TEXT), (TimingPort, PORT_TEXT), (TimingSource, SOURCE_TEXT)):
            prefetch_related_objects(by_model[model], *paths)

    def _get_dependent_objects(self, obj: Model) -> dict[type[Model], Any]:
        """Return the rows that are deleted together with the row, by model."""
        dependents = super()._get_dependent_objects(obj)
        self.read_texts(row for rows in dependents.values() for row in rows)
        return dependents

    def _handle_protected_objects(
        self, obj: Model, request: HttpRequest, exc: ProtectedError | RestrictedError
    ) -> HttpResponse:
        """Say which rows stand in the way of the deletion."""
        self.read_texts(exc.protected_objects if isinstance(exc, ProtectedError) else exc.restricted_objects)
        return super()._handle_protected_objects(obj, request, exc)


class TimingBulkImportView(generic.BulkImportView):
    """Import rows from CSV data; one that collides with a row stored at the same moment refuses the import."""

    # The positions the rows have in the file, in the order in which they are stored.
    _positions: Sequence[int] = ()

    def create_and_update_objects(self, form: Form, request: HttpRequest) -> list[Any]:
        """Lock the domains of the rows that are changed, then store the rows of the file as NetBox does."""
        with refuse_collision_at_once():
            updated = [int(record["id"]) for record in form.cleaned_data["data"] if record.get("id")]
            if updated:
                lock_plans_of(self.queryset.model.objects.filter(pk__in=updated))
            return super().create_and_update_objects(form, request)

    def _process_import_records(
        self, form: Form, request: HttpRequest, records: list[dict[str, Any]], prefetched_objects: dict[int, Any]
    ) -> list[Any]:
        """Store the rows in an order the rules allow, if any of them changes a stored row.

        NetBox offers no public method around this step.
        """
        self._positions = range(len(records))
        if prefetched_objects and len(records) > 1:
            stored = self.queryset.model.objects.in_bulk(prefetched_objects)
            self._positions = save_order([self._intended(form, request, record, stored) for record in records])
        in_order = [records[position] for position in self._positions]
        return super()._process_import_records(form, request, in_order, prefetched_objects)

    def _intended(self, form: Form, request: HttpRequest, record: dict[str, Any], stored: dict[int, Any]) -> Change:
        """Return what a row of the file is to change, read by the form that reads it again when it is stored.

        A value the form refuses is left out; NetBox reports it when the row is stored.
        """
        before = stored.get(int(record["id"])) if record.get("id") else None
        data = {name: value for name, value in record.items() if name != "id"}
        instance = copy(before) if before else self.queryset.model()
        row_form = self.model_form(data=data, instance=instance, headers=getattr(form, "_csv_headers", None))
        if before:
            for name in row_form.fields.keys() - record.keys():
                del row_form.fields[name]
        restrict_form_fields(row_form, request.user)
        row_form.is_valid()
        return Change(before, row_form.instance)

    def _compile_form_errors(self, errors: Any, index: int, prefix: str | None = None) -> list[str]:
        """Name a row by its place in the file, whenever it was stored."""
        return super()._compile_form_errors(errors, self._positions[index - 1] + 1, prefix)


class TimingBulkEditView(generic.BulkEditView):
    """Change a selection; a row that collides with one stored at the same moment refuses the whole change."""

    queryset: QuerySet

    def _update_objects(self, form: Form, request: HttpRequest) -> list[Any]:
        """Store the changed rows in an order the rules allow; NetBox offers no public method around this step."""
        chosen: QuerySet = self.queryset
        rows = chosen.filter(pk__in=form.cleaned_data["pk"])
        names = [name for name in ORDER_FIELDS[chosen.model] if name in form.changed_data]
        with refuse_collision_at_once():
            lock_plans_of(rows)
            if names:
                values = {name: form.cleaned_data[name] for name in names}
                changes = [changed(row, values) for row in rows]
                order = [changes[position].before.pk for position in save_order(changes)]
                self.queryset = in_order(chosen, order)
            try:
                return super()._update_objects(form, request)
            finally:
                # The page shows the rows in their usual order when the change is refused.
                self.queryset = chosen


class DownstreamFirstBulkDeleteView(generic.BulkDeleteView):
    """Delete a selection in an order in which no row is still the upstream of a remaining one.

    NetBox deletes the rows one after the other in the order of ``queryset``, and the port that is
    the upstream of a source is protected.
    """

    # Returns rows with every row before its upstream rows; each page names the function for its model.
    sort_rows: Callable[[Iterable[Any]], list[Any]]
    queryset: QuerySet

    def post(self, request: HttpRequest, **kwargs: Any) -> HttpResponse:
        """Put the chosen rows in order before NetBox deletes them."""
        if "_confirm" in request.POST:
            order = [row.pk for row in self.sort_rows(self.chosen_rows(request))]
            self.queryset = in_order(self.queryset, order)
        return super().post(request, **kwargs)

    def chosen_rows(self, request: HttpRequest) -> QuerySet:
        """Return the rows the request names, as NetBox reads them: a selection, or all that match the filters."""
        if request.POST.get("_all"):
            return self.filterset(request.GET, self.queryset, request=request).qs
        return self.queryset.filter(pk__in=[int(pk) for pk in request.POST.getlist("pk")])


class QuestionView(generic.ObjectView):
    """A page below a row that shows a form and answers it on the same page.

    A GET request shows the page without doing anything; only a POST request acts.
    """

    def respond(self, request: HttpRequest, instance: Model, **context: Any) -> HttpResponse:
        """Return the page of the row with the given context."""
        return render(
            request,
            self.get_template_name(),
            {
                "object": instance,
                "actions": self.get_permitted_actions(request.user, model=instance),
                "tab": self.tab,
                **context,
            },
        )
