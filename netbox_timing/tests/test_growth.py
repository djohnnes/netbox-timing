"""How the work grows with the plan: constant numbers of queries, and steps that grow no faster than the rows."""

import json
import re
from collections.abc import Callable
from functools import partial
from typing import Any
from unittest import mock

from dcim.models import Device, Interface, Site
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from extras.models import ConfigTemplate

from netbox_timing.analysis.chain import SourcePlan
from netbox_timing.analysis.failure import _Supply, answer_failure
from netbox_timing.analysis.tree import domain_tree
from netbox_timing.choices import RoleChoices
from netbox_timing.deletion_order import sort_clocks, sort_ports
from netbox_timing.forms import TimingPortForm, TimingSourceForm
from netbox_timing.lookup import find_clock, find_interface, find_port
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.save_order import changed, save_order
from netbox_timing.tests.documentation import code_blocks, pages
from netbox_timing.tests.rest import MODELS, RestCase

FEW, MANY = 3, 9
# PostgreSQL orders the joins of up to eight tables together (``join_collapse_limit``). A wider join is put
# together from parts that need not share a condition, and with outdated table sizes it can take minutes.
MOST_TABLES = 8


def queries(call: Callable[[], Any]) -> list[tuple[str, int]]:
    """Return the queries of a call, each with the number of rows it found."""
    found = []

    def note(execute: Callable[..., Any], sql: str, params: Any, many: bool, context: dict[str, Any]) -> Any:
        """Run a query and keep it."""
        result = execute(sql, params, many, context)
        found.append((sql, context["cursor"].rowcount))
        return result

    with connection.execute_wrapper(note):
        call()
    return found


class QueryGrowthTest(RestCase):
    """Every page and action needs as many queries with many rows as with few."""

    def make_plan(self, size: int, named: bool = True) -> tuple[TimingDomain, list[ClockNode], list[TimingSource]]:
        """Create a chain of active clocks behind a grandmaster and as many planned clocks.

        The last clock also has one fallback per clock, each on a port of its own and all from one port
        of the grandmaster. Devices without a name are shown by their type, which their text has to read.
        """
        domain = self.make_domain(f"Plan {size} {named}", network_limit_ns=300, dynamic_allowance_ns=100)
        site = Site.objects.create(name=f"Site {domain.pk}", slug=f"site-{domain.pk}")

        def device(name: str) -> Device:
            """Create a device, with its name or without one."""
            return self.make_device(name if named else None, site=site)

        values = {"primary_reference": "prtc-a", **self.master_values("t-gm", "prtc-a")}
        clocks = [self.make_clock(domain, device("GM"), RoleChoices.T_GM, **values)]
        clocks += [
            self.make_clock(domain, device(f"BC {number}"), RoleChoices.T_BC, performance_class="B")
            for number in range(size)
        ]
        lower = [self.make_port(clock, "down") for clock in clocks]
        sources = [
            self.make_source(self.make_port(clock, "up"), upstream)
            for clock, upstream in zip(clocks[1:], lower, strict=False)
        ]
        sources += [
            self.make_source(self.make_port(clocks[-1], f"up {rank}"), lower[0], rank=rank)
            for rank in range(2, size + 2)
        ]
        self.activate(*clocks)
        for number in range(size):
            self.make_port(self.make_clock(domain, device(f"New {number}"), RoleChoices.T_BC), "up")
        return domain, clocks, sources

    def assert_constant(self, name: str, *requests: Callable[[], Any], status: int = 200) -> None:
        """Assert that the requests, for few and for many rows, need the same number of queries."""
        counts = []
        for request in requests:
            # The first request reads what NetBox keeps in memory afterwards.
            self.assertEqual(request().status_code, status, name)
            with CaptureQueriesContext(connection) as queries:
                self.assertEqual(request().status_code, status, name)
            counts.append(len(queries))
            for query in queries.captured_queries:
                if ' FROM "netbox_timing_' in query["sql"]:
                    self.assertLess(query["sql"].count(" JOIN "), MOST_TABLES, f"{name}: {query['sql']}")
        self.assertGreater(counts[0], 0, name)
        self.assertEqual(len(set(counts)), 1, f"{name}: {counts}")

    def requests(self, size: int, named: bool) -> dict[str, tuple[int, Callable[[], Any]]]:
        """Create a plan and return every page and action on it, with the expected status, by name."""
        domain, clocks, sources = self.make_plan(size, named)
        last, fallback = clocks[-1], sources[-1]
        planned = list(ClockNode.objects.filter(domain=domain, status="planned").values_list("pk", flat=True))
        entries = [
            {
                "device": source.clock.device.name,
                "interface": "up",
                "domain_number": 24,
                "state": "slave",
                "parent_device": source.upstream.clock.device.name,
                "parent_interface": "down",
            }
            for source in sources[:size]
            if named
        ]
        found: dict[str, tuple[int, Callable[[], Any]]] = {}

        def get(name: str, url: str, status: int = 200) -> None:
            """Add a page or REST action that is read."""
            found[name] = (status, lambda: self.client.get(url))

        def post(name: str, url: str, data: Any, rest: bool = False) -> None:
            """Add a page or REST action that takes data and stores nothing."""
            options = {"content_type": "application/json"} if rest else {}
            found[name] = (200, lambda: self.client.post(url, data, **options))

        for page in ("changelog", "tree", "failure", "drift", "activate", "edit"):
            get(f"domain {page}", self.page_url(domain, page))
        # The clocks stand in the way of the deletion; NetBox names them and goes back to the domain.
        get("domain delete", self.page_url(domain, "delete"), status=302)
        get("clock with users delete", self.page_url(clocks[0], "delete"), status=302)
        get("port with users delete", self.page_url(fallback.upstream, "delete"), status=302)
        get("clock delete", self.page_url(last, "delete"))
        for row in (domain, last, fallback, fallback.port):
            get(f"{row._meta.model_name} detail", row.get_absolute_url())
            get(f"{row._meta.model_name} edit", self.page_url(row, "edit"))
        for page in ("make-primary", "delete", "changelog"):
            get(f"source {page}", self.page_url(fallback, page.replace("-", "_")))
        get("device tab", reverse("dcim:device_timing", args=[last.device_id]))
        post("domain failure answer", self.page_url(domain, "failure"), {"clock": clocks[1].pk})
        post("domain drift answer", self.page_url(domain, "drift"), {"text": json.dumps(entries)})
        post("domain activate refused", self.page_url(domain, "activate"), {"clocks": planned})
        get("rest tree", self.detail_url(domain, "tree"))
        post("rest failure", self.detail_url(domain, "failure"), {"clock": clocks[1].pk}, rest=True)
        post("rest drift", self.detail_url(domain, "drift"), entries, rest=True)

        paths = {TimingDomain: "id", ClockNode: "domain_id", TimingPort: "domain_id", TimingSource: "domain_id"}
        for model in MODELS:
            name = model._meta.model_name
            query = f"?{paths[model]}={domain.pk}"
            for export in ("", "&export=table", "&export=import"):
                get(f"{name} list {export}", reverse(f"plugins:netbox_timing:{name}_list") + query + export)
            get(f"rest {name} list", self.list_url(model) + query)
            if model is not TimingDomain:
                field = "domain" if model is ClockNode else "clock__domain"
                chosen = list(model.objects.filter(**{field: domain}).values_list("pk", flat=True))
                for page in ("bulk_edit", "bulk_delete"):
                    post(f"{name} {page}", reverse(f"plugins:netbox_timing:{name}_{page}"), {"pk": chosen})
        return found

    def test_pages_and_actions(self) -> None:
        """No page and no action needs a query per clock, port, source or entry."""
        for named in (True, False):
            few, many = (self.requests(size, named) for size in (FEW, MANY))
            for name, (status, request) in few.items():
                with self.subTest(name=name, named=named):
                    self.assert_constant(name, request, many[name][1], status=status)

    def test_whole_plans_read_table_by_table(self) -> None:
        """Whatever reads all clocks, ports or sources of a plan asks for the rows of one table at a time.

        The database orders a join by what it believes about the sizes of the tables. Before it has
        counted the rows of a large import, a join over a plan can take minutes. The lists of rows
        and the pages that delete rows are left out, because NetBox makes their queries.
        """
        calls = {name: call for name, (_status, call) in self.requests(MANY, True).items()}
        calls = {name: call for name, call in calls.items() if not re.search(r" list| bulk_|delete", name)}
        clocks, ports, sources = (list(model.objects.all()) for model in (ClockNode, TimingPort, TimingSource))
        views = [f"netbox_timing.view_{model._meta.model_name}" for model in MODELS]
        viewer = self.make_user("viewer", *views, "dcim.view_device", "dcim.view_interface")
        calls |= {
            "tree of a viewer": lambda: domain_tree(clocks[0].domain, viewer),
            "order of clocks to be saved": lambda: save_order([changed(row, {"status": "planned"}) for row in clocks]),
            "order of sources to be saved": lambda: save_order([changed(row, {"rank": 1}) for row in sources]),
            "order of clocks to be deleted": lambda: sort_clocks(clocks),
            "order of ports to be deleted": lambda: sort_ports(ports),
        }
        for name, call in calls.items():
            with self.subTest(name=name):
                joined = [sql for sql, rows in queries(call) if rows >= MANY and " JOIN " in sql]
                self.assertEqual([sql for sql in joined if "netbox_timing_" in sql or "dcim_" in sql], [])

    def test_single_rows_are_not_sorted(self) -> None:
        """A row that is found by its ID or name is not sorted by domain and devices, which joins their tables."""
        domain, clocks, sources = self.make_plan(FEW)
        source, clock = sources[0], clocks[-1]
        device = clock.device
        calls: dict[str, Callable[[], Any]] = {
            f"{row._meta.model_name} {step}": getattr(row, step)
            for row in (clock, source, source.port)
            for step in ("full_clean", "save")
        }
        calls |= {
            "form of a source": lambda: TimingSourceForm(instance=source).as_p(),
            "form of a port": lambda: TimingPortForm(instance=source.port).as_p(),
            "clock by name": lambda: find_clock(domain, device.name),
            "interface by name": lambda: find_interface(device, "up"),
            "port by name": lambda: find_port(clock, "up"),
        }
        for name, call in calls.items():
            with CaptureQueriesContext(connection) as captured:
                call()
            joined = [query["sql"] for query in captured if " JOIN " in query["sql"]]
            orders = ('ORDER BY "netbox_timing_timingdomain"."name"', 'ORDER BY "dcim_device"."name"')
            with self.subTest(name=name):
                self.assertEqual([sql for sql in joined if any(order in sql for order in orders)], [])

    def test_domains_in_bulk(self) -> None:
        """The pages that change or delete many domains need no query per domain."""
        chosen = [self.make_domain(f"Domain {number}").pk for number in range(MANY)]
        for page in ("bulk_edit", "bulk_delete"):
            url = reverse(f"plugins:netbox_timing:timingdomain_{page}")
            few, many = (partial(self.client.post, url, {"pk": pks}) for pks in (chosen[:FEW], chosen))
            with self.subTest(page=page):
                self.assert_constant(page, few, many)

    def test_config_template(self) -> None:
        """The documented config template needs no query per port or source of the device."""
        (text,) = (text for language, text in code_blocks(pages()["config-template.md"]) if language == "jinja")
        template = ConfigTemplate.objects.create(name="ptp4l", template_code=text)
        counts = []
        for size in (FEW, MANY):
            domain = self.make_domain(f"Partial {size}", "g8275-2")
            upstream = self.make_clock(domain, f"GM {size}", "t-gm", clock_class=6)
            clock = self.make_clock(domain, f"BC {size}", "t-bc-p")
            for number in range(size):
                port, upper = (self.make_port(row, f"eth{number}") for row in (clock, upstream))
                if number:
                    interface = upper.interface
                    TimingPort.objects.filter(pk=upper.pk).update(
                        ip_address=self.make_address(interface, f"192.0.2.{number}/32")
                    )
                self.make_source(port, upper, rank=number + 1)
            device = Device.objects.get(pk=clock.device_id)
            with CaptureQueriesContext(connection) as queries:
                output = template.render({"device": device})
            self.assertEqual(len(re.findall(r"^UDPv4 192", output, re.M)), size - 1)
            self.assertEqual(output.count("has no IP address"), 1)
            counts.append(len(queries))
        self.assertEqual(counts[0], counts[1])


class StepGrowthTest(RestCase):
    """Twice as many clocks need twice as many steps, and not four times as many."""

    def make_line(self, size: int, width: int = 1) -> tuple[TimingDomain, list[ClockNode]]:
        """Store active clocks without the checks of the forms; each follows the one ``width`` places before it."""
        domain = self.make_domain(f"Line {size} {width}", network_limit_ns=1000, dynamic_allowance_ns=100)
        base = self.make_device(f"Base {domain.pk}")
        same = {"site": base.site, "device_type": base.device_type, "role": base.role}
        devices = Device.objects.bulk_create(
            [Device(name=f"L{domain.pk}-{number:04}", **same) for number in range(size)]
        )
        interfaces = Interface.objects.bulk_create(
            [Interface(device=row, name="eth1", type="other") for row in devices]
        )
        clocks = ClockNode.objects.bulk_create(
            [
                ClockNode(
                    domain=domain,
                    device=device,
                    role=RoleChoices.T_BC if number else RoleChoices.T_GM,
                    status="active",
                    primary_reference=None if number else "prtc-a",
                    performance_class="B" if number else None,
                )
                for number, device in enumerate(devices)
            ]
        )
        ports = TimingPort.objects.bulk_create(
            [
                TimingPort(clock=clock, interface=interface, master_only=False)
                for clock, interface in zip(clocks, interfaces, strict=True)
            ]
        )
        TimingSource.objects.bulk_create(
            [
                TimingSource(clock=clocks[number], port=ports[number], upstream=ports[max(0, number - width)], rank=1)
                for number in range(1, size)
            ]
        )
        return domain, clocks

    @staticmethod
    def steps(owner: type, method: str, call: Callable[[], Any]) -> int:
        """Return how often a call uses a method."""
        original = getattr(owner, method)
        with mock.patch.object(owner, method, autospec=True, side_effect=original) as counted:
            call()
        return counted.call_count

    def test_tree(self) -> None:
        """The place of each clock in the tree is looked up once, in a wide tree and in a deep one."""
        for width in (1, 40):
            with self.subTest(width=width):
                for size in (20, 40):
                    domain, clocks = self.make_line(size, width)
                    looked_up = self.steps(SourcePlan, "_shown_upstream", partial(domain_tree, domain, None))
                    self.assertEqual(looked_up, len(clocks))

    def test_failure(self) -> None:
        """Each clock is supplied once, however far it is from the grandmaster."""
        for size in (20, 40):
            domain, clocks = self.make_line(size)
            plan = SourcePlan.for_domain(domain)
            failed = clocks[-1]
            answers = []
            looked_up = self.steps(
                _Supply,
                "_supplied_sources",
                lambda: answers.append(answer_failure(failed, None, plan)),  # noqa: B023
            )
            self.assertEqual(looked_up, size - 2)
            self.assertEqual(len(answers[0].primary), size - 1)
            followed = self.steps(_Supply, "_followed", lambda: answer_failure(failed, None, plan))  # noqa: B023
            self.assertLessEqual(followed, 2 * size)

    def test_saving_a_source_reads_no_plan(self) -> None:
        """Saving a source reads as many rows in a large plan as in a small one."""
        # The first save fills caches such as the one of the content types.
        _domain, clocks = self.make_line(4)
        first = TimingSource.objects.get(clock=clocks[2])
        first.full_clean()
        first.save()
        counts = []
        for size in (20, 40):
            _domain, clocks = self.make_line(size)
            source = TimingSource.objects.get(clock=clocks[size // 2])
            found = [*queries(source.full_clean), *queries(source.save)]
            counts.append(sum(rows for sql, rows in found if sql.lstrip().startswith(("SELECT", "WITH"))))
        self.assertEqual(counts[0], counts[1])

    def test_size_of_the_tree_page(self) -> None:
        """Each clock of a deep tree adds as much to the page, however far down it stands."""
        sizes = []
        for size in (40, 80, 160):
            domain, _clocks = self.make_line(size)
            sizes.append(len(self.client.get(self.page_url(domain, "tree")).content))
        small, large = sizes[1] - sizes[0], sizes[2] - sizes[1]
        # Twice as many clocks are added. With an indentation that grows with the level it is more than three times.
        self.assertLess(large, 2.5 * small)

    def test_deep_tree(self) -> None:
        """A chain that is deeper than Python can call functions inside each other is shown on page and in REST."""
        size = 1200
        domain, clocks = self.make_line(size)
        self.assertContains(self.client.get(self.page_url(domain, "tree")), clocks[-1].get_absolute_url())
        (node,) = domain_tree(domain, None).tree
        depth = 1
        while node.children:
            (node,) = node.children
            depth += 1
        self.assertEqual((depth, node.clock), (size, clocks[-1]))
        response = self.client.get(self.detail_url(domain, "tree"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content.count(b'"children"'), size)
