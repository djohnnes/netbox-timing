"""What stands on the pages: their panels, links, tables and buttons, the further pages of a row, and their answers."""

import re
from collections.abc import Iterable
from dataclasses import FrozenInstanceError
from html import unescape
from types import SimpleNamespace
from typing import Any
from unittest import mock
from urllib.parse import parse_qsl, urlsplit

from core.models import ObjectType
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.db.models import Model, ProtectedError, RestrictedError
from django.http import QueryDict
from django.test import SimpleTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from extras.models import CustomField
from netbox.ui import attrs
from netbox.views.generic import BulkDeleteView, BulkEditView, BulkImportView, ObjectDeleteView
from tenancy.models import Tenant
from users.models import ObjectPermission, User

from netbox_timing import filtersets, forms, tables, views
from netbox_timing.actions import ActionRefused
from netbox_timing.analysis.drift import DriftResult
from netbox_timing.analysis.failure import FailureResult
from netbox_timing.analysis.tree import TreeNode
from netbox_timing.analysis.warnings import TimingWarning
from netbox_timing.analysis.wording import PlanText
from netbox_timing.deletion_order import sort_clocks, sort_ports
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.templatetags.netbox_timing import (
    breakable,
    breakable_columns,
    concerned_rows,
    offers_activate,
    short,
    short_link,
)
from netbox_timing.tests.pages import PageTestCase, cards, table_rows, text_of
from netbox_timing.views import (
    DeviceTimingView,
    TimingDomainDriftView,
    TimingDomainFailureView,
    TimingDomainTreeView,
    TimingSourceMakePrimaryView,
    panels,
)
from netbox_timing.views.device import ClockRow, PortRow, SourceRow
from netbox_timing.views.domain import tree_rows
from netbox_timing.views.question_forms import DriftForm, FailureForm

TEXT, NUMBER, CHOICE, YES_NO = attrs.TextAttr, attrs.NumericAttr, attrs.ChoiceAttr, attrs.BooleanAttr
RELATED, INTERVAL, VISIBLE = attrs.RelatedObjectAttr, panels.IntervalAttr, panels.VisibleObjectAttr
NS = {"format_string": "{} ns"}
EQUAL_WIDTHS = {"style": "font-monospace"}
LINK = {"linkify": True}
# Panel -> its lines from top to bottom: label, value that is read, kind, and what differs from the plain kind.
PANELS: dict[Any, list[tuple[str, str, type, dict[str, Any]]]] = {
    panels.TimingDomainPanel: [
        ("Name", "name", TEXT, {}),
        ("Tenant", "tenant", VISIBLE, LINK),
        ("Profile", "profile", CHOICE, {}),
        ("Domain number", "domain_number", NUMBER, {}),
        ("Transport", "transport", CHOICE, {}),
        ("Delay mechanism", "delay_mechanism", CHOICE, {}),
        ("SyncE option", "synce_option", CHOICE, {}),
        ("Description", "description", TEXT, {}),
    ],
    panels.BudgetLimitsPanel: [
        ("Network limit", "network_limit_ns", TEXT, NS),
        ("Dynamic allowance", "dynamic_allowance_ns", TEXT, NS),
    ],
    panels.ClockNodePanel: [
        ("Device", "device", RELATED, LINK),
        ("Domain", "domain", RELATED, LINK),
        ("Status", "status", CHOICE, {}),
        ("Role", "role", CHOICE, {}),
        ("Slave only", "slave_only", YES_NO, {}),
        ("Primary reference", "primary_reference", CHOICE, {}),
        ("Performance class", "performance_class", CHOICE, {}),
        ("Holdover specification", "holdover_spec", TEXT, {}),
        ("Description", "description", TEXT, {}),
    ],
    panels.ClockAttributesPanel: [
        ("Clock class", "clock_class", NUMBER, {}),
        ("Clock accuracy", "clock_accuracy_hex", TEXT, EQUAL_WIDTHS),
        ("Offset scaled log variance", "offset_scaled_log_variance_hex", TEXT, EQUAL_WIDTHS),
        ("Priority 1", "priority1", NUMBER, {}),
        ("Priority 2", "priority2", NUMBER, {}),
        ("Local priority", "local_priority", NUMBER, {}),
    ],
    panels.TimingPortPanel: [
        ("Clock", "clock", RELATED, LINK),
        ("Interface", "interface", RELATED, LINK),
        ("Master only", "master_only", YES_NO, {}),
        ("Local priority", "local_priority", NUMBER, {}),
        ("IP address", "ip_address", VISIBLE, LINK),
        ("Multicast address", "multicast_address", CHOICE, {}),
        ("Delay asymmetry", "delay_asymmetry_ns", TEXT, NS),
    ],
    panels.IntervalsPanel: [
        ("Announce", "log_announce_interval", INTERVAL, {}),
        ("Sync", "log_sync_interval", INTERVAL, {}),
        ("Minimum delay request", "log_min_delay_req_interval", INTERVAL, {"minimum": True}),
        ("Minimum peer delay request", "log_min_pdelay_req_interval", INTERVAL, {"minimum": True}),
    ],
    panels.SyncePanel: [
        ("SyncE enabled", "synce_enabled", YES_NO, {}),
        ("Quality level sent", "synce_ql_out", CHOICE, {}),
        ("Quality level expected", "synce_ql_in_expected", CHOICE, {}),
    ],
    panels.TimingSourcePanel: [
        ("Clock", "clock", RELATED, LINK),
        ("Rank", "rank", NUMBER, {}),
        ("Receiving port", "port", VISIBLE, LINK),
        ("Upstream port", "upstream", VISIBLE, LINK),
        ("Link time error", "link_time_error_ns", TEXT, NS),
    ],
}
# Model -> what its pages work with: filters, filter form, table, form, import form and bulk edit form.
PARTS: dict[type[Model], tuple[type, ...]] = {
    TimingDomain: (
        filtersets.TimingDomainFilterSet,
        forms.TimingDomainFilterForm,
        tables.TimingDomainTable,
        forms.TimingDomainForm,
        forms.TimingDomainImportForm,
        forms.TimingDomainBulkEditForm,
    ),
    ClockNode: (
        filtersets.ClockNodeFilterSet,
        forms.ClockNodeFilterForm,
        tables.ClockNodeTable,
        forms.ClockNodeForm,
        forms.ClockNodeImportForm,
        forms.ClockNodeBulkEditForm,
    ),
    TimingPort: (
        filtersets.TimingPortFilterSet,
        forms.TimingPortFilterForm,
        tables.TimingPortTable,
        forms.TimingPortForm,
        forms.TimingPortImportForm,
        forms.TimingPortBulkEditForm,
    ),
    TimingSource: (
        filtersets.TimingSourceFilterSet,
        forms.TimingSourceFilterForm,
        tables.TimingSourceTable,
        forms.TimingSourceForm,
        forms.TimingSourceImportForm,
        forms.TimingSourceBulkEditForm,
    ),
}


def headings(response: Any) -> list[str]:
    """Return the headings of the cards of a page from left to right and top to bottom, without their buttons."""
    return [re.sub(r" Add$", "", heading) for heading in cards(response)]


def address(url: str) -> tuple[str, dict[str, str]]:
    """Return the path of an address and its parameters."""
    parts = urlsplit(unescape(url))
    return parts.path, dict(parse_qsl(parts.query))


class PagePartTest(SimpleTestCase):
    """What the panels and the pages are made of."""

    maxDiff = None

    def test_lines_of_the_panels(self) -> None:
        """Every panel has these lines in this order."""
        for panel, lines in PANELS.items():
            with self.subTest(panel=panel.__name__):
                found = [
                    (
                        str(line.label),
                        line.accessor,
                        type(line),
                        {
                            name: value
                            for name in ("format_string", "style", "linkify", "minimum")
                            if (value := getattr(line, name, None))
                        },
                    )
                    for line in panel._attrs.values()
                ]
                self.assertEqual(found, lines)

    def test_no_related_row(self) -> None:
        """A related row that is not there is shown like every other missing value."""
        line = panels.VisibleObjectAttr("tenant", label="Tenant")
        self.assertEqual(line.render(TimingDomain(), {"name": "tenant"}), line.placeholder)

    def test_intervals_in_words(self) -> None:
        """An interval is explained from -16 to 16; beyond that the number stands alone."""
        expected = {
            -17: (-17, -17),
            -16: ("-16 (65536 per second)", "-16 (at most 65536 per second)"),
            0: ("0 (1 per second)", "0 (at most 1 per second)"),
            1: ("1 (every 2 s)", "1 (at most one every 2 s)"),
            16: ("16 (every 65536 s)", "16 (at most one every 65536 s)"),
            17: (17, 17),
            None: (None, None),
        }
        lines = [panels.IntervalAttr("log_sync_interval", minimum=minimum) for minimum in (False, True)]
        for value, texts in expected.items():
            with self.subTest(value=value):
                port = TimingPort(log_sync_interval=value)
                self.assertEqual(tuple(line.get_value(port) for line in lines), texts)

    def test_parts_of_the_pages(self) -> None:
        """The pages of a model work with its own filters, tables and forms, also for all rows that match a filter."""
        for model, (filters, filter_form, table, form, import_form, bulk_edit_form) in PARTS.items():
            expected: dict[str, dict[str, Any]] = {
                "List": {"filterset": filters, "filterset_form": filter_form, "table": table},
                "": {},
                "Edit": {"form": form},
                "Delete": {},
                "BulkImport": {"model_form": import_form, "template_name": "netbox_timing/bulk_import.html"},
                "BulkEdit": {"filterset": filters, "table": table, "form": bulk_edit_form},
                "BulkDelete": {"filterset": filters, "table": table},
            }
            for page, parts in expected.items():
                with self.subTest(model=model.__name__, page=page):
                    view = getattr(views, f"{model.__name__}{page}View")
                    self.assertIs(view.queryset.model, model)
                    self.assertEqual({name: getattr(view, name) for name in parts}, parts)

    def test_order_of_deletion(self) -> None:
        """Clocks and ports are deleted in the order made for them."""
        self.assertIs(views.ClockNodeBulkDeleteView.sort_rows, sort_clocks)
        self.assertIs(views.TimingPortBulkDeleteView.sort_rows, sort_ports)

    def test_further_pages(self) -> None:
        """The further pages have their model, their template and the permissions they need beside viewing it."""
        expected: dict[Any, tuple[str, str, tuple[str, ...]]] = {
            TimingDomainTreeView: ("timingdomain", "timingdomain_tree", ()),
            views.TimingDomainActivateView: (
                "timingdomain",
                "timingdomain_activate",
                ("netbox_timing.view_clocknode", "netbox_timing.change_clocknode"),
            ),
            TimingDomainFailureView: ("timingdomain", "timingdomain_failure", ()),
            TimingDomainDriftView: ("timingdomain", "timingdomain_drift", ()),
            TimingSourceMakePrimaryView: (
                "timingsource",
                "timingsource_make_primary",
                ("netbox_timing.change_timingsource",),
            ),
            DeviceTimingView: ("device", "device_timing", ("netbox_timing.view_clocknode",)),
        }
        for view, (model, template, permissions) in expected.items():
            with self.subTest(view=view.__name__):
                self.assertEqual(view.queryset.model._meta.model_name, model)
                self.assertEqual(view.template_name, f"netbox_timing/{template}.html")
                self.assertEqual(tuple(view.additional_permissions), permissions)
        self.assertEqual(reverse("dcim:device_timing", args=[5]), "/dcim/devices/5/timing/")


class PageValueTest(SimpleTestCase):
    """What the pages make of the rows and of the values a browser sends."""

    def test_rows_of_the_tree(self) -> None:
        """The clocks stand under each other as in the tree, each with its level and the clock above it."""
        top, left, below, right, other = (ClockNode(pk=number) for number in range(1, 6))
        inner = TreeNode(left, None, False, (TreeNode(below, None, False, ()),))
        nodes = [
            TreeNode(top, None, False, (inner, TreeNode(right, None, False, ()))),
            TreeNode(other, None, False, ()),
        ]
        rows = list(tree_rows(nodes))
        self.assertEqual(
            [(row["clock"], row["level"], len(row["dots"]), row["upstream"]) for row in rows],
            [(top, 0, 0, None), (left, 1, 1, top), (below, 2, 2, left), (right, 1, 1, top), (other, 0, 0, None)],
        )
        self.assertIs(rows[1]["node"], inner)

    def test_most_dots_of_the_tree(self) -> None:
        """A clock has one dot for each level, and never more than twelve."""
        node = TreeNode(ClockNode(pk=14), None, False, ())
        for number in range(13, 0, -1):
            node = TreeNode(ClockNode(pk=number), None, False, (node,))
        rows = list(tree_rows([node]))
        self.assertEqual([row["level"] for row in rows], list(range(14)))
        self.assertEqual([len(row["dots"]) for row in rows], [*range(13), 12])

    def test_rows_of_the_tab_stay(self) -> None:
        """The rows of the device tab cannot be changed once they are made."""
        clock, port = ClockNode(pk=1), TimingPort(pk=2)
        rows = (
            ClockRow(clock, None, ""),
            PortRow(port, clock, False),
            SourceRow(TimingSource(pk=3), clock, port, port),
        )
        for row in rows:
            with self.subTest(row=type(row).__name__), self.assertRaises(FrozenInstanceError):
                setattr(row, "clock", None)  # noqa: B010

    def test_values_that_are_no_id(self) -> None:
        """Only a number of at most 18 digits is looked up as an ID; any other text is replaced or left out."""
        longest = "9" * 18
        sent = {"clock": ["7", longest, "9" * 19, "x", "9" * 5000], "quickadd-port": ["x"], "rank": ["x"]}
        given = QueryDict(mutable=True)
        for name, values in sent.items():
            given.setlist(name, values)
        view = views.TimingSourceEditView()
        every = mock.patch("netbox_timing.views.base.visible_ids", side_effect=lambda _user, _model, ids: set(ids))
        with every:
            replaced, left_out = (view.without_hidden(given, User(), instead) for instead in ("0", None))
        self.assertEqual(
            dict(replaced.lists()), {"clock": ["7", longest, "0", "0", "0"], "quickadd-port": ["0"], "rank": ["x"]}
        )
        self.assertEqual(dict(left_out.lists()), {"clock": ["7", longest], "rank": ["x"]})


class QuestionFormTest(SimpleTestCase):
    """The forms of the failure question and the drift check."""

    @staticmethod
    def drift(text: str = "", content: bytes | None = None) -> DriftForm:
        """Return the form of the drift check with a text and, if there is content, a file."""
        files = {} if content is None else {"file": SimpleUploadedFile("states.json", content)}
        return DriftForm({"text": text}, files)

    def test_fields(self) -> None:
        """The fields have their labels and help texts, and the text is written in letters of equal widths."""
        expected = [
            ("clock", "Failed clock", "An active clock of this domain", True),
            ("file", "File", "A JSON file", False),
            ("text", "JSON text", "The same list as pasted text, in place of a file", False),
        ]
        fields = [*FailureForm(clocks=()).fields.items(), *DriftForm().fields.items()]
        self.assertEqual(
            [(name, str(field.label), str(field.help_text), field.required) for name, field in fields], expected
        )
        attributes = {"cols": "40", "rows": 12, "class": "font-monospace", "spellcheck": "false"}
        self.assertEqual(DriftForm().fields["text"].widget.attrs, attributes)

    def test_list_comes_from_the_filled_field(self) -> None:
        """The form gives the list and the name of the field it came from."""
        for form, origin, content in (
            (self.drift(text="[1]"), "text", "[1]"),
            (self.drift(content=b"[2]"), "file", b"[2]"),
        ):
            with self.subTest(origin=origin):
                self.assertTrue(form.is_valid())
                self.assertEqual((form.cleaned_data["origin"], form.cleaned_data["content"]), (origin, content))

    def test_one_of_two(self) -> None:
        """No list and two lists are refused at the file."""
        for form in (self.drift(), self.drift("[1]", b"[2]")):
            self.assertEqual(form.errors, {"file": ["Choose a file or paste a text, one of the two."]})

    def test_size_of_the_file(self) -> None:
        """A file may be as large as the limit; a larger one is refused by the form, with this message only."""
        with override_settings(DATA_UPLOAD_MAX_MEMORY_SIZE=4):
            self.assertEqual(self.drift(content=b"[10]").errors, {})
            message = "The list has 5 bytes; NetBox accepts at most 4."
            self.assertEqual(self.drift(content=b"[100]").errors, {"file": [message]})
        with override_settings(DATA_UPLOAD_MAX_MEMORY_SIZE=None):
            self.assertEqual(self.drift(content=b"[100]").errors, {})

    def test_refusal_replaces_messages(self) -> None:
        """The messages of a refusal take the place of those the field has."""
        form = FailureForm({"clock": ""}, clocks=())
        self.assertEqual(form.errors, {"clock": ["This field is required."]})
        form.refuse("clock", ValidationError(["Choose a clock.", "Any clock."]))
        self.assertEqual(form.errors, {"clock": ["Choose a clock.", "Any clock."]})


class DetailPageTest(PageTestCase):
    """The detail pages of the four models."""

    maxDiff = None

    def setUp(self) -> None:
        """Create a plan whose rows have every related row, and let the user do everything."""
        super().setUp()
        self.allow_all()
        self.tenant = Tenant.objects.create(name="Acme", slug="acme")
        self.domain = self.make_domain("Metro", "g8275-2", tenant=self.tenant)
        self.plan = self.make_chain(self.domain, roles=("t-gm", "t-bc-p", "t-bc-p", "t-tsc-p"), performance_class=None)
        self.clock = self.plan.clocks[1]
        self.source = self.plan.sources[2, 1]
        self.port = self.source.port
        self.port.ip_address = self.make_address(self.port.interface, "192.0.2.1/24")
        self.store(self.port)

    def test_panels(self) -> None:
        """Every page has its panels in this order, each with its heading."""
        expected: dict[Any, list[str]] = {
            self.domain: ["Timing Domain", "Time-error budget", "Tags", "Comments", "Warnings", "Clocks"],
            self.clock: ["Clock", "Tags", "PTP attributes", "Comments", "Ports", "Sources"],
            self.port: [
                "Timing Port",
                "Tags",
                "Message intervals (base-2 logarithm of seconds)",
                "Synchronous Ethernet",
                "Sources received on this port",
                "Sources that use this port as upstream",
            ],
            self.source: ["Timing Source", "Tags"],
        }
        for row, names in expected.items():
            with self.subTest(row=str(row)):
                self.assertEqual(headings(self.page(row.get_absolute_url())), names)

    def test_custom_fields(self) -> None:
        """Every page shows the custom fields of its row."""
        for row in (self.domain, self.clock, self.port, self.source):
            field = CustomField.objects.create(name=f"note_{row._meta.model_name}", type="text")
            field.object_types.add(ObjectType.objects.get_for_model(row))
            with self.subTest(row=str(row)):
                self.assertIn("Custom Fields", headings(self.page(row.get_absolute_url())))

    def test_links(self) -> None:
        """A related row in the first panel is a link to its page."""
        expected: dict[Any, dict[str, Any]] = {
            self.domain: {"Tenant": self.tenant},
            self.clock: {"Device": self.clock.device, "Domain": self.domain},
            self.port: {"Clock": self.clock, "Interface": self.port.interface, "IP address": self.port.ip_address},
            self.source: {"Clock": self.clock, "Receiving port": self.port, "Upstream port": self.source.upstream},
        }
        for row, linked in expected.items():
            with self.subTest(row=str(row)):
                html = self.page(row.get_absolute_url()).content.decode()
                cells = re.findall(r'<th scope="row"[^>]*>(.*?)</th>\s*<td[^>]*>(.*?)</td>', html, re.S)
                found = {text_of(label): re.findall(r'<a href="([^"]+)">([^<]*)<', cell) for label, cell in cells}
                self.assertEqual(
                    {label: links for label, links in found.items() if links},
                    {label: [(target.get_absolute_url(), str(target))] for label, target in linked.items()},
                )

    def test_hexadecimal_values_have_equal_widths(self) -> None:
        """The two values that are shown in hexadecimal have a font with equal widths."""
        html = self.page(self.plan.gm.get_absolute_url()).content.decode()
        self.assertEqual(
            re.findall(r'<span[^>]*class="font-monospace"[^>]*>([^<]*)</span>', html.partition("PTP attributes")[2]),
            ["0x21", "0x4E5D"],
        )

    def test_tables_below(self) -> None:
        """The tables below the panels list the rows of the page without the column that would repeat it.

        Their button fills in the row of the page, and leads back to it.
        """
        clock, port = {"clock": str(self.clock.pk)}, {"port": str(self.port.pk)}
        expected: dict[Any, list[tuple[str, dict[str, str], str, dict[str, str] | None]]] = {
            self.domain: [("clocks", {"domain_id": str(self.domain.pk)}, "domain", {"domain": str(self.domain.pk)})],
            self.clock: [
                ("ports", {"clock_id": str(self.clock.pk)}, "clock", clock),
                ("sources", {"clock_id": str(self.clock.pk)}, "clock", clock),
            ],
            self.port: [
                ("sources", {"port_id": str(self.port.pk)}, "port", {**clock, **port}),
                ("sources", {"upstream_id": str(self.port.pk)}, "upstream", None),
            ],
            self.source: [],
        }
        for row, listed in expected.items():
            with self.subTest(row=str(row)):
                back = {"return_url": row.get_absolute_url()}
                found = []
                for heading, body in cards(self.page(row.get_absolute_url())).items():
                    for url in re.findall(r'hx-get="([^"]+\?embedded=True[^"]*)"', body):
                        found.append((heading.endswith(" Add"), address(url)))
                self.assertEqual(
                    found,
                    [
                        (
                            added is not None,
                            (
                                f"/plugins/timing/{name}/",
                                {"embedded": "True", **filters, **back, "exclude_columns": column},
                            ),
                        )
                        for name, filters, column, added in listed
                    ],
                )
                html = self.page(row.get_absolute_url()).content.decode()
                buttons = re.findall(r'<a\b[^>]*\bhref="(/plugins/timing/[a-z]+/add/\?[^"]*return_url=[^"]+)"', html)
                self.assertEqual(
                    [address(url) for url in buttons],
                    [
                        (f"/plugins/timing/{name}/add/", {**added, **back})
                        for name, _filters, _column, added in listed
                        if added is not None
                    ],
                )


class ListPageTest(PageTestCase):
    """The lists of the four models."""

    def test_filters_and_buttons(self) -> None:
        """Every list has its own filter form and the same buttons."""
        self.allow_all()
        forms = {
            "timingdomain": "TimingDomainFilterForm",
            "clocknode": "ClockNodeFilterForm",
            "timingport": "TimingPortFilterForm",
            "timingsource": "TimingSourceFilterForm",
        }
        for name, form in forms.items():
            with self.subTest(model=name):
                response = self.page(reverse(f"plugins:netbox_timing:{name}_list"))
                self.assertEqual(type(response.context["filter_form"]).__name__, form)
                self.assertEqual(
                    [action.__name__ for action in response.context["actions"]],
                    ["AddObject", "BulkImport", "ExportWithImportFile", "BulkEdit", "BulkDelete"],
                )


class FurtherPageTest(PageTestCase):
    """The further pages of a domain and of a device."""

    def test_tabs(self) -> None:
        """The tabs have their names, their places among the tabs of NetBox, and the permission they need."""
        expected: dict[Any, tuple[str, int, str | None]] = {
            TimingDomainTreeView: ("Timing tree", 1000, None),
            TimingDomainFailureView: ("Failure question", 1100, None),
            TimingDomainDriftView: ("Drift check", 1200, None),
            DeviceTimingView: ("Timing", 2200, "netbox_timing.view_clocknode"),
        }
        for view, facts in expected.items():
            with self.subTest(view=view.__name__):
                self.assertEqual((str(view.tab.label), view.tab.weight, view.tab.permission), facts)

    def test_tab_is_marked(self) -> None:
        """Each of the three pages of a domain knows its own tab, links to it and has its name in the title."""
        self.allow_all()
        domain = self.make_domain("Metro")
        for page, name in (("tree", "Timing tree"), ("failure", "Failure question"), ("drift", "Drift check")):
            with self.subTest(page=page):
                url = reverse(f"plugins:netbox_timing:timingdomain_{page}", args=[domain.pk])
                response = self.page(url)
                html = response.content.decode()
                self.assertEqual(str(response.context["tab"].label), name)
                links = re.findall(rf'<a\b[^>]*\bhref="{re.escape(url)}"[^>]*>(.*?)</a>', html, re.S)
                self.assertIn(name, [text_of(text) for text in links])
                self.assertIn(f"Metro - {name}", text_of(html))

    def test_longest_id_to_activate(self) -> None:
        """A number of up to 18 digits is taken as the ID of a clock, and a longer one as an ID no clock has."""
        self.allow_all()
        url = reverse("plugins:netbox_timing:timingdomain_activate", args=[self.make_domain("Metro").pk])
        with mock.patch("netbox_timing.views.domain.activate", side_effect=ActionRefused("No.")) as activate:
            self.send(url, {"clocks": ["9" * 18, "9" * 19]})
        self.assertEqual(activate.call_args.args[2], [999999999999999999, 0])

    def test_buttons_of_the_row(self) -> None:
        """The pages that ask a question keep the buttons of the domain."""
        self.allow_all()
        domain = self.make_domain("Metro")
        for page in ("failure", "drift"):
            with self.subTest(page=page):
                response = self.page(reverse(f"plugins:netbox_timing:timingdomain_{page}", args=[domain.pk]))
                for button in ("edit", "delete"):
                    self.assertContains(
                        response, reverse(f"plugins:netbox_timing:timingdomain_{button}", args=[domain.pk])
                    )

    def test_tab_tells_what_is_hidden(self) -> None:
        """The tab of a device says when a clock, a port or a source is left out, and says nothing when none is."""
        plan = self.make_chain(self.make_domain("Metro"), names=("GM", "BC"), roles=("t-gm", "t-bc"))
        url = reverse("dcim:device_timing", args=[plan.clocks[1].device_id])
        models = ("clocknode", "timingport", "timingsource")
        for hidden in (*models, None):
            ObjectPermission.objects.filter(users=self.user).delete()
            self.allow("dcim.view_device", "view_timingdomain")
            for model in models:
                self.grant(self.user, f"netbox_timing.view_{model}", {"pk": 0} if model == hidden else None)
            with self.subTest(hidden=hidden):
                html = self.page(url).content.decode()
                note = "This device has clocks, ports or sources that you may not view."
                self.assertEqual(note in html, hidden is not None)
                if hidden is None:
                    self.assertNotIn("Warnings that name rows you may not view are left out.", html)

    def test_tab_names_the_clock_of_an_unused_port(self) -> None:
        """A port that no source uses is listed with its clock."""
        self.allow_all()
        clock = self.make_clock(self.make_domain("Metro"), "Router", "t-bc")
        self.make_port(clock, "eth1")
        ports = cards(self.page(reverse("dcim:device_timing", args=[clock.device_id])))["Ports"]
        self.assertEqual([row[:2] for row in table_rows(ports)], [["eth1", "Router (Metro)"]])

    def test_tab_leaves_the_order_to_the_page(self) -> None:
        """The database is not asked to sort the clocks of a device: that needs a join, and the page sorts them."""
        self.allow_all()
        clock = self.make_clock(self.make_domain("Metro"), "Router", "t-bc")
        request: Any = SimpleNamespace(user=User.objects.get(pk=self.user.pk))
        with CaptureQueriesContext(connection) as queries:
            shown = DeviceTimingView().get_extra_context(request, clock.device)
        self.assertEqual([row.clock for row in shown["clocks"]], [clock])
        reads = [query["sql"] for query in queries if 'FROM "netbox_timing_clocknode"' in query["sql"]]
        of_device = [sql for sql in reads if f'"netbox_timing_clocknode"."device_id" = {clock.device_id}' in sql]
        self.assertTrue(of_device)
        self.assertEqual([sql for sql in of_device if "ORDER BY" in sql], [])

    def test_tab_keeps_only_its_own_budgets(self) -> None:
        """Of the budgets of a domain the tab of a device takes those of the clocks it lists."""
        domain = self.make_domain("Metro", network_limit_ns=1100, dynamic_allowance_ns=200)
        plan = self.make_chain(domain, names=("GM", "BC"), roles=("t-gm", "t-bc"))
        self.allow_all()
        user = User.objects.get(pk=self.user.pk)
        budgets, _warnings, _hidden = DeviceTimingView.judge(user, [plan.clocks[1]], [])
        self.assertEqual(list(budgets), [plan.clocks[1].pk])

    def test_nothing_is_judged_without_a_choice(self) -> None:
        """The plan of the domain is not read when no clock is chosen."""
        domain = self.make_domain("Metro")
        self.make_clock(domain, "Router", "t-bc")
        self.allow_all()
        request: Any = SimpleNamespace(user=User.objects.get(pk=self.user.pk))
        with mock.patch("netbox_timing.views.domain.activation_failures", return_value=[]) as judge:
            for chosen, calls in (([], 0), (None, 1)):
                views.TimingDomainActivateView.selection(request, domain, chosen)
                self.assertEqual(judge.call_count, calls)

    def test_refused_clocks_are_named_once(self) -> None:
        """A refused clock in the list has its reason there; only one that is not listed is named above the list."""
        self.allow_all()
        clock = self.make_clock(self.make_domain("Metro"), "Router", "t-bc")
        url = reverse("plugins:netbox_timing:timingdomain_activate", args=[clock.domain_id])
        response = self.send(url, {"clocks": [clock.pk, 0]})
        self.assertEqual([failure.id for failure in response.context["other_failures"]], [0])
        self.assertContains(response, "An active clock needs a primary reference or a rank 1 source.", count=1)

    def test_clocks_that_can_fail(self) -> None:
        """The active clocks of the domain that the user may view are offered; any other answer is refused there."""
        self.allow("view_timingdomain")
        domain = self.make_domain("Metro")
        for home, name in ((domain, "Shown"), (domain, "Hidden"), (self.make_domain("Other"), "Foreign")):
            self.activate(self.make_clock(home, name, "t-gm", primary_reference="prtc-a"))
        self.make_clock(domain, "Planned", "t-bc")
        shown = ["Shown", "Foreign", "Planned"]
        self.grant(self.user, "netbox_timing.view_clocknode", {"device__name__in": shown})
        url = reverse("plugins:netbox_timing:timingdomain_failure", args=[domain.pk])
        choices = self.page(url).context["form"].fields["clock"].choices
        self.assertEqual([str(name) for _value, name in choices][1:], ["Shown"])
        errors = self.send(url, {"clock": ""}).context["form"].errors
        self.assertEqual((list(errors), len(errors["clock"])), (["clock"], 1))

    def test_groups_of_the_failure_question(self) -> None:
        """The three groups have their headings, colours and sentences."""
        self.allow_all()
        gm = self.make_clock(self.make_domain("Metro"), "GM", "t-bc")
        groups = TimingDomainFailureView.groups(FailureResult(clock=gm))
        self.assertEqual(
            groups,
            [
                {
                    "title": "Keep their primary source",
                    "color": "green",
                    "empty": "No clock keeps its primary source.",
                    "rows": [],
                },
                {
                    "title": "Move to a fallback",
                    "color": "yellow",
                    "empty": "No clock moves to a fallback.",
                    "rows": [],
                },
                {
                    "title": "Go into holdover",
                    "color": "red",
                    "empty": "No clock goes into holdover.",
                    "rows": [],
                },
            ],
        )

    def test_groups_of_the_drift_check(self) -> None:
        """The five groups have their headings and colours; one gives ranks, and all but the last give entries."""
        self.assertEqual(
            [
                (group["title"], group["color"], group["ranks"], group["entries"], list(group["clocks"]))
                for group in TimingDomainDriftView.groups(DriftResult())
            ],
            [
                ("Follow their primary source", "green", False, True, []),
                ("Follow a fallback", "yellow", True, True, []),
                ("Follow a parent that is not in their source plan", "red", False, True, []),
                ("Have no port in state slave", "orange", False, True, []),
                ("Have no entries", "gray", False, False, []),
            ],
        )


class DependentRowTest(PageTestCase):
    """The rows that a page names before a row is deleted, or when it cannot be."""

    def setUp(self) -> None:
        """Create a chain and the view that deletes a clock."""
        super().setUp()
        self.plan = self.make_chain(self.make_domain("Metro"), names=("GM", "BC"), roles=("t-gm", "t-bc"))
        self.view = views.ClockNodeDeleteView()

    def assert_named(self, rows: Iterable[Model], names: list[str]) -> None:
        """Assert the texts of rows, which are made without reading anything more."""
        with self.assertNumQueries(0):
            self.assertCountEqual([str(row) for row in rows], names)

    def test_rows_that_go_too(self) -> None:
        """The port and the source of a clock are deleted with it."""
        found = self.view._get_dependent_objects(ClockNode.objects.get(pk=self.plan.clocks[1].pk))
        self.assertCountEqual(found[TimingPort], TimingPort.objects.filter(clock=self.plan.clocks[1]))
        self.assertCountEqual(found[TimingSource], [self.plan.sources[2, 1]])
        self.assert_named(found[TimingSource], ["BC (Metro) rank 1"])
        with self.assertNumQueries(0):
            self.assertIn("BC (Metro) up", [str(port) for port in found[TimingPort]])

    def test_rows_in_the_way(self) -> None:
        """Whatever kind of rule protects a row, the clocks, ports and sources in the way are named."""
        source = self.plan.sources[2, 1]
        names = ["BC (Metro)", "BC (Metro) up", "BC (Metro) rank 1"]
        for error in (ProtectedError, RestrictedError):
            rows = {
                ClockNode.objects.get(pk=source.clock_id),
                TimingPort.objects.get(pk=source.port_id),
                TimingSource.objects.get(pk=source.pk),
            }
            answer = mock.patch.object(ObjectDeleteView, "_handle_protected_objects", return_value="answer")
            with self.subTest(error=error.__name__), answer:
                self.assertEqual(
                    self.view._handle_protected_objects(source.clock, mock.Mock(), error("", rows)), "answer"
                )
                self.assert_named(rows, names)


class ImportedRowTest(PageTestCase):
    """How the import finds the order in which it stores the rows of a file."""

    def test_new_value_of_a_row(self) -> None:
        """A related row is read by the column of the file, and only when the user may view it."""
        clock = self.make_clock(self.make_domain("Metro"), "Clock", "t-bc")
        other = self.make_domain("Access")
        view = views.ClockNodeBulkImportView()

        def new_domain(value: str, column: str | None) -> TimingDomain:
            """Return the domain that a row of the file gives the clock."""
            form = SimpleNamespace(_csv_headers={"id": None, "domain": column})
            request = mock.Mock(user=User.objects.get(pk=self.user.pk))
            change = view._intended(form, request, {"id": str(clock.pk), "domain": value}, {clock.pk: clock})
            self.assertIs(change.before, clock)
            self.assertEqual(clock.domain.name, "Metro")
            return change.after.domain

        self.assertEqual(new_domain("Access", None), clock.domain)
        self.allow("view_timingdomain")
        self.assertEqual(new_domain("Access", None), other)
        self.assertEqual(new_domain(str(other.pk), "id"), other)

    def test_files_that_need_no_order(self) -> None:
        """New rows are stored as they stand in the file, and for one changed row no order is looked for."""
        view = views.TimingSourceBulkImportView()
        files: list[tuple[list[dict[str, str]], dict[int, Any]]] = [
            ([{"rank": "1"}, {"rank": "2"}], {}),
            ([{"id": "5", "rank": "1"}], {5: TimingSource(pk=5)}),
        ]
        for records, stored in files:
            with (
                self.subTest(rows=len(records)),
                mock.patch.object(BulkImportView, "_process_import_records") as store,
                mock.patch("netbox_timing.views.base.save_order") as order,
            ):
                view._process_import_records(mock.Mock(), mock.Mock(), records, stored)
                order.assert_not_called()
                self.assertEqual(store.call_args.args[2], records)


class SelectionTest(PageTestCase):
    """How a bulk page works with the rows that are chosen."""

    def setUp(self) -> None:
        """Create two chains."""
        super().setUp()
        self.plan = self.make_chain(self.make_domain("Metro"), names=("GM", "BC"), roles=("t-gm", "t-bc"))
        self.make_chain(self.make_domain("Access"), names=("Other",), roles=("t-gm",))

    def test_order_of_a_bulk_edit(self) -> None:
        """An order is looked for only when a value asks for one, and it is given up again after a refusal."""
        view = views.TimingSourceBulkEditView()
        chosen = view.queryset = TimingSource.objects.all()
        for name, asks in (("rank", True), ("link_time_error_ns", False)):
            values = {"pk": [self.plan.sources[2, 1].pk], name: 7}
            form: Any = SimpleNamespace(cleaned_data=values, changed_data=[name])
            used: list[Any] = []

            def refuse(page: Any, _form: Any, _request: Any, used: list[Any] = used) -> None:
                """Keep the rows as they are read for the change, and refuse it."""
                used.append(page.queryset)
                raise ValueError

            store = mock.patch.object(BulkEditView, "_update_objects", autospec=True, side_effect=refuse)
            with self.subTest(name=name), store, self.assertRaises(ValueError):
                view._update_objects(form, mock.Mock())
            self.assertEqual([rows is chosen for rows in used], [not asks])
            self.assertIs(view.queryset, chosen)

    def test_rows_of_a_bulk_deletion(self) -> None:
        """The rows are those that are named, or all that match the filters; only the deletion itself orders them."""
        other = ClockNode.objects.get(domain__name="Access", device__name="Other")
        filters = QueryDict(f"domain_id={self.plan.gm.domain_id}")
        for sent, names in (
            (f"pk={other.pk}&pk={self.plan.clocks[1].pk}", ["BC", "Other"]),
            ("_all=on", ["BC", "GM"]),
        ):
            with self.subTest(sent=sent):
                view = views.ClockNodeBulkDeleteView()
                request: Any = SimpleNamespace(POST=QueryDict(sent), GET=filters, user=self.user)
                self.assertCountEqual([clock.device.name for clock in view.chosen_rows(request)], names)
        with mock.patch.object(BulkDeleteView, "post", return_value="answer"):
            usual = view.queryset
            self.assertEqual(view.post(request), "answer")
            self.assertIs(view.queryset, usual)
            request.POST = QueryDict("_all=on&_confirm=1")
            self.assertEqual(view.post(request), "answer")
        order = [clock.device.name for clock in view.queryset if clock.domain_id == self.plan.gm.domain_id]
        self.assertEqual(order, ["BC", "GM"])


class NewRankTest(PageTestCase):
    """The ranks that the page shows before a source is made primary."""

    def setUp(self) -> None:
        """Create a clock whose four sources were not stored in the order of their ranks."""
        super().setUp()
        self.allow("view_clocknode", "view_timingport", "view_timingsource")
        domain = self.make_domain("Metro")
        self.gm = self.make_clock(domain, "GM", "t-gm")
        self.clock = self.make_clock(domain, "BC", "t-bc")
        self.sources = {
            rank: self.make_source(self.make_port(self.clock, f"in{rank}"), self.make_port(self.gm, f"out{rank}"), rank)
            for rank in (5, 1, 3, 2)
        }

    def preview(self, rank: int) -> dict[str, Any]:
        """Return what the page shows for the source of a rank."""
        request = mock.Mock(user=User.objects.get(pk=self.user.pk))
        return TimingSourceMakePrimaryView.preview(request, self.sources[rank])

    def test_ranks(self) -> None:
        """The source gets rank 1, those before it move down by one, and those behind it stay."""
        for rank, expected in (
            (3, [(1, 2), (2, 3), (3, 1), (5, 5)]),
            (1, [(1, 1), (2, 2), (3, 3), (5, 5)]),
            (5, [(1, 2), (2, 3), (3, 4), (5, 1)]),
        ):
            with self.subTest(rank=rank):
                shown = self.preview(rank)
                self.assertEqual([(row["source"].rank, row["new_rank"]) for row in shown["rows"]], expected)
                self.assertEqual(
                    [row["upstream"] for row in shown["rows"]], [self.sources[now].upstream for now, _new in expected]
                )
                self.assertIs(shown["hidden_rows"], False)

    def test_hidden_rows(self) -> None:
        """An upstream port is left out when it is hidden, and also when only its clock is; a hidden source is told."""
        self.remove_permissions("netbox_timing.view_timingport", "netbox_timing.view_timingsource")
        self.grant(self.user, "netbox_timing.view_timingport", {"interface__name": "out3"})
        self.grant(self.user, "netbox_timing.view_timingsource", {"rank__gt": 1})
        shown = self.preview(3)
        self.assertEqual(
            [(row["source"].rank, row["upstream"]) for row in shown["rows"]],
            [(2, None), (3, self.sources[3].upstream), (5, None)],
        )
        self.assertIs(shown["hidden_rows"], True)
        self.remove_permissions("netbox_timing.view_clocknode")
        self.grant(self.user, "netbox_timing.view_clocknode", {"device__name": "BC"})
        self.assertEqual([row["upstream"] for row in self.preview(3)["rows"]], [None, None, None])


class BreakableTest(SimpleTestCase):
    """Where a browser may wrap a long name."""

    def test_names(self) -> None:
        """A name may wrap after its underscores and slashes, not at its end, and is escaped."""
        expected = {
            "log_sync_interval": "log_<wbr>sync_<wbr>interval",
            "ge-0/0/1": "ge-0/<wbr>0/<wbr>1",
            "a__b": "a__<wbr>b",
            "end_": "end_",
            "<b>_x": "&lt;b&gt;_<wbr>x",
        }
        for name, html in expected.items():
            with self.subTest(name=name):
                self.assertEqual(breakable(name), html)
                self.assertTrue(hasattr(breakable(name), "__html__"))

    def test_column_table(self) -> None:
        """Only the cells with the names of the columns change."""
        html = '<td class="font-monospace fw-bold">a_b</td><td>c_d</td><td class="font-monospace">e</td>'
        changed = '<td class="font-monospace fw-bold">a_<wbr>b</td><td>c_d</td><td class="font-monospace">e</td>'
        self.assertEqual(breakable_columns(html), changed)
        self.assertTrue(hasattr(breakable_columns(html), "__html__"))


class RowNameTest(PageTestCase):
    """How the pages name rows."""

    def setUp(self) -> None:
        """Create a chain."""
        super().setUp()
        self.domain = self.make_domain("Metro")
        self.plan = self.make_chain(self.domain, names=("GM", "BC"), roles=("t-gm", "t-bc"))
        self.source = self.plan.sources[2, 1]

    def test_short_names(self) -> None:
        """A clock is named by its device only; no row gives an empty text."""
        gm, port = self.plan.gm, self.source.port
        self.assertEqual([short(gm), short(port), short(self.source)], ["GM", "BC up", "BC rank 1"])
        self.assertEqual(short_link(gm), f'<a href="{gm.get_absolute_url()}">GM</a>')
        self.assertEqual(short_link(None), "")

    def test_rows_of_a_warning(self) -> None:
        """A warning names its source and the two ports, or its ports, or its clocks.

        The device of a port is left out when the message names its clock.
        """
        source, port, upstream = self.source, self.source.port, self.source.upstream
        expected: list[tuple[dict[str, Any], list[dict[str, Any]]]] = [
            (
                {"source": source, "ports": (port,), "clocks": (self.plan.gm,)},
                [
                    {"label": "Source", "text": "rank 1", "row": source},
                    {"label": "Receiving port", "text": "BC up", "row": port},
                    {"label": "Upstream port", "text": "GM down", "row": upstream},
                ],
            ),
            (
                {"ports": (port, upstream), "clocks": (self.plan.gm,)},
                [
                    {"label": "Port", "text": "BC up", "row": port},
                    {"label": "Port", "text": "GM down", "row": upstream},
                ],
            ),
            (
                {
                    "message": PlanText.fill("%(clock)s is late", clock=self.plan.gm),
                    "ports": (port, upstream),
                    "clocks": (self.plan.gm,),
                },
                [{"label": "Port", "text": "BC up", "row": port}, {"label": "Port", "text": "down", "row": upstream}],
            ),
            ({"clocks": (self.plan.gm,)}, [{"label": "Clock", "text": "GM", "row": self.plan.gm}]),
        ]
        for rows, lines in expected:
            with self.subTest(rows=list(rows)):
                warning = TimingWarning(**{"code": "moved", "message": "A plain text", **rows})
                self.assertEqual(concerned_rows(warning), lines)

    def test_button_activate(self) -> None:
        """The button is offered while the domain has a planned clock the user may view, with both permissions."""
        user_id = self.user.pk
        other = self.make_domain("Other")

        def offered() -> list[bool]:
            """Return whether the button is offered on each domain."""
            request = mock.Mock(user=User.objects.get(pk=user_id))
            return [offers_activate({"request": request}, domain) for domain in (self.domain, other)]

        self.assertEqual(offered(), [False, False])
        self.allow("view_clocknode")
        self.assertEqual(offered(), [False, False])
        self.allow("change_clocknode")
        self.assertEqual(offered(), [True, False])
        self.activate(*self.plan.clocks)
        self.assertEqual(offered(), [False, False])
