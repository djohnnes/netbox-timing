"""The tables of the four lists: what a cell shows, what the export writes and how many queries a list needs."""

from typing import Any

from django.db import connection
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from netbox_timing import tables
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.tests.base import TimingObjectsMixin

MODELS: tuple[Any, ...] = (TimingDomain, ClockNode, TimingPort, TimingSource)


class TableTest(TimingObjectsMixin, TestCase):
    """The tables of domains, clocks, ports and sources."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a small plan and a user who may view it."""
        cls.domain = cls.make_domain("Metro")
        cls.chain = cls.make_chain(cls.domain, ("Roof", "Cellar"), ("t-gm", "t-bc"))
        cls.user = cls.make_user("reader", *(f"netbox_timing.view_{model._meta.model_name}" for model in MODELS))

    @staticmethod
    def table(model: Any, rows: Any = None) -> Any:
        """Return the table of a model."""
        return getattr(tables, f"{model.__name__}Table")(model.objects.all() if rows is None else rows)

    def cells(self, row: Any) -> Any:
        """Return the table row of one object."""
        return self.table(type(row), type(row).objects.filter(pk=row.pk)).rows[0]

    def test_hexadecimal_cells(self) -> None:
        """Accuracy and variance are shown and exported with ``0x``, zero too, and an empty value as nothing."""
        studio = self.make_domain("Studio", "ieee1588-e2e")
        for name, values, shown in (
            ("One", (0x21, 0x4E5D), ("0x21", "0x4E5D")),
            ("Two", (0, 0), ("0x00", "0x0000")),
            ("Three", (None, None), ("—", "—")),
        ):
            clock = self.make_clock(
                studio, name, "ordinary", clock_accuracy=values[0], offset_scaled_log_variance=values[1]
            )
            row = self.cells(clock)
            with self.subTest(values=values):
                fields = ("clock_accuracy", "offset_scaled_log_variance")
                self.assertEqual(tuple(row.get_cell(field) for field in fields), shown)
                exported = tuple(None if text == "—" else text for text in shown)
                self.assertEqual(tuple(row.get_cell_value(field) for field in fields), exported)

    def test_labels_and_colours_of_choices(self) -> None:
        """Choices are shown by their labels, and the status in its colour."""
        clock = self.chain.gm
        for status, badge in (
            ("planned", '<span class="badge text-bg-cyan">Planned</span>'),
            ("active", '<span class="badge text-bg-green">Active</span>'),
            ("decommissioning", '<span class="badge text-bg-yellow">Decommissioning</span>'),
        ):
            ClockNode.objects.filter(pk=clock.pk).update(status=status)
            with self.subTest(status=status):
                self.assertEqual(self.cells(clock).get_cell("status"), badge)
        self.assertIn(">T-GM<", self.cells(clock).get_cell("role"))
        self.assertIn(">PRTC-A<", self.cells(clock).get_cell("primary_reference"))
        self.assertIn(">G.8275.1<", self.cells(self.domain).get_cell("profile"))
        self.assertIn(">Ethernet<", self.cells(self.domain).get_cell("transport"))
        self.assertIn(">E2E<", self.cells(self.domain).get_cell("delay_mechanism"))

    def test_receiving_port_without_its_clock(self) -> None:
        """A source names its clock once: the receiving port shows the interface, and the export the whole name."""
        source = self.chain.sources[2, 1]
        row = self.cells(source)
        self.assertEqual(row.get_cell("port"), f'<a href="{source.port.get_absolute_url()}">up</a>')
        self.assertEqual(row.get_cell_value("port"), "Cellar (Metro) up")
        self.assertIn(">Roof (Metro) down</a>", row.get_cell("upstream"))

    def test_default_columns_lead_to_the_row(self) -> None:
        """A list shows a link to each row without any choice of columns."""
        self.client.force_login(self.user)
        for model in MODELS:
            with self.subTest(model=model.__name__):
                response = self.client.get(reverse(f"plugins:netbox_timing:{model._meta.model_name}_list"))
                for row in model.objects.all():
                    self.assertContains(response, f'<a href="{row.get_absolute_url()}">')

    def test_every_column_can_be_sorted(self) -> None:
        """Sorting by any column, in both directions, keeps every row."""
        for model in MODELS:
            for column in self.table(model).columns:
                if not column.orderable or column.name == "actions":
                    continue
                for order in (column.name, f"-{column.name}"):
                    with self.subTest(model=model.__name__, order=order):
                        table = self.table(model)
                        table.order_by = order
                        self.assertEqual(len(list(table.rows)), model.objects.count())

    def test_no_query_per_row(self) -> None:
        """A table with all columns needs the same number of queries for few and for many rows."""
        before = {model: self.count_queries(model) for model in MODELS}
        rows = {model: model.objects.count() for model in MODELS}
        for number in range(4):
            domain = self.make_domain(f"Domain {number}")
            upper, lower = (self.make_clock(domain, self.make_device(None), role) for role in ("t-gm", "t-bc"))
            self.make_source(self.make_port(lower, "up"), self.make_port(upper, "down"))
        # Devices without a name are shown by their device type, which the first count had no need to load.
        self.chain.gm.device.__class__.objects.filter(name__isnull=False).update(name=None)
        for model in MODELS:
            with self.subTest(model=model.__name__):
                self.assertGreater(model.objects.count(), rows[model])
                self.assertEqual(self.count_queries(model), before[model])

    def count_queries(self, model: Any) -> int:
        """Return the number of queries a table of all rows with all columns needs."""
        request = RequestFactory().get("/")
        request.user = self.user
        table = self.table(model)
        for column in table.columns.iterall():
            table.columns.show(column.name)
        table._apply_prefetching()
        with CaptureQueriesContext(
            connection,
        ) as queries:
            table.as_html(request)
        return len(queries)
