"""What the lists, the search, the menu and the addresses of the plugin offer."""

from typing import Any
from unittest import mock

from django.db import connection
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django_tables2 import Column
from netbox.registry import registry
from netbox.tables import columns

from netbox_timing import filtersets, search, tables
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.tables.columns import HexColumn, PortOfClockColumn, RelatedRowColumn
from netbox_timing.tests.base import TimingObjectsMixin

MODELS: tuple[Any, ...] = (TimingDomain, ClockNode, TimingPort, TimingSource)

LINK = (Column, True)
CHOICE = (columns.ChoiceFieldColumn, False)
YES_NO = (columns.BooleanColumn, False)
HEX = (HexColumn, False)
RELATED = (RelatedRowColumn, True)
# Table -> column that is more than a plain text -> its type and whether it links to a row.
COLUMNS: dict[str, dict[str, tuple[type[Column], bool]]] = {
    "TimingDomainTable": {
        "name": LINK,
        "profile": CHOICE,
        "transport": CHOICE,
        "delay_mechanism": CHOICE,
        "synce_option": CHOICE,
    },
    "ClockNodeTable": {
        "device": RELATED,
        "domain": LINK,
        "status": CHOICE,
        "role": CHOICE,
        "primary_reference": CHOICE,
        "performance_class": CHOICE,
        "slave_only": YES_NO,
        "clock_accuracy": HEX,
        "offset_scaled_log_variance": HEX,
    },
    "TimingPortTable": {
        "clock": RELATED,
        "interface": LINK,
        "ip_address": LINK,
        "multicast_address": CHOICE,
        "synce_ql_out": CHOICE,
        "synce_ql_in_expected": CHOICE,
        "master_only": YES_NO,
        "synce_enabled": YES_NO,
    },
    "TimingSourceTable": {"clock": RELATED, "port": (PortOfClockColumn, True), "upstream": RELATED},
}
# Table -> all columns in the order in which a list shows them.
ORDER: dict[str, tuple[str, ...]] = {
    "TimingDomainTable": (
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
    ),
    "ClockNodeTable": (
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
    ),
    "TimingPortTable": (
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
    ),
    "TimingSourceTable": (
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
    ),
}
# Table and column -> the rows that are read at once for the texts of the column.
READ_AT_ONCE: dict[tuple[str, str], set[str]] = {
    ("ClockNodeTable", "device"): {"device__virtual_chassis", "device__device_type__manufacturer"},
    **{
        (table, "clock"): {
            "clock__domain",
            "clock__device",
            "clock__device__virtual_chassis",
            "clock__device__device_type__manufacturer",
        }
        for table in ("TimingPortTable", "TimingSourceTable")
    },
    **{
        ("TimingSourceTable", port): {
            f"{port}__interface",
            f"{port}__clock",
            f"{port}__clock__domain",
            f"{port}__clock__device",
            f"{port}__clock__device__virtual_chassis",
            f"{port}__clock__device__device_type__manufacturer",
        }
        for port in ("port", "upstream")
    },
}

# Filter set -> filter -> field it compares, field of the related row a value names, and label.
RELATED_FILTERS: dict[str, dict[str, tuple[str, str | None, str]]] = {
    "ClockNodeFilterSet": {
        "device_id": ("device_id", None, "Device (ID)"),
        "device": ("device__name", "name", "Device (name)"),
        "domain_id": ("domain_id", None, "Timing domain (ID)"),
        "domain": ("domain__name", "name", "Timing domain (name)"),
    },
    **{
        name: {
            "clock_id": ("clock_id", None, "Clock (ID)"),
            "device_id": ("clock__device", None, "Device of the clock (ID)"),
            "device": ("clock__device__name", "name", "Device of the clock (name)"),
            "domain_id": ("clock__domain", None, "Timing domain (ID)"),
            "domain": ("clock__domain__name", "name", "Timing domain (name)"),
            **own,
        }
        for name, own in {
            "TimingPortFilterSet": {
                "interface_id": ("interface_id", None, "Interface (ID)"),
                "interface": ("interface__name", None, "Interface (name)"),
                "ip_address_id": ("ip_address_id", None, "IP address (ID)"),
            },
            "TimingSourceFilterSet": {
                "port_id": ("port_id", None, "Receiving port (ID)"),
                "upstream_id": ("upstream_id", None, "Upstream port (ID)"),
            },
        }.items()
    },
}
CHOICE_FILTERS = {
    "TimingDomainFilterSet": ("profile", "transport", "delay_mechanism", "synce_option"),
    "ClockNodeFilterSet": ("status", "role", "primary_reference", "performance_class"),
    "TimingPortFilterSet": ("multicast_address", "synce_ql_out", "synce_ql_in_expected"),
}

# Index -> model, texts with their weights (a lower weight comes first), and what is shown beside a found row.
INDEXES: list[tuple[Any, tuple[tuple[str, int], ...], tuple[str, ...]]] = [
    (
        TimingDomain,
        (("name", 100), ("description", 500), ("comments", 5000)),
        ("profile", "domain_number", "description"),
    ),
    (
        ClockNode,
        (("device", 100), ("holdover_spec", 300), ("description", 500), ("comments", 5000)),
        ("status", "role", "description"),
    ),
    (TimingPort, (("interface", 100),), ()),
    (TimingSource, (("clock", 100),), ()),
]

PATHS: dict[Any, str] = {
    TimingDomain: "domains",
    ClockNode: "clocks",
    TimingPort: "ports",
    TimingSource: "sources",
}
LIST_PAGES = {"list": "", "add": "add/", "bulk_import": "import/", "bulk_edit": "edit/", "bulk_delete": "delete/"}
ROW_PAGES = {"": "", "_edit": "edit/", "_delete": "delete/", "_journal": "journal/", "_changelog": "changelog/"}
OWN_PAGES: dict[Any, tuple[str, ...]] = {
    TimingDomain: ("tree", "activate", "failure", "drift"),
    TimingSource: ("make-primary",),
}


class DeclaredTablesTest(SimpleTestCase):
    """The columns of the four lists."""

    def test_types_and_links_of_columns(self) -> None:
        """Choices, yes or no values, hexadecimal numbers and related rows have columns of their own kind."""
        for name, expected in COLUMNS.items():
            with self.subTest(table=name):
                found = getattr(tables, name).base_columns
                self.assertEqual({c: (type(found[c]), bool(found[c].link)) for c in expected}, expected)

    def test_tags_lead_to_the_list(self) -> None:
        """A tag in a list leads to the same list, filtered by the tag."""
        for model in MODELS:
            with self.subTest(model=model.__name__):
                column = getattr(tables, f"{model.__name__}Table").base_columns["tags"]
                self.assertEqual(
                    column.extra_context["url_name"], f"plugins:netbox_timing:{model._meta.model_name}_list"
                )

    def test_rows_read_at_once(self) -> None:
        """A column whose text is made of further rows names all of them, so that they are read at once."""
        for (table, column), expected in READ_AT_ONCE.items():
            with self.subTest(table=table, column=column):
                self.assertEqual(set(getattr(tables, table).base_columns[column].prefetch_related), expected)


class DeclaredFilterSetsTest(SimpleTestCase):
    """The filters that a list and the REST API offer."""

    def test_filters_by_related_rows(self) -> None:
        """A filter by a related row compares the right field, has a label and never multiplies rows."""
        for name, filters in RELATED_FILTERS.items():
            for filter_name, expected in filters.items():
                with self.subTest(filterset=name, filter=filter_name):
                    found = getattr(filtersets, name).base_filters[filter_name]
                    self.assertEqual((found.field_name, found.extra.get("to_field_name"), found.label), expected)
                    # A text filter of NetBox removes double rows itself.
                    self.assertEqual(found.distinct, filter_name == "interface")

    def test_filters_by_choices(self) -> None:
        """A filter by a choice takes several values and needs no step that removes double rows."""
        for name, filters in CHOICE_FILTERS.items():
            for filter_name in filters:
                with self.subTest(filterset=name, filter=filter_name):
                    found = getattr(filtersets, name).base_filters[filter_name]
                    self.assertEqual(type(found).__name__, "MultipleChoiceFilter")
                    self.assertIs(found.distinct, False)


class DeclaredSearchTest(SimpleTestCase):
    """The indexes of the global search."""

    def test_indexed_texts_and_weights(self) -> None:
        """Each model has one index with its texts, their weights and the values shown beside a found row."""
        found = [(index.model, tuple(index.fields), tuple(index.display_attrs)) for index in search.indexes]
        self.assertEqual(found, INDEXES)

    def test_lookup_paths(self) -> None:
        """A related row is searched by its name."""
        self.assertEqual(
            [index.lookup_paths() for index in search.indexes],
            [
                ["name", "description", "comments"],
                ["device__name", "holdover_spec", "description", "comments"],
                ["interface__name"],
                ["clock__device__name"],
            ],
        )


class DeclaredMenuTest(SimpleTestCase):
    """The menu of the plugin."""

    def test_menu(self) -> None:
        """One menu leads to the four lists and to the pages that add and import rows, each with its permission."""
        (menu,) = [menu for menu in registry["plugins"]["menus"] if menu.label == "Network timing"]
        self.assertEqual(menu.icon_class, "mdi mdi-clock-outline")
        (group,) = menu.groups
        self.assertEqual(group.label, "Timing plan")
        found = [
            (
                item.link,
                str(item.link_text),
                list(item.permissions),
                [(b.link, str(b.title), b.icon_class, list(b.permissions)) for b in item.buttons],
            )
            for item in group.items
        ]
        expected = []
        for model, text in (
            ("timingdomain", "Timing domains"),
            ("clocknode", "Clocks"),
            ("timingport", "Ports"),
            ("timingsource", "Sources"),
        ):
            page, add = f"plugins:netbox_timing:{model}", [f"netbox_timing.add_{model}"]
            buttons = [
                (f"{page}_add", "Add", "mdi mdi-plus-thick", add),
                (f"{page}_bulk_import", "Import", "mdi mdi-upload", add),
            ]
            expected.append((f"{page}_list", text, [f"netbox_timing.view_{model}"], buttons))
        self.assertEqual(found, expected)


class DeclaredAddressesTest(SimpleTestCase):
    """The addresses of the pages and of the REST API."""

    def test_pages(self) -> None:
        """Every page has its documented address below ``/plugins/timing/``."""
        for model, path in PATHS.items():
            name, start = f"plugins:netbox_timing:{model._meta.model_name}", f"/plugins/timing/{path}/"
            pages: dict[tuple[str, int | None], str] = {
                (f"{name}_{page}", None): f"{start}{end}" for page, end in LIST_PAGES.items()
            }
            pages |= {(f"{name}{page}", 7): f"{start}7/{end}" for page, end in ROW_PAGES.items()}
            pages |= {(f"{name}_{page.replace('-', '_')}", 7): f"{start}7/{page}/" for page in OWN_PAGES.get(model, ())}
            for (page, pk), address in pages.items():
                with self.subTest(page=page):
                    self.assertEqual(reverse(page, kwargs={"pk": pk} if pk else None), address)

    def test_rest_api(self) -> None:
        """Every model has its list and its single rows below ``/api/plugins/timing/``."""
        for model, path in PATHS.items():
            name, start = f"plugins-api:netbox_timing-api:{model._meta.model_name}", f"/api/plugins/timing/{path}/"
            with self.subTest(model=model.__name__):
                self.assertEqual(reverse(f"{name}-list"), start)
                self.assertEqual(reverse(f"{name}-detail", kwargs={"pk": 7}), f"{start}7/")


class RowsReadAtOnceTest(TimingObjectsMixin, TestCase):
    """How many queries a table needs, and what a changed name does to the search."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create a small plan and a user who may view it."""
        cls.chain = cls.make_chain(cls.make_domain("Metro"), ("Roof", "Cellar"), ("t-gm", "t-bc"))
        cls.user = cls.make_user("reader", *(f"netbox_timing.view_{model._meta.model_name}" for model in MODELS))

    def test_order_of_columns(self) -> None:
        """A list shows the columns the plugin names in a fixed order; NetBox may add columns of its own."""
        for name, expected in ORDER.items():
            with self.subTest(table=name):
                table = getattr(tables, name)
                bases = [base for base in table.__mro__ if not base.__module__.startswith("netbox_timing")]
                inherited = {column for base in bases for column in getattr(base, "base_columns", ())} - set(expected)
                self.assertEqual(tuple(column for column in table([]).sequence if column not in inherited), expected)

    def test_table_of_a_selection(self) -> None:
        """A table that is shown without NetBox's own setup reads the texts of all rows at once."""
        # The first call fills caches such as the one of the content types.
        for model in MODELS:
            self.queries_for_texts(model)
        few = {model: self.queries_for_texts(model) for model in MODELS}
        for number in range(3):
            domain = self.make_domain(f"Domain {number}")
            upper, lower = (self.make_clock(domain, f"{role} {number}", role) for role in ("t-gm", "t-bc"))
            self.make_source(self.make_port(lower, "up"), self.make_port(upper, "down"))
        for model in MODELS:
            with self.subTest(model=model.__name__):
                self.assertEqual(self.queries_for_texts(model), few[model])

    def queries_for_texts(self, model: Any) -> int:
        """Return the number of queries for every cell of a table of all rows."""
        with CaptureQueriesContext(connection) as queries:
            table = getattr(tables, f"{model.__name__}Table")(model.objects.all())
            for row in table.rows:
                for column in ("clock", "device", "domain", "interface", "port", "upstream", "tenant"):
                    if column in table.columns.names():
                        row.get_cell(column)
        return len(queries)

    def test_list_reads_only_what_its_columns_need(self) -> None:
        """A list does not read the rows of a column that is not shown."""
        address = self.make_address(self.chain.sources[2, 1].port.interface, "192.0.2.1/24")
        TimingPort.objects.update(ip_address=address)
        request = RequestFactory().get("/")
        request.user = self.user
        table = tables.TimingPortTable(TimingPort.objects.all())
        with CaptureQueriesContext(connection) as queries:
            table.configure(request)
            table.as_html(request)
        self.assertFalse([query["sql"] for query in queries if 'FROM "ipam_ipaddress"' in query["sql"]])

    def test_changed_names_are_indexed_again(self) -> None:
        """A changed device or interface indexes its rows again; a new one, and one from a fixture, does not."""
        source = self.chain.sources[2, 1]
        device, interface = source.clock.device, source.port.interface
        for sender, instance, rows in (
            (search.index_renamed_device, device, [[source.clock], [source]]),
            (search.index_renamed_interface, interface, [[source.port]]),
        ):
            for created, raw in ((True, False), (False, True), (True, True)):
                with (
                    self.subTest(sender=sender.__name__, created=created, raw=raw),
                    mock.patch.object(search.search_backend, "cache") as cache,
                    self.assertNumQueries(0),
                ):
                    sender(instance=instance, created=created, raw=raw)
                    cache.assert_not_called()
            with self.subTest(sender=sender.__name__), mock.patch.object(search.search_backend, "cache") as cache:
                sender(instance=instance, created=False)
                self.assertEqual([list(call.args[0]) for call in cache.call_args_list], rows)

    def test_device_without_clocks_is_not_indexed(self) -> None:
        """A changed device without a clock costs one query and indexes nothing."""
        device = self.make_device("Spare")
        with mock.patch.object(search.search_backend, "cache") as cache, self.assertNumQueries(1):
            search.index_renamed_device(instance=device, created=False)
        cache.assert_not_called()

    def test_device_without_a_name_has_no_text(self) -> None:
        """A clock and a source on a device without a name have no text of a device in the search."""
        source = self.chain.sources[2, 1]
        source.clock.device.name = None
        self.assertIsNone(search.ClockNodeIndex.get_field_value(source.clock, "device"))
        self.assertIsNone(search.TimingSourceIndex.get_field_value(source, "clock"))

    def test_names_are_read_with_the_rows(self) -> None:
        """Indexing the rows of a changed device or interface needs no further query for a name."""
        source = self.chain.sources[2, 1]
        given: list[Any] = []
        with mock.patch.object(search.search_backend, "cache", side_effect=lambda rows: given.append(list(rows))):
            search.index_renamed_device(instance=source.clock.device, created=False)
            search.index_renamed_interface(instance=source.port.interface, created=False)
        clocks, sources, ports = given
        with self.assertNumQueries(0):
            self.assertEqual(search.ClockNodeIndex.get_field_value(clocks[0], "device"), "Cellar")
            self.assertEqual(search.TimingSourceIndex.get_field_value(sources[0], "clock"), "Cellar")
            self.assertEqual(search.TimingPortIndex.get_field_value(ports[0], "interface"), "up")
