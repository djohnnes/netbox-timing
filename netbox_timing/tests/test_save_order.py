"""Bulk writes give the same result whatever the names, the IDs and the order of the rows are."""

from collections.abc import Callable, Mapping
from random import Random
from typing import Any

from core.models import ObjectChange
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Model
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from users.models import User
from utilities.exceptions import AbortRequest

from netbox_timing.analysis.chain import walk
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.save_order import changed, save_order
from netbox_timing.tests.base import Plan, TimingObjectsMixin
from netbox_timing.tests.connections import Request, TwoConnectionsMixin

# Names of the clocks of a chain from the grandmaster down; NetBox sorts the clocks by these names.
NAME_ORDERS = (("A", "B", "C", "D"), ("Z", "Y", "X", "W"))

WAYS = ("patch", "put", "import")
STATUS_WAYS = ("edit", *WAYS)
Values = Mapping[Any, dict[str, Any]]


def bulk_request(user: User, way: str, rows: Values, lines: Values | None = None) -> Request:
    """Return a request that changes several rows of one model at once.

    Args:
        user: who sends it.
        way: ``edit`` for the bulk edit page, which gives all rows the values of the first, ``patch``
            or ``put`` for the REST API, or ``import`` for a CSV file.
        rows: the new values of each row, by field; a new row is created from its values.
        lines: the columns of the CSV file, where they differ from the values.

    """
    first = next(iter(rows))
    page, api = (
        f"{name}:{first._meta.model_name}" for name in ("plugins:netbox_timing", "plugins-api:netbox_timing-api")
    )
    if way == "edit":
        data = {"pk": [row.pk for row in rows], "_apply": "1", **rows[first]}
        return Request(user, "post", reverse(f"{page}_bulk_edit"), data, page=True)
    if way == "import":
        entries = [{"id": row.pk or "", **values} for row, values in (lines or rows).items()]
        names = list(dict.fromkeys(name for entry in entries for name in entry))
        text = [names, *([str(entry.get(name, "")) for name in names] for entry in entries)]
        file = {"data": "\n".join(",".join(line) for line in text), "format": "csv", "csv_delimiter": ","}
        return Request(user, "post", reverse(f"{page}_bulk_import"), file, page=True)
    body = []
    for row, values in rows.items():
        sent = {name: value.pk if isinstance(value, Model) else value for name, value in values.items()}
        body.append({"id": row.pk, **(required(row) if way == "put" else {}), **sent})
    return Request(user, way, reverse(f"{api}-list"), body)


def required(row: Model) -> dict[str, Any]:
    """Return the values of the fields without which a PUT is refused."""
    names = {
        TimingDomain: ("name", "profile", "domain_number", "transport", "delay_mechanism"),
        ClockNode: ("domain", "device", "role"),
        TimingPort: ("clock", "interface", "master_only"),
        TimingSource: ("clock", "rank", "port", "upstream"),
    }[type(row)]
    return {name: getattr(row, f"{name}_id", getattr(row, name)) for name in names}


class BulkCase(TimingObjectsMixin, TestCase):
    """What the tests of bulk writes share."""

    def setUp(self) -> None:
        """Create the user."""
        self.user = User.objects.create_superuser(username="planner")

    def send(self, way: str, rows: Values, lines: Values | None = None) -> Request:
        """Send a bulk write and return it with its answer."""
        request = bulk_request(self.user, way, rows, lines)
        request()
        return request

    def assert_stored(self, way: str, rows: Values, lines: Values | None = None) -> None:
        """Assert that a bulk write is accepted and every row has its new values."""
        request = self.send(way, rows, lines)
        self.assertEqual(request.status, 200 if way in ("patch", "put") else 302, request.body)
        for row, values in rows.items():
            stored = type(row).objects.get(pk=row.pk)
            self.assertEqual({name: getattr(stored, name) for name in values}, values)

    def assert_nothing_stored(self, way: str, rows: Values, text: str, lines: Values | None = None) -> Request:
        """Assert that a bulk write is refused with this text and changes nothing."""
        model = type(next(iter(rows)))
        before = list(model.objects.order_by("pk").values()), ObjectChange.objects.count()
        request = self.send(way, rows, lines)
        self.assertEqual(request.status, 400 if way in ("patch", "put") else 200, request.body)
        self.assertIn(text, request.body)
        self.assertEqual((list(model.objects.order_by("pk").values()), ObjectChange.objects.count()), before)
        return request

    def for_each(self, ways: tuple[str, ...], check: Callable[[str, tuple[str, ...], bool], None]) -> None:
        """Run a check for every way, twice: with the names, or the lines of a file, in both orders.

        NetBox takes the rows of a file in their order, and sorts the rows of all other bulk writes.
        """
        cases = [(way, turned) for way in ways for turned in (False, True)]
        for number, (way, turned) in enumerate(cases):
            names = NAME_ORDERS[turned and way != "import"]
            with self.subTest(way=way, turned=turned):
                check(way, tuple(f"{name}{number}" for name in names), turned and way == "import")


def ordered(rows: dict[Any, dict[str, Any]], reverse_rows: bool) -> dict[Any, dict[str, Any]]:
    """Return the rows in their order or the other way round."""
    return dict(reversed(rows.items())) if reverse_rows else rows


class StatusTest(BulkCase):
    """The status of several clocks changes at once (rules 12 and 13)."""

    def chain(self, names: tuple[str, ...], active: bool = False) -> Plan:
        """Create a chain of four clocks with these names in a domain of its own."""
        return self.make_chain(self.make_domain(f"Domain {names[0]}"), names, active=active)

    def test_whole_chain(self) -> None:
        """All clocks of a chain become active and leave the status again."""

        def check(way: str, names: tuple[str, ...], reverse_rows: bool) -> None:
            """Change the whole chain four times."""
            plan = self.chain(names)
            for status in ("active", "planned", "active", "decommissioning"):
                self.assert_stored(way, ordered({clock: {"status": status} for clock in plan.clocks}, reverse_rows))

        self.for_each(STATUS_WAYS, check)

    def test_mixed_changes(self) -> None:
        """The upper half leaves the status while the lower half gets a reference, and the other way round."""

        def check(way: str, names: tuple[str, ...], reverse_rows: bool) -> None:
            """Cut the chain in two and join it again."""
            plan = self.chain(names, active=True)
            gm, upper, lower, last = plan.clocks
            for status, reference in (("planned", "gnss"), ("active", None)):
                rows: dict[Any, dict[str, Any]] = {
                    gm: {"status": status},
                    upper: {"status": status},
                    lower: {"primary_reference": reference},
                    last: {"description": f"Below {status}"},
                }
                lines = {
                    clock: {
                        "status": "active",
                        "primary_reference": "prtc-a" if clock is gm else "",
                        "description": "",
                        **{name: value or "" for name, value in values.items()},
                    }
                    for clock, values in rows.items()
                }
                self.assert_stored(way, ordered(rows, reverse_rows), ordered(lines, reverse_rows))

        self.for_each(WAYS, check)

    def test_opposite_changes(self) -> None:
        """One chain becomes active in the request in which another one leaves the status."""

        def check(way: str, names: tuple[str, ...], reverse_rows: bool) -> None:
            """Exchange the status of two chains."""
            rising, falling = self.chain(names), self.chain(tuple(f"{name}-2" for name in names), active=True)
            rows = {clock: {"status": "active"} for clock in rising.clocks}
            rows |= {clock: {"status": "planned"} for clock in falling.clocks}
            self.assert_stored(way, ordered(rows, reverse_rows))

        self.for_each(WAYS, check)

    def test_invalid_as_a_whole(self) -> None:
        """A selection that leaves an active clock without supply is refused, and nothing is stored."""

        def check(way: str, names: tuple[str, ...], reverse_rows: bool) -> None:
            """Take the two upper clocks out of an active chain, and the two lower ones into a planned chain."""
            plan = self.chain(names, active=True)
            rows = {clock: {"status": "planned"} for clock in plan.clocks[:2]}
            text = "The clock cannot leave the active status"
            self.assert_nothing_stored(way, ordered(rows, reverse_rows), text)
            plan = self.chain(tuple(f"{name}-2" for name in names))
            rows = {clock: {"status": "active"} for clock in plan.clocks[2:]}
            text = "The upstream clock of the rank 1 source is not active."
            self.assert_nothing_stored(way, ordered(rows, reverse_rows), text)

        self.for_each(STATUS_WAYS, check)

    def test_order_of_the_answer(self) -> None:
        """REST lists the rows, and the errors, in the order of the request."""

        def check(way: str, names: tuple[str, ...], reverse_rows: bool) -> None:
            """Activate a chain, and then ask for two changes that are refused."""
            plan = self.chain(names)
            rows = ordered({clock: {"status": "active"} for clock in plan.clocks}, reverse_rows)
            ids = [clock.pk for clock in rows]
            self.assertEqual([entry["id"] for entry in self.send(way, rows).json()], ids)
            rows = {clock: {"status": "nothing"} for clock in rows}
            answer = self.assert_nothing_stored(way, rows, "4 of 4 objects could not be updated.").json()
            self.assertEqual([entry["id"] for entry in answer["errors"]], ids)

        self.for_each(("patch", "put"), check)

    def test_ids_as_text(self) -> None:
        """REST accepts IDs that are sent as text, and entries without an ID are refused as before."""
        plan = self.chain(NAME_ORDERS[0])
        url = reverse("plugins-api:netbox_timing-api:clocknode-list")
        request = Request(self.user, "patch", url, [{"id": str(c.pk), "status": "active"} for c in plan.clocks[::-1]])
        request()
        self.assertEqual([entry["id"] for entry in request.json()], [clock.pk for clock in plan.clocks[::-1]])
        for body in ([{"status": "planned"}, {"id": plan.gm.pk}], ["text"], []):
            with self.subTest(body=body):
                request = Request(self.user, "patch", url, body)
                request()
                self.assertEqual(request.status, 200 if body == [] else 400, request.body)

    def test_error_names_the_line_of_the_file(self) -> None:
        """An import names a refused row by its place in the file, though the rows are stored in another order."""
        plan = self.chain(NAME_ORDERS[0], active=True)
        rows = {clock: {"status": "planned"} for clock in plan.clocks[:3]}
        self.assert_nothing_stored("import", rows, "Record 3 : The clock cannot leave the active status")
        self.assert_nothing_stored("import", ordered(rows, True), "Record 1 : The clock cannot leave the active status")
        rows[plan.clocks[1]] = {"status": "nothing"}
        self.assert_nothing_stored("import", rows, "Record 2 status:")

    def test_change_log(self) -> None:
        """The change log keeps the values before and after an import that is stored in another order."""
        plan = self.chain(NAME_ORDERS[1], active=True)
        ObjectChange.objects.all().delete()
        self.assert_stored("import", {clock: {"status": "planned"} for clock in plan.clocks})
        logged = ObjectChange.objects.values_list("prechange_data__status", "postchange_data__status")
        self.assertEqual(list(logged), [("active", "planned")] * 4)


class SourceTest(BulkCase):
    """The ranks and the upstream ports of several sources change at once."""

    def test_ranks_move(self) -> None:
        """All sources of a clock move one rank down and up again."""

        def check(way: str, names: tuple[str, ...], reverse_rows: bool) -> None:
            """Move three ranks of a planned clock."""
            domain = self.make_domain(f"Domain {names[0]}")
            gm, clock = self.make_clock(domain, names[0], "t-gm"), self.make_clock(domain, names[1], "t-bc")
            sources = [
                self.make_source(self.make_port(clock, f"up{rank}"), self.make_port(gm, f"down{rank}"), rank=rank)
                for rank in (1, 2, 3)
            ]
            for step in (1, 0):
                rows = {source: {"rank": rank + step} for rank, source in enumerate(sources, start=1)}
                self.assert_stored(way, ordered(rows, reverse_rows))

        self.for_each(WAYS, check)

    def test_exchange_refused(self) -> None:
        """Two sources cannot exchange their ranks, in whichever order they are named."""

        def check(way: str, names: tuple[str, ...], reverse_rows: bool) -> None:
            """Ask for the exchange."""
            domain = self.make_domain(f"Domain {names[0]}")
            gm, clock = self.make_clock(domain, names[0], "t-gm"), self.make_clock(domain, names[1], "t-bc")
            one, two = (
                self.make_source(self.make_port(clock, f"up{rank}"), self.make_port(gm, f"down{rank}"), rank=rank)
                for rank in (1, 2)
            )
            rows = ordered({one: {"rank": 2}, two: {"rank": 1}}, reverse_rows)
            self.assert_nothing_stored(way, rows, "Another source of the clock already has rank")

        self.for_each(WAYS, check)

    def test_chain_turned_round(self) -> None:
        """The order of the clocks in a chain changes; on the way no loop closes (rule 10)."""

        def check(way: str, names: tuple[str, ...], reverse_rows: bool) -> None:
            """Turn GM, B, C, D into GM, D, C, B, and then into GM, C, D, B, where C and D do not touch B."""
            domain = self.make_domain(f"Domain {names[0]}")
            roles = ("t-gm", "t-bc", "t-bc", "t-bc")
            plan = self.make_chain(domain, names, roles)
            self.make_port(plan.clocks[3], "down")
            gm, b, c, d = (clock.ports.get(interface__name="down") for clock in plan.clocks)
            of_b, of_c, of_d = (plan.sources[number, 1] for number in (2, 3, 4))
            for upstreams in ({of_b: c, of_c: d, of_d: gm}, {of_b: gm, of_d: c, of_c: b}, {of_b: d, of_c: gm}):
                rows = {source: {"upstream": port} for source, port in upstreams.items()}
                lines = {
                    source: {"upstream_device": port.clock.device.name, "upstream_interface": "down"}
                    for source, port in upstreams.items()
                }
                self.assert_stored(way, ordered(rows, reverse_rows), ordered(lines, reverse_rows))

        self.for_each(WAYS, check)

    def test_clock_above_left_without_a_primary_source(self) -> None:
        """A clock may follow another one as soon as that one no longer follows it (rule 10)."""

        def check(way: str, names: tuple[str, ...], reverse_rows: bool) -> None:
            """Let B follow A, while the source of A from B goes from rank 1 to rank 3."""
            domain = self.make_domain(f"Domain {names[0]}")
            gm = self.make_clock(domain, names[3], "t-gm")
            a, b = (self.make_clock(domain, name, "t-bc") for name in names[:2])
            top, port_a, port_b = self.make_port(gm), self.make_port(a), self.make_port(b)
            a_from_b = self.make_source(port_a, port_b, rank=1)
            self.make_source(port_a, top, rank=2)
            self.make_source(port_b, top, rank=2)
            b_from_a = self.make_source(port_b, port_a, rank=3)
            self.assert_stored(way, ordered({b_from_a: {"rank": 1}, a_from_b: {"rank": 3}}, reverse_rows))

        self.for_each(WAYS, check)

    def test_backup_sources_made_primary(self) -> None:
        """Bulk edit gives the only source of several clocks rank 1; a real loop is refused."""

        def check(way: str, names: tuple[str, ...], reverse_rows: bool) -> None:
            """Raise the sources of a chain, and then those of a ring."""
            plan = self.make_chain(self.make_domain(f"Domain {names[0]}"), names)
            for source in plan.sources.values():
                source.rank = 2
                self.store(source)
            self.assert_stored(way, ordered({row: {"rank": 1} for row in plan.sources.values()}, reverse_rows))
            domain = self.make_domain(f"Ring {names[0]}")
            one, two = (self.make_clock(domain, f"{name} ring", "t-bc") for name in names[:2])
            ports = [self.make_port(clock, name) for clock in (one, two) for name in ("up", "down")]
            ring = [self.make_source(ports[0], ports[3], rank=2), self.make_source(ports[2], ports[1], rank=2)]
            rows = ordered({row: {"rank": 1} for row in ring}, reverse_rows)
            self.assert_nothing_stored(way, rows, "This source would close a loop")

        self.for_each(STATUS_WAYS, check)


class ValueTest(BulkCase):
    """A name, a device or an interface passes from one row to the next."""

    def test_names_of_domains(self) -> None:
        """Three domains pass their names on; an exchange is refused."""

        def check(way: str, names: tuple[str, ...], reverse_rows: bool) -> None:
            """Give every domain the name of the next one."""
            domains = [self.make_domain(name) for name in names[:3]]
            rows = {domain: {"name": name} for domain, name in zip(domains, names[1:], strict=True)}
            self.assert_stored(way, ordered(rows, reverse_rows))
            rows = {domains[0]: {"name": names[2]}, domains[1]: {"name": names[1]}}
            self.assert_nothing_stored(way, ordered(rows, reverse_rows), "already exists")

        self.for_each(WAYS, check)

    def test_devices_of_clocks(self) -> None:
        """Three clocks without ports move to the next device, and a new clock takes the first one."""

        def check(way: str, names: tuple[str, ...], reverse_rows: bool) -> None:
            """Move the clocks."""
            domain = self.make_domain(f"Domain {names[0]}")
            clocks = [self.make_clock(domain, name, "t-bc") for name in names[:3]]
            devices = [clocks[1].device, clocks[2].device, self.make_device(names[3])]
            first = clocks[0].device
            rows: dict[Any, dict[str, Any]] = {
                clock: {"device": device} for clock, device in zip(clocks, devices, strict=True)
            }
            place = {"domain": domain.name, "role": "t-bc"}
            lines = {clock: {"device": values["device"].name, **place} for clock, values in rows.items()}
            if way == "import":
                # A row that is created takes part in the order too; NetBox takes the ID 0 for none.
                lines = {ClockNode(pk=0): {"device": first.name, **place}, **lines}
            self.assert_stored(way, ordered(rows, reverse_rows), ordered(lines, reverse_rows))
            self.assertEqual(ClockNode.objects.filter(device=first).count(), 1 if way == "import" else 0)

        self.for_each(WAYS, check)

    def test_interfaces_of_ports(self) -> None:
        """Three ports pass their interfaces on, within one clock and between the members of a chassis."""

        def check(way: str, names: tuple[str, ...], reverse_rows: bool) -> None:
            """Move the ports."""
            devices = [self.make_device(name) for name in names[:3]]
            self.make_chassis(f"Chassis {names[0]}", *devices)
            domain = self.make_domain(f"Domain {names[0]}")
            clocks = [self.make_clock(domain, device, "t-bc") for device in devices]
            same = [self.make_port(clocks[0], self.make_interface(devices[0], name)) for name in names[:3]]
            other = [self.make_port(clock, "shared") for clock in clocks]
            for ports in (same, other):
                last = self.make_interface(devices[0], f"free {ports[0].pk}")
                interfaces = [ports[1].interface, ports[2].interface, last]
                rows = {port: {"interface": interface} for port, interface in zip(ports, interfaces, strict=True)}
                lines = {
                    port: {"interface": values["interface"].name, "interface_device": values["interface"].device.name}
                    for port, values in rows.items()
                }
                if ports is other and way == "import":
                    # The file finds an interface on the clock's own device only.
                    continue
                if way == "import":
                    lines = {port: {"interface": line["interface"]} for port, line in lines.items()}
                self.assert_stored(way, ordered(rows, reverse_rows), ordered(lines, reverse_rows))

        self.for_each(WAYS, check)

    def test_clocks_with_one_port(self) -> None:
        """The only port of a T-TSC goes to another clock while that one gives up its own."""

        def check(way: str, names: tuple[str, ...], reverse_rows: bool) -> None:
            """Move two ports from one clock to the next."""
            domain = self.make_domain(f"Domain {names[0]}")
            clocks = [self.make_clock(domain, name, "t-tsc") for name in names[:3]]
            ports = [self.make_port(clock, "old") for clock in clocks[:2]]
            rows: dict[Any, dict[str, Any]] = {
                port: {"clock": clock, "interface": self.make_interface(clock.device, "new")}
                for port, clock in zip(ports, clocks[1:], strict=True)
            }
            self.assert_stored(way, ordered(rows, reverse_rows))

        self.for_each(("patch", "put"), check)


class SaveOrderConcurrencyTest(TwoConnectionsMixin, TimingObjectsMixin, TransactionTestCase):
    """The order is that of the plan as it is when the bulk write gets the lock."""

    def test_chain_changed_meanwhile(self) -> None:
        """Two clocks change places in an active chain while a request that turns the chain off waits."""
        user = User.objects.create_superuser(username="planner")
        for names in NAME_ORDERS:
            for way in STATUS_WAYS:
                with self.subTest(way=way, names=names):
                    domain = self.make_domain(f"{way} {names[0]}")
                    clock_names = tuple(f"{name} {way}" for name in names[:3])
                    plan = self.make_chain(domain, clock_names, ("t-gm", "t-bc", "t-bc"), active=True)
                    gm, _b, c = plan.clocks
                    of_b, of_c = plan.sources[2, 1], plan.sources[3, 1]
                    down = self.make_port(c, "down")

                    def turn(of_b: Any = of_b, of_c: Any = of_c, gm: Any = gm, down: Any = down) -> None:
                        """Let C follow the grandmaster, and B follow C."""
                        of_c.upstream = gm.ports.get()
                        self.store(of_c)
                        of_b.upstream = down
                        self.store(of_b)

                    request = bulk_request(user, way, {clock: {"status": "planned"} for clock in plan.clocks})
                    self.assertIsNone(self.run_behind(turn, request))
                    self.assertEqual(request.status, 200 if way in ("patch", "put") else 302, request.body)
                    self.assertFalse(domain.clocks.filter(status="active").exists())


class AnyOrderTest(TimingObjectsMixin, TestCase):
    """The order is compared with all orders: when one of them is accepted, so is the one of the plugin.

    The plans and the changes are random with a fixed seed.
    """

    CASES = 20

    def setUp(self) -> None:
        """Prepare the random choices."""
        self.random = Random(1588)

    def apply(self, model: Any, pk: int, values: dict[str, Any]) -> bool:
        """Store one change as a bulk write does, and return False when it is refused."""
        row = model.objects.get(pk=pk)
        for name, value in values.items():
            setattr(row, name, value)
        try:
            with transaction.atomic():
                row.full_clean()
                row.save()
        except (ValidationError, AbortRequest):
            return False
        return True

    def some_order_is_accepted(self, model: Any, rows: dict[int, dict[str, Any]]) -> bool:
        """Try all orders; what is stored depends only on which rows are done, so no set of them is tried twice."""
        failed: set[frozenset[int]] = set()

        def go_on(left: frozenset[int]) -> bool:
            """Return True when the rows that are left can be stored in some order."""
            if not left:
                return True
            if left in failed:
                return False
            for pk in sorted(left):
                point = transaction.savepoint()
                accepted = self.apply(model, pk, rows[pk]) and go_on(left - {pk})
                transaction.savepoint_rollback(point)
                if accepted:
                    return True
            failed.add(left)
            return False

        return go_on(frozenset(rows))

    def compare(self, make: Callable[[], tuple[Any, dict[int, dict[str, Any]]]]) -> None:
        """Compare both answers for random plans; enough of them must have an accepted order."""
        accepted = 0
        for case in range(self.CASES):
            point = transaction.savepoint()
            model, rows = make()
            if self.some_order_is_accepted(model, rows):
                accepted += 1
                changes = [changed(model.objects.get(pk=pk), values) for pk, values in rows.items()]
                order = [changes[position].before.pk for position in save_order(changes)]
                self.assertCountEqual(order, rows)
                with self.subTest(case=case, rows=str(rows), order=order):
                    self.assertEqual([self.apply(model, pk, rows[pk]) for pk in order], [True] * len(order))
            transaction.savepoint_rollback(point)
        self.assertGreater(accepted, self.CASES // 6)

    def random_plan(self) -> tuple[list[ClockNode], list[TimingSource]]:
        """Create three to five clocks with two sources each and a random status."""
        domain = self.make_domain("Random", "ieee1588-e2e")
        names = [f"Clock {number}" for number in range(self.random.randint(3, 5))]
        clocks = [self.make_clock(domain, name, "boundary") for name in names]
        ports = [self.make_port(clock) for clock in clocks]
        sources = [
            self.make_source(ports[clock], ports[upstream], rank=rank)
            for clock, entries in enumerate(self.random_sources(len(clocks)))
            for rank, upstream in entries
        ]
        above = {source.clock_id: source.upstream.clock_id for source in sources if source.rank == 1}
        active: set[int] = set()
        for clock in clocks * len(clocks):
            clock.primary_reference = clock.primary_reference or self.random.choice([None, None, None, "gnss"])
            if (clock.primary_reference or above.get(clock.pk) in active) and self.random.random() < 0.7:
                active.add(clock.pk)
        for clock in clocks:
            status = "active" if clock.pk in active else "planned"
            ClockNode.objects.filter(pk=clock.pk).update(status=status, primary_reference=clock.primary_reference)
        return clocks, sources

    def random_sources(self, count: int) -> list[list[tuple[int, int]]]:
        """Return two pairs of rank and upstream clock for every clock, so that no loop is closed at rank 1."""
        while True:
            chosen = [
                [(rank, self.random.choice([other for other in range(count) if other != clock])) for rank in ranks]
                for clock, ranks in enumerate(self.random.sample([1, 2, 3], 2) for _ in range(count))
            ]
            above = {clock: up for clock, entries in enumerate(chosen) for rank, up in entries if rank == 1}
            if all(clock not in walk(up, above.get) for clock, up in above.items()):
                return chosen

    def some(self, rows: dict[int, dict[str, Any]]) -> dict[int, dict[str, Any]]:
        """Return two to five of the rows in a random order."""
        return dict(self.random.sample(list(rows.items()), min(len(rows), self.random.randint(2, 5))))

    def test_sources(self) -> None:
        """Ranks and upstream ports change."""

        def make() -> tuple[Any, dict[int, dict[str, Any]]]:
            """Take some rows of another valid plan for the same clocks."""
            clocks, sources = self.random_plan()
            targets = [entry for entries in self.random_sources(len(clocks)) for entry in entries]
            rows = {
                source.pk: {
                    "rank": rank,
                    "upstream": self.random.choice([source.upstream, clocks[upstream].ports.get()]),
                }
                for source, (rank, upstream) in zip(sources, targets, strict=True)
            }
            return TimingSource, self.some(rows)

        self.compare(make)

    def test_clocks(self) -> None:
        """The status and the reference change."""

        def make() -> tuple[Any, dict[int, dict[str, Any]]]:
            """Choose new values."""
            return ClockNode, self.some(
                {
                    clock.pk: {
                        "status": self.random.choice(["active", "active", "planned"]),
                        "primary_reference": self.random.choice([clock.primary_reference, None, "gnss"]),
                    }
                    for clock in self.random_plan()[0]
                }
            )

        self.compare(make)

    def test_places(self) -> None:
        """Clocks without ports change the device and the domain."""

        def make() -> tuple[Any, dict[int, dict[str, Any]]]:
            """Put four clocks in new places."""
            domains = [self.make_domain(name) for name in ("One", "Two")]
            devices = [self.make_device(name) for name in "ABC"]
            places = [{"domain": domain, "device": device} for domain in domains for device in devices]
            clocks = [self.store(ClockNode(role="t-bc", **place)) for place in self.random.sample(places, 4)]
            targets = self.random.sample(places, 4)
            return ClockNode, self.some({clock.pk: place for clock, place in zip(clocks, targets, strict=True)})

        self.compare(make)

    def test_ports(self) -> None:
        """Ports change the interface and the clock; two of the clocks have one port only."""

        def make() -> tuple[Any, dict[int, dict[str, Any]]]:
            """Put the ports of a virtual chassis in new places."""
            domain = self.make_domain("Domain")
            devices = [self.make_device(name) for name in "ABC"]
            self.make_chassis("Chassis", *devices)
            roles = ("t-tsc", "t-tsc", "t-bc")
            clocks = [self.make_clock(domain, device, role) for device, role in zip(devices, roles, strict=True)]
            interfaces = [self.make_interface(devices[0], f"eth{number}") for number in range(5)]
            owners = [clocks[0], clocks[1], clocks[2], clocks[2]]
            chosen = self.random.sample(interfaces, 4)
            ports = [self.make_port(clock, interface) for clock, interface in zip(owners, chosen, strict=True)]
            self.random.shuffle(owners)
            chosen = self.random.sample(interfaces, 4)
            return TimingPort, self.some(
                {
                    port.pk: {"clock": clock, "interface": interface}
                    for port, clock, interface in zip(ports, owners, chosen, strict=True)
                }
            )

        self.compare(make)
