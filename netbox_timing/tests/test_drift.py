"""The drift check: a list of observed port states against the plan."""

import json
from typing import Any

from dcim.models import Site
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from netbox_timing import lookup
from netbox_timing.analysis.chain import SourcePlan
from netbox_timing.analysis.drift import (
    DriftEntry,
    DriftResult,
    _AmbiguousName,
    _Names,
    compare,
    load_text,
    parse_entries,
)
from netbox_timing.models import ClockNode, TimingPort
from netbox_timing.tests.analysis import VIEW_ALL, AnalysisMixin

GROUPS = ("primary", "fallback", "not_in_plan", "no_slave_port", "no_entries")


def entry(device: Any, interface: Any, state: Any = "master", parent: tuple[Any, Any] | None = None, **values: Any):
    """Return one entry of a list for domain number 24; a parent makes it a slave."""
    item = {"device": device, "interface": interface, "domain_number": 24, "state": "slave" if parent else state}
    if parent:
        item |= {"parent_device": parent[0], "parent_interface": parent[1]}
    return {**item, **values}


class DriftMixin(AnalysisMixin):
    """Short ways to a refusal and to the groups of a result."""

    def assert_messages(self, call: Any, data: Any, *messages: str) -> None:
        """Assert that a call refuses the data with exactly these messages."""
        with self.assertRaises(ValidationError) as caught:
            call(data)
        self.assertEqual(caught.exception.messages, list(messages))

    @staticmethod
    def groups(result: DriftResult) -> dict[str, dict[str, int | None]]:
        """Return the filled groups of clocks with their ranks by device name."""
        return {
            group: {found.clock.device.name: found.rank for found in getattr(result, group)}
            for group in GROUPS
            if getattr(result, group)
        }


class DriftTest(DriftMixin, TestCase):
    """The list, the matching of its entries and the groups of the result."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create an active ring: GM > A > B > C at rank 1, and the other way round at rank 2."""
        cls.domain = cls.make_domain()
        cls.ring = cls.make_ring(cls.domain, active=True)
        cls.gm, cls.a, cls.b, cls.c = cls.ring.clocks

    def compare(self, *entries: Any) -> DriftResult:
        """Compare entries with the plan, without a user."""
        return compare(self.domain, list(entries), None)

    def assert_refused_entries(self, entries: list[Any], *messages: str) -> None:
        """Assert that the comparison refuses the entries with exactly these messages."""
        self.assert_messages(lambda data: compare(self.domain, data, None), entries, *messages)

    # --- The list ---

    def test_page_and_rest(self) -> None:
        """The page and the REST action give the same groups, and refuse a wrong list."""
        client = self.make_admin_client()
        entries = [entry("A", "west", parent=("GM", "east")), entry("B", "west"), entry("Nobody", "eth9")]
        page = reverse("plugins:netbox_timing:timingdomain_drift", args=[self.domain.pk])
        self.assertEqual(client.get(page).status_code, 200)
        response = client.post(page, {"text": json.dumps(entries)})
        for clock in (self.a, self.b, self.c):
            self.assertContains(response, f'<a href="{clock.get_absolute_url()}">{clock.device}</a>')
        self.assertContains(response, "Nobody")
        self.assertContains(client.post(page, {"text": "{}"}), "The data is not a list of entries.")

        action = f"/api/plugins/timing/domains/{self.domain.pk}/drift/"
        response = client.post(action, entries, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(set(body), {*GROUPS, "unknown_entries", "not_judged", "ignored", "hidden_rows"})
        self.assertEqual(
            {group: [row["id"] for row in body[group]] for group in GROUPS},
            {
                "primary": [self.a.pk],
                "fallback": [],
                "not_in_plan": [],
                "no_slave_port": [self.b.pk],
                "no_entries": [self.c.pk],
            },
        )
        self.assertEqual(len(body["unknown_entries"]), 1)
        self.assertEqual((body["ignored"], body["hidden_rows"]), (0, False))
        response = client.post(action, {}, content_type="application/json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"detail": "The data is not a list of entries.", "failures": []})

    def test_nothing_stored(self) -> None:
        """The check only reads, with a number of queries that does not depend on the list."""
        few = [entry("A", "west", parent=("GM", "east"))]
        many = [*few, entry("B", "west", parent=("A", "east")), entry("C", "west"), entry("GM", "east")]
        counts = []
        for entries in (few, many):
            with CaptureQueriesContext(connection) as queries:
                self.compare(*entries)
            self.assertTrue(all(query["sql"].startswith("SELECT") for query in queries))
            counts.append(len(queries))
        self.assertEqual(counts, [21, 21])

    def test_entry_shape(self) -> None:
        """Every state is read, and only a slave entry has a parent."""
        states = [entry("A", state, state) for state in ("master", "passive", "other")]
        self.assertEqual(
            parse_entries([*states, entry("A", "slave", parent=("GM", "east"))]),
            [
                DriftEntry(1, "A", "master", 24, "master"),
                DriftEntry(2, "A", "passive", 24, "passive"),
                DriftEntry(3, "A", "other", 24, "other"),
                DriftEntry(4, "A", "slave", 24, "slave", "GM", "east"),
            ],
        )
        self.assertEqual(parse_entries([]), [])

    def test_not_a_list(self) -> None:
        """Anything but a list of objects is refused."""
        values: tuple[Any, ...] = ({}, entry("A", "west"), "text", 1, None)
        for data in values:
            with self.subTest(data=data):
                self.assert_messages(parse_entries, data, "The data is not a list of entries.")
        problem = "it is not an object with the keys of an entry"
        self.assert_messages(
            parse_entries, [entry("A", "west"), "x", ["y"]], f"Entry 2: {problem}.", f"Entry 3: {problem}."
        )

    def test_missing_key(self) -> None:
        """Each key an entry needs is asked for, and the message names the entry."""
        for key in ("device", "interface", "domain_number", "state"):
            with self.subTest(key=key):
                item = entry("A", "west")
                del item[key]
                self.assert_messages(parse_entries, [entry("B", "west"), item], f"Entry 2: the key {key} is missing.")
        for key in ("parent_device", "parent_interface"):
            with self.subTest(key=key):
                item = entry("A", "west", parent=("GM", "east"))
                del item[key]
                self.assert_messages(parse_entries, [item], f"Entry 1: the key {key} is missing.")

    def test_unknown_key(self) -> None:
        """A key that no entry has is refused."""
        self.assert_messages(parse_entries, [entry("A", "west", offset=3)], "Entry 1: the key 'offset' is unknown.")

    def test_duplicate(self) -> None:
        """Two entries for the same device, interface and domain number are refused, also of another domain."""
        for number in (24, 7):
            with self.subTest(domain_number=number):
                same = [entry("A", "west", domain_number=number), entry("A", "west", "passive", domain_number=number)]
                self.assert_messages(
                    parse_entries,
                    [same[0], entry("A", "east"), same[1]],
                    "Entries 1, 3 name the same device, interface and domain number.",
                )
        self.assertEqual(len(parse_entries([entry("A", "west"), entry("A", "west", domain_number=7)])), 2)

    def test_wrong_type(self) -> None:
        """A name that is no text and a domain number that is no whole number are refused."""
        no_texts: tuple[Any, ...] = (1, None, ["A"], "null \x00 character", "half \ud800 pair")
        for key in ("device", "interface", "state"):
            for value in no_texts:
                with self.subTest(key=key, value=ascii(value)):
                    self.assert_messages(
                        parse_entries, [{**entry("A", "west"), key: value}], f"Entry 1: {key} is not a text."
                    )
        for key in ("parent_device", "parent_interface"):
            item = entry("A", "west", parent=("GM", "east"), **{key: None})
            self.assert_messages(parse_entries, [item], f"Entry 1: {key} is not a text.")
        for number in ("24", 24.0, True, None):
            with self.subTest(domain_number=number):
                self.assert_messages(
                    parse_entries,
                    [entry("A", "west", domain_number=number)],
                    "Entry 1: domain_number is not a whole number.",
                )

    def test_unknown_state(self) -> None:
        """A state outside the four is refused."""
        self.assert_messages(
            parse_entries,
            [entry("A", "west", "SLAVE")],
            "Entry 1: the state SLAVE is unknown; it has to be one of master, slave, passive, other.",
        )

    def test_parent_on_non_slave(self) -> None:
        """A parent in an entry that is not a slave is refused, also when it is empty."""
        for state in ("master", "passive", "other"):
            with self.subTest(state=state):
                self.assert_messages(
                    parse_entries,
                    [entry("A", "west", state, parent_device=None)],
                    "Entry 1: the key parent_device belongs only to an entry with state slave.",
                )

    def test_file_and_text(self) -> None:
        """The page gives the same result for an uploaded file and for pasted text."""
        client = self.make_admin_client()
        page = reverse("plugins:netbox_timing:timingdomain_drift", args=[self.domain.pk])
        text = json.dumps([entry("A", "west", parent=("GM", "east")), entry("Nobody", "eth9")])
        for data in ({"text": text}, {"file": SimpleUploadedFile("states.json", text.encode())}):
            with self.subTest(way=next(iter(data))):
                response = client.post(page, data)
                self.assertContains(response, f">{self.a.device}</a>")
                self.assertContains(response, "Nobody")
        self.assertContains(client.post(page, {"text": "["}), "The text is not valid JSON.")

    def test_size_limit(self) -> None:
        """A file above the size NetBox accepts for a request is refused on the page."""
        client = self.make_admin_client()
        page = reverse("plugins:netbox_timing:timingdomain_drift", args=[self.domain.pk])
        with override_settings(DATA_UPLOAD_MAX_MEMORY_SIZE=1000):
            response = client.post(page, {"file": SimpleUploadedFile("states.json", b"[" + b" " * 999 + b"]")})
        self.assertContains(response, "The list has 1001 bytes; NetBox accepts at most 1000.")

    def test_other_domain_counted(self) -> None:
        """Entries with another domain number are counted and not looked at."""
        result = self.compare(
            entry("A", "west", parent=("GM", "east")),
            entry("A", "west", domain_number=25),
            entry("Nobody", "eth9", domain_number=999),
        )
        self.assertEqual(result.ignored, 2)
        self.assertEqual(result.unknown_entries, ())
        self.assertEqual([found.position for found in result.primary[0].entries], [1])

    # --- Matching ---

    def test_match(self) -> None:
        """A clock follows the source whose receiving interface and upstream interface are named."""
        result = self.compare(
            entry("A", "west", parent=("GM", "east")), entry("C", "east", parent=("GM", "west")), entry("C", "west")
        )
        self.assertEqual(self.groups(result), {"primary": {"A": 1}, "fallback": {"C": 2}, "no_entries": {"B": None}})
        self.assertEqual([found.position for found in result.fallback[0].entries], [2, 3])

    def test_wrong_parent(self) -> None:
        """Any other parent is not in the plan: another port, another device, an unknown one, the wrong own port."""
        for own, parent in (
            ("west", ("GM", "west")),
            ("west", ("C", "east")),
            ("west", ("Nobody", "eth9")),
            ("west", ("GM", "eth9")),
            ("west", ("", "")),
            ("east", ("GM", "east")),
        ):
            with self.subTest(own=own, parent=parent):
                result = self.compare(entry("A", own, parent=parent))
                self.assertEqual(self.groups(result)["not_in_plan"], {"A": None})
                self.assertEqual(result.unknown_entries, ())

    def test_lowest_rank(self) -> None:
        """With several matching entries the lowest rank counts, whatever their order is."""
        entries = [entry("A", "east", parent=("B", "west")), entry("A", "west", parent=("GM", "east"))]
        for given in (entries, entries[::-1]):
            self.assertEqual(self.groups(self.compare(*given))["primary"], {"A": 1})
        entries[1] = entry("A", "west", parent=("GM", "west"))
        self.assertEqual(self.groups(self.compare(*entries))["fallback"], {"A": 2})

    def make_chassis_clock(self) -> ClockNode:
        """Create an active clock on the first of three chassis members; its port is on the second."""
        members = [self.make_device(name) for name in ("M1", "M2", "M3")]
        self.make_chassis("Stack", *members)
        clock = self.make_clock(self.domain, members[0], "t-bc")
        self.make_source(self.make_port(clock, self.make_interface(members[1], "xe-1")), self.gm.ports.first())
        self.activate(clock)
        return clock

    def test_vc_interface(self) -> None:
        """An interface is looked for on the device first and then on the other members."""
        self.make_chassis_clock()
        upstream = self.gm.ports.first().interface.name
        result = self.compare(entry("M1", "xe-1", parent=("GM", upstream)))
        self.assertEqual(self.groups(result)["primary"], {"M1": 1})
        # An interface of the device itself hides the one of the other member.
        self.make_interface(ClockNode.objects.get(device__name="M1").device, "xe-1")
        result = self.compare(entry("M1", "xe-1", parent=("GM", upstream)))
        self.assertIn("M1", self.groups(result)["no_entries"])
        self.assertEqual([found.device for found in result.unknown_entries], ["M1"])

    def test_entry_names_member(self) -> None:
        """An entry that names the member, or a third one, means the port through the interface."""
        self.make_chassis_clock()
        upstream = self.gm.ports.first().interface.name
        for name in ("M2", "M3"):
            with self.subTest(name=name):
                result = self.compare(entry(name, "xe-1", parent=("GM", upstream)))
                self.assertEqual(self.groups(result)["primary"], {"M1": 1})

    def test_two_member_names_one_port_refused(self) -> None:
        """Two entries that mean the same port under different names are refused."""
        self.make_chassis_clock()
        self.assert_refused_entries(
            [entry("M1", "xe-1"), entry("A", "west"), entry("M2", "xe-1")], "Entries 1, 3 name the same port."
        )

    def test_ambiguous_name(self) -> None:
        """A name that fits several devices, clocks or members is refused, also as a parent."""
        sites = [Site.objects.create(name=name, slug=name) for name in ("one", "two", "three")]
        twins = [self.make_device("Twin", site=site) for site in sites[:2]]
        problem = "several devices are named Twin"
        self.assert_refused_entries([entry("A", "west"), entry("Twin", "eth1")], f"Entry 2: {problem}.")
        self.assert_refused_entries([entry("A", "west", parent=("Twin", "eth1"))], f"Entry 1: {problem}.")
        # Of several devices with the name, the one with a clock in the domain is meant, as in a CSV file.
        self.make_port(self.make_clock(self.domain, twins[0], "t-bc"), "eth1")
        self.assertEqual(len(self.compare(entry("Twin", "eth1")).not_judged), 1)
        self.make_clock(self.domain, twins[1], "t-bc")
        self.assert_refused_entries(
            [entry("Twin", "eth1")], "Entry 1: several clocks of the domain are on devices named Twin."
        )
        self.make_chassis_clock()
        self.make_interface(ClockNode.objects.get(device__name="M1").device.virtual_chassis.members.last(), "xe-1")
        self.assert_refused_entries(
            [entry("M1", "xe-1")],
            "Entry 1: several members of the virtual chassis of M1 have an interface named xe-1.",
        )

    def test_names_mean_the_same_as_in_csv(self) -> None:
        """Reading all names at once gives what the functions of the CSV import give for each name."""
        self.make_chassis_clock()
        members = list(ClockNode.objects.get(device__name="M1").device.virtual_chassis.members.all())
        for member in members[1:]:
            self.make_interface(member, "both")
        for member in members:
            self.make_interface(member, "all")
        pairs = [
            (device, name) for device in ("A", "M1", "M2", "None") for name in ("west", "xe-1", "both", "all", "no")
        ]
        names = _Names(SourcePlan.for_domain(self.domain), pairs)

        def by_lookup(device: str, name: str) -> Any:
            """Return the interface, or None or ``refused``, that the CSV import finds."""
            try:
                return lookup.find_interface(lookup.find_device(device), name)
            except lookup.NameNotFound:
                return None
            except lookup.NameAmbiguous:
                return "refused"

        def at_once(device: str, name: str) -> Any:
            """Return what the drift check finds, in the same form."""
            try:
                return next(iter(names.meaning(device, name).interfaces), None)
            except _AmbiguousName:
                return "refused"

        expected = {pair: by_lookup(*pair) for pair in pairs}
        self.assertEqual({pair: at_once(*pair) for pair in pairs}, expected)
        self.assertEqual(expected["M1", "both"], "refused")

    # --- Groups ---

    def test_five_groups(self) -> None:
        """Each judged clock is in exactly one group."""
        extra = {}
        for name in ("D", "E"):
            extra[name] = self.make_clock(self.domain, name, "t-bc")
            self.make_source(self.make_port(extra[name], "west"), self.c.ports.get(interface__name="east"))
            self.activate(extra[name])
        result = self.compare(
            entry("A", "west", parent=("GM", "east")),
            entry("B", "east", parent=("C", "west")),
            entry("C", "west", parent=("GM", "east")),
            entry("D", "west", "passive"),
        )
        self.assertEqual(
            self.groups(result),
            {
                "primary": {"A": 1},
                "fallback": {"B": 2},
                "not_in_plan": {"C": None},
                "no_slave_port": {"D": None},
                "no_entries": {"E": None},
            },
        )
        self.assertFalse(result.hidden_rows)

    def make_unjudged_clocks(self) -> dict[str, ClockNode]:
        """Create one clock for each reason not to be judged, each with a port ``eth1``."""
        upstream = self.gm.ports.first()
        clocks = {}
        for name, role in (("Planned", "t-bc"), ("Leaving", "t-bc"), ("Own", "t-bc"), ("TC", "t-tc")):
            clocks[name] = self.make_clock(self.domain, name, role)
            self.make_source(self.make_port(clocks[name], "eth1"), upstream)
        self.change(clocks["Leaving"], status="decommissioning")
        self.change(clocks["Own"], primary_reference="prtc-a", status="active")
        self.activate(clocks["TC"])
        return clocks

    def test_who_is_listed(self) -> None:
        """Only active clocks without a reference are judged, no grandmasters and no transparent clocks."""
        self.make_unjudged_clocks()
        self.assertEqual(self.groups(self.compare()), {"no_entries": {"A": None, "B": None, "C": None}})
        free = self.make_domain("Lab", "ieee1588-e2e", domain_number=24)
        clock = self.make_clock(free, "Free", "grandmaster")
        self.activate(clock)
        self.assertEqual(self.groups(compare(free, [], None)), {})

    def test_entries_of_unjudged_clocks_listed(self) -> None:
        """Their entries are listed with the reason, not lost and not called unknown."""
        clocks = self.make_unjudged_clocks()
        result = self.compare(*[entry(name, "eth1") for name in clocks], entry("GM", "east"))
        reference = "The clock has its own primary reference"
        self.assertEqual(
            {found.clock.device.name: found.reason for found in result.not_judged},
            {
                "Planned": "The clock is not active; its status is Planned",
                "Leaving": "The clock is not active; its status is Decommissioning",
                "Own": reference,
                "TC": "A transparent clock has no port state",
                "GM": reference,
            },
        )
        self.assertEqual([found.entry.position for found in result.not_judged], [1, 2, 3, 4, 5])
        self.assertEqual(result.unknown_entries, ())
        free = self.make_domain("Lab", "ieee1588-e2e", domain_number=24)
        clock = self.make_clock(free, "Free", "grandmaster")
        self.make_port(clock, "eth1")
        self.activate(clock)
        reasons = [found.reason for found in compare(free, [entry("Free", "eth1")], None).not_judged]
        self.assertEqual(reasons, ["A grandmaster follows no other clock"])

    def make_transparent_chain(self, domain_name: str, first: str) -> Any:
        """Create the active chain first clock > TC1 > TC2 > TSC."""
        domain = self.make_domain(domain_name)
        return self.make_chain(
            domain,
            names=(first, f"{domain_name} TC1", f"{domain_name} TC2", f"{domain_name} TSC"),
            roles=("t-gm", "t-tc", "t-tc", "t-tsc"),
            active=True,
        )

    def test_through_transparent(self) -> None:
        """Behind transparent clocks the parent is the port of the first other clock."""
        chain = self.make_transparent_chain("Path", "Path GM")
        for parent, group in ((("Path GM", "down"), "primary"), (("Path TC2", "down"), "not_in_plan")):
            with self.subTest(parent=parent):
                result = compare(chain.domain, [entry("Path TSC", "up", parent=parent)], None)
                self.assertEqual(self.groups(result), {group: {"Path TSC": 1 if group == "primary" else None}})

    def test_transparent_chain_without_end(self) -> None:
        """When the transparent clocks lead to no other clock, every parent is outside the plan."""
        domain = self.make_domain("Open")
        near, far, boundary = (
            self.make_clock(domain, name, role) for name, role in (("TC1", "t-tc"), ("TC2", "t-tc"), ("BC", "t-bc"))
        )
        ports = {clock: self.make_port(clock, "down") for clock in (near, far, boundary)}
        source = self.make_port(boundary, "up")
        self.make_source(self.make_port(near, "up"), ports[far])
        gm = self.make_clock(domain, "Open GM", "t-gm", primary_reference="prtc-a")
        self.activate(gm)
        self.make_source(source, self.make_port(gm, "down"), rank=1)
        self.make_source(source, ports[near], rank=2)
        self.activate(boundary)
        for parent in (("TC1", "down"), ("TC2", "down"), ("Nobody", "eth9")):
            with self.subTest(parent=parent):
                result = compare(domain, [entry("BC", "up", parent=parent)], None)
                self.assertEqual(self.groups(result), {"not_in_plan": {"BC": None}})

    def test_unknown_entries(self) -> None:
        """An entry whose device or interface NetBox does not have is listed."""
        result = self.compare(entry("Nobody", "eth9"), entry("A", "eth9"), entry("", "west"), entry("A", "west"))
        self.assertEqual([found.position for found in result.unknown_entries], [1, 2, 3])
        self.assertEqual(self.groups(result)["no_slave_port"], {"A": None})

    def test_non_port_interface(self) -> None:
        """An interface that carries no port of this domain is listed with the unknown ones."""
        self.make_interface(self.a.device, "mgmt")
        other = self.make_domain("Other", domain_number=25)
        self.make_port(self.make_clock(other, self.a.device, "t-bc"), "elsewhere")
        result = self.compare(entry("A", "mgmt"), entry("A", "elsewhere"))
        self.assertEqual([found.interface for found in result.unknown_entries], ["mgmt", "elsewhere"])
        self.assertIn("A", self.groups(result)["no_entries"])


class LoadTextTest(DriftMixin, SimpleTestCase):
    """An uploaded file or pasted text becomes data."""

    def test_json(self) -> None:
        """Text and the bytes of a file, also with a byte order mark, are read."""
        for text in ('[{"a": 1}]', b'[{"a": 1}]', b'\xef\xbb\xbf[{"a": 1}]'):
            with self.subTest(text=text):
                self.assertEqual(load_text(text), [{"a": 1}])

    def test_not_json(self) -> None:
        """Anything else is refused with one message, also what the reader itself cannot follow."""
        for text in ("", "[", b"\xff\xfe\xfd", "[" * 200000, "9" * 5000):
            with self.subTest(text=text[:10]):
                self.assert_messages(load_text, text, "The text is not valid JSON.")

    def test_size_limit(self) -> None:
        """The limit counts bytes; exactly the limit is accepted, and no limit accepts everything."""
        with override_settings(DATA_UPLOAD_MAX_MEMORY_SIZE=6):
            self.assertEqual(load_text('["é"]'), ["é"])
            self.assert_messages(load_text, '["éa"]', "The list has 7 bytes; NetBox accepts at most 6.")
            self.assert_messages(load_text, b'["abc"]', "The list has 7 bytes; NetBox accepts at most 6.")
        with override_settings(DATA_UPLOAD_MAX_MEMORY_SIZE=None):
            self.assertEqual(load_text('["abcdef"]'), ["abcdef"])


class DriftHiddenRowsTest(DriftMixin, TestCase):
    """The comparison rests on all rows; what the user may not view is left out and said to be."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create an active chain and the entries of a network that follows it."""
        cls.domain = cls.make_domain()
        cls.plan = cls.make_chain(cls.domain, active=True)
        cls.gm, cls.bc1, cls.bc2, cls.tsc = cls.plan.clocks
        cls.entries = [
            entry("BC1", "up", parent=("GM", "down")),
            entry("BC2", "up", parent=("BC1", "down")),
            entry("GM", "down"),
        ]

    def viewer(self, hidden: Any = None, device_limits: Any = None, interface_limits: Any = None):
        """Return a user who may view devices and interfaces within limits, and all rows of the plugin but one."""
        user = self.make_viewer_without(hidden) if hidden else self.make_user("viewer", *VIEW_ALL)
        self.grant(user, "dcim.view_device", device_limits)
        self.grant(user, "dcim.view_interface", interface_limits)
        return user

    def test_everything_visible(self) -> None:
        """Nothing is left out for a user who may view all rows."""
        result = compare(self.domain, self.entries, self.viewer())
        self.assertEqual(result, compare(self.domain, self.entries, None))
        self.assertFalse(result.hidden_rows)
        self.assertEqual(self.groups(result), {"primary": {"BC1": 1, "BC2": 1}, "no_entries": {"TSC": None}})

    def test_hidden_clock(self) -> None:
        """The hidden clock is in no group, its entry is not called unknown, and it still counts as a parent."""
        result = compare(self.domain, self.entries, self.viewer(self.bc1))
        self.assertEqual(self.groups(result), {"primary": {"BC2": 1}, "no_entries": {"TSC": None}})
        self.assertEqual(result.unknown_entries, ())
        self.assertTrue(result.hidden_rows)

    def test_hidden_clock_without_entries(self) -> None:
        """A hidden clock is said to be left out although no entry of the list is."""
        result = compare(self.domain, self.entries, self.viewer(self.tsc))
        self.assertEqual(self.groups(result), {"primary": {"BC1": 1, "BC2": 1}})
        self.assertEqual(len(result.not_judged), 1)
        self.assertTrue(result.hidden_rows)

    def test_hidden_unjudged_clock(self) -> None:
        """An entry for a hidden clock that is not judged is left out as well."""
        result = compare(self.domain, self.entries, self.viewer(self.gm))
        self.assertEqual(result.not_judged, ())
        self.assertEqual(self.groups(result)["primary"], {"BC1": 1, "BC2": 1})
        self.assertTrue(result.hidden_rows)

    def test_hidden_port(self) -> None:
        """The clock of a hidden port keeps its right group; the entry for the port is not shown."""
        port = TimingPort.objects.get(clock=self.bc1, interface__name="up")
        result = compare(self.domain, self.entries, self.viewer(port))
        self.assertEqual(self.groups(result)["primary"], {"BC1": 1, "BC2": 1})
        self.assertEqual([found.entries for found in result.primary if found.clock == self.bc1], [()])
        self.assertTrue(result.hidden_rows)

    def test_hidden_device_and_interface(self) -> None:
        """An entry for a device or interface the user may not view is not called unknown."""
        self.make_interface(self.make_device("Secret"), "eth1")
        entries = [entry("Secret", "eth1"), entry("Secret", "eth2"), entry("Nobody", "eth1")]
        shown = [{"name__in": ["GM", "BC1", "BC2", "TSC"]}]
        result = compare(self.domain, entries, self.viewer(device_limits=shown))
        self.assertEqual([found.device for found in result.unknown_entries], ["Nobody"])
        self.assertTrue(result.hidden_rows)
        user = self.make_user("other viewer", *VIEW_ALL, "dcim.view_device")
        result = compare(self.domain, entries, user)
        self.assertEqual([found.position for found in result.unknown_entries], [2, 3])
        self.assertTrue(result.hidden_rows)
