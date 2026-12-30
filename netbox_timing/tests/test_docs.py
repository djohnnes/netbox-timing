"""The documentation and the help texts say what the plugin does, no less and no more."""

import ast
import contextlib
import csv
import io
import json
import re
import tomllib

from core.models import ObjectType
from dcim.models import Device, Site
from django.core.management import get_commands
from django.db.models import Model, ProtectedError
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from extras.choices import JournalEntryKindChoices
from extras.models import CustomField, JournalEntry, Tag
from tenancy.models import Tenant
from users.constants import TOKEN_PREFIX
from users.models import Owner, Token, User

import netbox_timing
from netbox_timing import choices
from netbox_timing.actions import make_primary
from netbox_timing.analysis.failure import answer_failure
from netbox_timing.csv_export import IMPORT_FORMS, export_response
from netbox_timing.forms.clock import ClockNodeImportForm
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.navigation import menu
from netbox_timing.profiles import (
    ATTRIBUTE_VALUES,
    CLOCK_ATTRIBUTES,
    DEFAULT_DYNAMIC_ALLOWANCE_NS,
    DEFAULT_NETWORK_LIMIT_NS,
    DEFAULT_PORT_LOCAL_PRIORITY,
    INTERVAL_RANGES,
    MUST_BE_EMPTY,
    PROFILES,
    REFERENCE_REQUIRED_ROLES,
    SOURCELESS_ROLES,
    T_GM_REFERENCE_VALUES,
)

from .base import TimingObjectsMixin
from .csv_files import read_csv
from .documentation import code_blocks, pages, repository, running_text

# Fields every model of NetBox has; the documentation does not list them for each model.
COMMON_FIELDS = {"id", "created", "last_updated", "custom_field_data"}


def section(page: str, heading: str) -> str:
    """Return the text of one section of a page, up to the next heading of the same or a higher level."""
    level = len(heading) - len(heading.lstrip("#"))
    _, found, rest = f"\n{page}".partition(f"\n{heading}\n")
    if not found:
        raise AssertionError(f"The heading {heading!r} is missing")
    return re.split(rf"^#{{1,{level}}} ", rest, maxsplit=1, flags=re.MULTILINE)[0]


def anchor(heading: str) -> str:
    """Return the anchor MkDocs gives a heading."""
    return re.sub(r"[-\s]+", "-", re.sub(r"[^\w\s-]", "", heading).strip().lower())


class HelpTextTest(SimpleTestCase):
    """The help texts of the fields explain values that cannot be guessed."""

    def test_clock_class_meanings(self) -> None:
        """The help text of clock_class and the documentation give the meaning of every clockClass."""
        help_text = str(ClockNode._meta.get_field("clock_class").help_text)
        for meaning in (
            "planned for normal operation",
            "6 T-GM locked to a PRTC",
            "7 T-GM in holdover within specification",
            "140, 150, 160 T-GM in holdover out of specification, traceable to a category 1, 2 or 3 frequency source",
            "135 T-BC in holdover within specification",
            "165 T-BC in holdover out of specification",
            "248 T-GM or T-BC in free run",
            "255 T-TSC",
        ):
            with self.subTest(meaning):
                self.assertIn(meaning, help_text)
        rows = re.findall(r"^\| ([\d, ]+) \| (.+) \|$", section(pages()["models.md"], "### clockClass"), re.MULTILINE)
        self.assertEqual(
            dict(rows),
            {
                "6": "T-GM connected to a PRTC in locked mode",
                "7": "T-GM in holdover, within specification",
                "140, 150, 160": "T-GM in holdover, out of specification, traceable to a category 1, 2 or 3 "
                "frequency source",
                "135": "T-BC in holdover, within specification",
                "165": "T-BC in holdover, out of specification",
                "248": "T-GM or T-BC in free run",
                "255": "T-TSC",
            },
        )


class DocsTest(TimingObjectsMixin, TestCase):
    """The pages below ``docs/``."""

    def test_only_the_ptp4l_template(self) -> None:
        """There is one Jinja block in all pages, it is for ptp4l, and the page says what has no template."""
        blocks = [(name, language, text) for name, page in pages().items() for language, text in code_blocks(page)]
        jinja = [(name, text) for name, language, text in blocks if language == "jinja" or "{%" in text]
        self.assertEqual([name for name, _ in jinja], ["config-template.md"])
        self.assertIn("Configuration of ptp4l", jinja[0][1])
        self.assertNotIn("ts2phc", jinja[0][1])
        self.assertIn(
            "There is no template for ts2phc, because the plan does not hold its pin and receiver settings, and none"
            " for routers, because their syntax belongs to each vendor.",
            running_text(pages()["config-template.md"]),
        )

    def test_render_permission_limit_stated(self) -> None:
        """The pages on the template, the permissions and the limits say that rendering ignores view permissions."""
        sentence = (
            "NetBox's own page and REST action that render a config template show what the template reads,"
            " whatever rows the user may view."
        )
        for name in ("config-template.md", "permissions.md", "limits.md"):
            with self.subTest(name):
                self.assertIn(sentence, running_text(pages()[name]))

    def test_linuxptp_minimum_stated(self) -> None:
        """The page names linuxptp 4.2 and the comparison of the names, and claims no run of ptp4l."""
        page = running_text(pages()["config-template.md"])
        self.assertIn("The template needs linuxptp 4.2 or later.", page)
        self.assertIn("All option names of the template were compared with the manual of linuxptp 4.2.", page)
        everything = " ".join(running_text(text) for text in pages().values())
        self.assertEqual(set(re.findall(r"linuxptp (\d[\d.]*\d)", everything)), {"4.2"})
        for claim in (r"tested with (ptp4l|linuxptp)", r"ptp4l (was|has been|accepts|starts|runs|reads)", r"verified"):
            with self.subTest(claim):
                self.assertNotRegex(everything, claim)

    def test_names_the_one_tested_version(self) -> None:
        """The declared range and the one tested version are stated, and no page names another version as tested."""
        for name in ("index.md", "limits.md"):
            with self.subTest(name):
                page = running_text(pages()[name])
                self.assertRegex(page, r"4\.7\.0 to 4\.7\.99")
                self.assertRegex(page, r"tested on NetBox 4\.7\.6 only\.")
        everything = " ".join(running_text(text) for text in pages().values())
        self.assertEqual(set(re.findall(r"\b4\.7\.\d+", everything)), {"4.7.0", "4.7.99", "4.7.6"})

    def test_every_field_is_described(self) -> None:
        """The table of each model on the page about the models lists exactly the fields of the model."""
        models: dict[str, type[Model]] = {
            "## Timing domain": TimingDomain,
            "## Clock": ClockNode,
            "## Timing port": TimingPort,
            "## Timing source": TimingSource,
        }
        for heading, model in models.items():
            with self.subTest(heading):
                table = section(pages()["models.md"], heading).split("\n### ")[0]
                cells = re.findall(r"^\| (`.+?`) \|", table, re.MULTILINE)
                described = [name for cell in cells for name in re.findall(r"`(\w+)`", cell)]
                fields = {field.name for field in model._meta.concrete_fields}
                self.assertEqual(sorted(described), sorted(fields - COMMON_FIELDS))

    def test_every_choice_is_described(self) -> None:
        """The page about the models names the stored value and the name of every choice."""
        page = pages()["models.md"]
        text = running_text(page)
        stored = (
            choices.ProfileChoices,
            choices.TransportChoices,
            choices.DelayMechanismChoices,
            choices.SynceOptionChoices,
            choices.ClockStatusChoices,
            choices.RoleChoices,
            choices.PrimaryReferenceChoices,
            choices.PerformanceClassChoices,
            choices.MulticastAddressChoices,
            choices.QualityLevelChoices,
        )
        for choice_set in stored:
            for value, label, *_ in choice_set.CHOICES:
                with self.subTest(choice_set=choice_set.__name__, value=value):
                    self.assertIn(f"`{value}`", page)
                    # The names of the statuses differ from the stored values in the first letter only.
                    if choice_set is not choices.ClockStatusChoices:
                        self.assertIn(str(label), text)
        for code, label in choices.WarningChoices.CHOICES:
            with self.subTest(code):
                self.assertIn(f"| {label} | `{code}` |", pages()["budget-and-warnings.md"])
        for value in choices.PortStateChoices.values():
            self.assertIn(f"`{value}`", pages()["drift.md"])
        for value in choices.BudgetStateChoices.values():
            self.assertIn(f"`{value}`", pages()["api.md"])

    def test_profile_table(self) -> None:
        """The table of the profiles gives the numbers and defaults that the rules use."""
        table = section(pages()["models.md"], "### Profiles")
        rows = dict(re.findall(r"^\| `([\w-]+)` \| [^|]+ \| ([^|]+) \|", table, re.MULTILINE))
        expected = {}
        for profile, rules in PROFILES.items():
            expected[profile] = "any"
            if rules.domain_numbers is not None:
                low, high = rules.domain_numbers
                expected[profile] = f"{low} to {high}, default {rules.default_domain_number}"
        self.assertEqual(rows, expected)

    def test_checked_per_profile_table(self) -> None:
        """The table of what is checked for each profile is the one the rule tables give."""
        table = section(pages()["rules.md"], "## What is checked for each profile")
        rows = {
            row[0]: row[1:]
            for row in re.findall(r"^\| `([\w-]+)`" + r" \| ([^|\n]+?)" * 5 + r" \|$", table, re.MULTILINE)
        }
        unchecked = ({"local_priority": MUST_BE_EMPTY}, dict.fromkeys(CLOCK_ATTRIBUTES, MUST_BE_EMPTY))
        expected = {}
        for profile, rules in PROFILES.items():
            checked = (rules.domain_numbers, rules.transports, rules.delay_mechanisms, INTERVAL_RANGES.get(profile))
            by_role = any(ATTRIBUTE_VALUES[profile, role] not in unchecked for role in rules.roles)
            expected[profile] = tuple("no" if value is None else "yes" for value in checked)
            expected[profile] += ("by role" if by_role else "`local_priority` only",)
        self.assertEqual(rows, expected)

    def test_budget_is_called_a_planning_figure(self) -> None:
        """The page about the budget says what the figure is and names the limits the form offers."""
        page = running_text(pages()["budget-and-warnings.md"])
        self.assertIn("The budget is a planning figure for normal operation.", page)
        self.assertIn(f"offered values {DEFAULT_NETWORK_LIMIT_NS} and {DEFAULT_DYNAMIC_ALLOWANCE_NS}", page)

    def test_filled_reference_values(self) -> None:
        """The table of filled values gives the class, accuracy and variance the plugin fills for each reference."""
        table = section(pages()["models.md"], "### Values that are filled")
        rows = re.findall(r"^\| T-GM with (e?PRTC(?:-[AB])?) \| (\w+) \| (\w+) \| (\w+) \|", table, re.MULTILINE)
        names = dict(choices.PrimaryReferenceChoices)
        self.assertEqual(
            {name: tuple(int(value, 0) for value in values) for name, *values in rows},
            {str(names[reference]): tuple(values.values()) for reference, values in T_GM_REFERENCE_VALUES.items()},
        )

    def test_first_plan_names_the_roles(self) -> None:
        """The steps of a first plan name the roles that need a reference and those that have no sources."""
        steps = running_text(section(pages()["index.md"], "## A first plan"))
        roles = dict(choices.RoleChoices)
        needing, sourceless = (
            {str(roles[role]).lower() for role in group} for group in (REFERENCE_REQUIRED_ROLES, SOURCELESS_ROLES)
        )
        (found,) = re.findall(r"Give a (.+?) or a (.+?) its primary reference", steps)
        self.assertEqual({name.lower() for name in found}, needing)
        (found,) = re.findall(r"A clock with the role (.+?), (.+?) or (.+?) has no sources", steps)
        self.assertEqual({name.lower() for name in found}, sourceless)

    def test_deletions_in_netbox_refused(self) -> None:
        """NetBox refuses to delete what the start page says it refuses to delete."""
        self.assertIn(
            "NetBox refuses to delete a device, an interface or an IP address that the plan uses, a tenant that a"
            " timing domain has, and an owner that a timing domain or a clock has.",
            running_text(section(pages()["index.md"], "## What it changes in NetBox")),
        )
        tenant = Tenant.objects.create(name="Example", slug="example")
        domain = self.make_domain("Partial", choices.ProfileChoices.G8275_2, tenant=tenant)
        clock = self.make_clock(domain, "gm1", choices.RoleChoices.T_GM)
        interface = self.make_interface(clock.device, "eth1")
        address = self.make_address(interface, "192.0.2.1/24")
        self.make_port(clock, interface, ip_address=address)
        owners = [Owner.objects.create(name=name) for name in ("Core team", "Access team")]
        domain.owner, clock.owner = owners
        domain.save()
        clock.save()
        for row in (clock.device, interface, address, tenant, *owners):
            with self.subTest(row=row), self.assertRaises(ProtectedError):
                row.delete()

    def test_failure_example(self) -> None:
        """The example of the failure question has the sources of the table and the answer the plugin gives."""
        page = section(pages()["failure.md"], "## How it is found")
        rows = re.findall(r"^\| ([ABC]) \| (\S+) \| (\S+) \|$", page, re.MULTILINE)
        ring = self.make_ring(self.make_domain("Ring"), names=("T-GM", "A", "B", "C"), active=True)
        sources = {
            clock.device.name: tuple(source.upstream.clock.device.name for source in clock.sources.order_by("rank"))
            for clock in ring.clocks[1:]
        }
        self.assertEqual({name: tuple(upstream) for name, *upstream in rows}, sources)
        result = answer_failure(ring.clocks[1], None)
        self.assertEqual([entry.clock.device.name for entry in result.primary], ["T-GM"])
        self.assertEqual({entry.clock.device.name: entry.rank for entry in result.fallback}, {"B": 2, "C": 2})
        self.assertEqual(result.holdover, ())
        self.assertIn("B and C move to a fallback, both with rank 2.", running_text(page))

    def test_rights_to_enter_a_plan(self) -> None:
        """The named permissions are enough to enter a clock and a port, and each view permission is needed."""
        domain = self.make_domain("Metro")
        device = self.make_device("gm1")
        interface = self.make_interface(device, "eth1")
        needed = {
            "clocks": ("dcim.view_device", "netbox_timing.view_timingdomain"),
            "ports": ("dcim.view_interface", "netbox_timing.view_clocknode"),
        }
        bodies: dict[str, dict[str, object]] = {
            "clocks": {"device": device.pk, "domain": domain.pk, "role": "t-gm"},
            "ports": {"interface": interface.pk, "master_only": True},
        }
        adding = ("netbox_timing.add_clocknode", "netbox_timing.add_timingport")
        for endpoint, permissions in needed.items():
            url = f"/api/plugins/timing/{endpoint}/"
            for missing in permissions:
                user = self.make_user(f"without-{missing}", *adding, *(name for name in permissions if name != missing))
                self.client.force_login(user)
                answer = self.client.post(url, bodies[endpoint], content_type="application/json")
                self.assertEqual(answer.status_code, 400, f"{endpoint} without {missing}: {answer.content!r}")
            self.client.force_login(self.make_user(f"planner-{endpoint}", *adding, *permissions))
            answer = self.client.post(url, bodies[endpoint], content_type="application/json")
            self.assertEqual(answer.status_code, 201, answer.content)
            if endpoint == "clocks":
                bodies["ports"]["clock"] = answer.json()["id"]

    def test_older_tokens(self) -> None:
        """A token of version 1 is sent with the word Token, and one of version 2 begins as the page says."""
        page = running_text(pages()["api.md"])
        self.assertIn(f"a token of version 2, which begins with {TOKEN_PREFIX}.", page)
        self.assertIn("Authorization: Token $TOKEN", page)
        token = Token.objects.create(user=User.objects.create_superuser("script"), version=1)
        answer = self.client.get("/api/plugins/timing/domains/", headers={"Authorization": f"Token {token.plaintext}"})
        self.assertEqual(answer.status_code, 200)

    def test_devices_that_share_a_name(self) -> None:
        """A clock on a device whose name several devices have cannot be imported, as the limits say."""
        self.assertIn("Devices that share a name.", running_text(pages()["limits.md"]))
        self.make_domain("Metro")
        self.make_device("gm1")
        Device.objects.update(tenant=Tenant.objects.create(name="Example", slug="example"))
        self.make_device("gm1")
        form = ClockNodeImportForm({"domain": "Metro", "device": "gm1", "role": "t-gm"})
        self.assertFalse(form.is_valid())
        self.assertEqual(form.errors["device"], ["Several devices are named gm1."])

    def test_columns_that_name_a_row(self) -> None:
        """The columns to search for empty cells are those the import requires, and the export empties them."""
        table = section(pages()["csv.md"], "### Rows that cannot be named")
        rows = re.findall(r"^\| ([\w ]+) \| (`.+`) \|$", table, re.MULTILINE)
        naming = {"name", "domain", "device", "interface", "upstream_device", "upstream_interface"}
        expected = [
            {name for name, field in form().fields.items() if field.required and name in naming}
            for form in IMPORT_FORMS.values()
        ]
        self.assertEqual([set(re.findall(r"`(\w+)`", columns)) for _, columns in rows], expected)
        self.make_clock(self.make_domain("Metro"), self.make_device(None), choices.RoleChoices.T_GM)
        (row,) = csv.DictReader(export_response(ClockNode.objects.all()).content.decode().splitlines())
        self.assertEqual((row["domain"], row["device"]), ("Metro", ""))

    def test_emptied_line_is_found_by_counting(self) -> None:
        """The file has the order of the list, also among devices of one name, once a remembered sorting is gone."""
        self.assertIn(
            "the file has the rows in the order of the list, as long as the list has the same filters and is not "
            "sorted by a column",
            running_text(section(pages()["csv.md"], "### Rows that cannot be named")),
        )
        self.client.force_login(User.objects.create_superuser("planner"))
        metro, access = self.make_domain("Metro"), self.make_domain("Access")
        # Created against the order of the list, so that the order of creation would not do.
        for domain in (metro, access):
            upstream = self.make_port(self.make_clock(domain, f"GM {domain.name}", choices.RoleChoices.T_GM))
            for number, name in enumerate(("Z", None, "Twin", "Twin", "A")):
                site = Site.objects.create(name=f"{domain.name} {number}", slug=f"{domain.name}-{number}".lower())
                clock = self.make_clock(domain, self.make_device(name, site=site), choices.RoleChoices.T_BC)
                for rank, interface in ((2, "eth2"), (1, "eth1")):
                    self.make_source(self.make_port(clock, interface), upstream, rank=rank)
        for model in (TimingDomain, ClockNode, TimingPort, TimingSource):
            name = model._meta.model_name
            address = reverse(f"plugins:netbox_timing:{name}_list")
            for number, row in enumerate(model.objects.order_by("-pk")):
                row.tags.add(Tag.objects.get_or_create(name=f"{name} {number}", slug=f"{name}-{number}")[0])
            for filters in ("", "&q=Twin"):
                with self.subTest(model=name, filters=filters):
                    self.client.get(f"{address}?sort=id")
                    remembered = [
                        row.record.pk for row in self.client.get(f"{address}?{filters}").context["table"].rows
                    ]
                    shown = [
                        row.record.pk for row in self.client.get(f"{address}?{filters}&sort=").context["table"].rows
                    ]
                    lines = read_csv(self.client.get(f"{address}?export=import{filters}"))
                    written = [model.objects.get(tags__slug=line["tags"]).pk for line in lines]
                    self.assertEqual(written, shown)
                    if len(shown) > 1:
                        self.assertNotEqual(remembered, shown)

    def test_custom_value_without_column_carried_over_by_rest(self) -> None:
        """REST shows and writes a custom field that cannot be edited in the UI, and the export empties the row."""
        for page, heading in (("csv.md", "### Rows that cannot be named"), ("installation-runbook.md", "### Remove")):
            self.assertIn(
                "A custom field that cannot be edited in the UI", running_text(section(pages()[page], heading))
            )
        for editable in ("no", "hidden"):
            custom_field = CustomField.objects.create(
                name=f"kept_{editable}", type="text", ui_editable=editable, default="Usual"
            )
            custom_field.object_types.add(ObjectType.objects.get_for_model(TimingDomain))
        domain = self.make_domain("Metro")
        address = reverse("plugins-api:netbox_timing-api:timingdomain-detail", args=[domain.pk])
        self.client.force_login(User.objects.create_superuser("planner"))

        def exported() -> dict[str, str]:
            """Return the row of the domain in the export for import."""
            return read_csv(export_response(TimingDomain.objects.all()))[0]

        self.assertEqual(exported()["name"], "Metro")
        for editable in ("no", "hidden"):
            for value in ("Special", "Usual"):
                values = {"custom_fields": {f"kept_{editable}": value}}
                self.client.patch(address, values, content_type="application/json")
                self.assertEqual(self.client.get(address).json()["custom_fields"][f"kept_{editable}"], value)
                self.assertNotIn(f"cf_kept_{editable}", exported())
                self.assertEqual(exported()["name"], "Metro" if value == "Usual" else "")

    def test_ranks_do_not_set_local_priorities(self) -> None:
        """Receiving ports get the same local priority whatever the ranks are, and Make primary leaves it."""
        page = running_text(section(pages()["config-template.md"], "### Ranks and local priorities"))
        self.assertIn(f"fills an empty local priority of a port with {DEFAULT_PORT_LOCAL_PRIORITY}", page)
        ring = self.make_ring(self.make_domain("Ring"))
        make_primary(ring.sources[4, 2], User.objects.create_superuser("planner"))
        self.assertEqual(
            {port.local_priority for port in TimingPort.objects.all()},
            {DEFAULT_PORT_LOCAL_PRIORITY},
        )

    def store_csv_example(self) -> None:
        """Store the rows of the CSV example in the order of the page."""
        blocks = [text for language, text in code_blocks(pages()["csv.md"]) if language == "csv"]
        domains, clocks, ports, sources = (list(csv.DictReader(text.splitlines())) for text in blocks)
        for row in domains:
            self.store(TimingDomain(**row))
        for row in clocks:
            domain = TimingDomain.objects.get(name=row.pop("domain"))
            device, role = row.pop("device"), row.pop("role")
            self.make_clock(domain, device, role, **{name: value or None for name, value in row.items()})
        for row in ports:
            clock = ClockNode.objects.get(domain__name=row.pop("domain"), device__name=row.pop("device"))
            row["master_only"] = {"true": True, "false": False}[row["master_only"]]
            self.make_port(clock, row.pop("interface"), **row)
        for row in sources:
            receiving, upstream = (
                TimingPort.objects.get(
                    clock__domain__name=row["domain"],
                    clock__device__name=row[f"{end}device"],
                    interface__name=row[f"{end}interface"],
                )
                for end in ("", "upstream_")
            )
            link = int(row["link_time_error_ns"])
            self.make_source(receiving, upstream, rank=int(row["rank"]), link_time_error_ns=link)
        self.assertEqual([len(rows) for rows in (domains, clocks, ports, sources)], [1, 2, 2, 1])

    def test_csv_example_is_a_valid_plan(self) -> None:
        """The rules accept the rows of the CSV example, and its clocks can be activated."""
        self.store_csv_example()
        self.activate(*ClockNode.objects.order_by("device__name"))
        self.assertEqual(ClockNode.objects.filter(status="active").count(), 2)

    def test_graphql_examples(self) -> None:
        """Every GraphQL example answers with the rows it describes."""
        self.store_csv_example()
        TimingDomain.objects.update(tenant=Tenant.objects.create(name="Example", slug="example"))
        self.make_domain("Other")
        self.client.force_login(User.objects.create_superuser("reader"))
        queries = [text for language, text in code_blocks(pages()["api.md"]) if language == "graphql"]
        answers = []
        for query in queries:
            answer = self.client.post(reverse("graphql"), {"query": query}, content_type="application/json")
            self.assertNotIn("errors", answer.json())
            answers.append(answer.json()["data"])
        self.assertEqual(
            answers,
            [
                {
                    "timing_source_list": [
                        {
                            "rank": 1,
                            "clock": {"device": {"name": "ru1"}, "domain": {"name": "Metro"}},
                            "port": {"interface": {"name": "eth0"}},
                            "upstream": {"clock": {"device": {"name": "gm1"}}, "interface": {"name": "eth1"}},
                        }
                    ]
                },
                {"timing_source_list": [{"display": "ru1 (Metro) rank 1", "link_time_error_ns": 10}]},
                {"timing_domain_list": [{"name": "Metro"}]},
            ],
        )

    def test_rule_messages(self) -> None:
        """Every message on the page about the rules is, word for word, a message of the rules."""
        messages = set()
        for path in (repository() / "netbox_timing" / "rules").glob("*.py"):
            for node in ast.walk(ast.parse(path.read_text("utf-8"))):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    messages.add(re.sub(r"%\((\w+)\)[sd]", r"<\1>", node.value))
        documented = re.findall(r"^\| [\w ]+ \| `(.+)` \|$", section(pages()["rules.md"], "## Messages"), re.MULTILINE)
        self.assertGreater(len(documented), 60)
        self.assertEqual(sorted(set(documented) - messages), [])

    def test_json_examples(self) -> None:
        """Every JSON example can be read, and the drift example has the keys the page lists."""
        read = {
            name: [json.loads(text) for language, text in code_blocks(page) if language == "json"]
            for name, page in pages().items()
        }
        (entries,) = read["drift.md"]
        keys = {"device", "interface", "domain_number", "state"}
        self.assertEqual([entry["state"] for entry in entries], ["slave", "master"])
        self.assertEqual(set(entries[0]), keys | {"parent_device", "parent_interface"})
        self.assertEqual(set(entries[1]), keys)
        self.assertEqual(len(read["api.md"]), 3)

    def test_installation_versions_and_names(self) -> None:
        """The installation page names the versions, the package and the plugin as the package itself does."""
        page = pages()["installation-runbook.md"]
        config = netbox_timing.config
        project = tomllib.loads((repository() / "pyproject.toml").read_text("utf-8"))["project"]
        table = dict(
            re.findall(r"^\| (\w+) \| (.+) \|$", section(page, "## Before you start (both variants)"), re.MULTILINE)
        )
        self.assertEqual(table["Plugin"], netbox_timing.__version__)
        self.assertEqual(table["NetBox"], f"{config.min_version} to {config.max_version}; tested on 4.7.6 only")
        self.assertEqual(f">={table['Python']}", f"{project['requires-python']} or later")
        self.assertEqual(project["dependencies"], [])
        self.assertEqual((config.required_settings, config.default_settings), ([], {}))
        files = set(re.findall(r"netbox_timing-\d[^\s#]*\.whl", page))
        self.assertEqual(files, {f"netbox_timing-{netbox_timing.__version__}-py3-none-any.whl"})
        self.assertIn(f"pip show {project['name']}\n", page)
        self.assertIn(f"pip uninstall --yes {project['name']}\n", page)
        listed = [
            ast.literal_eval(text.partition("=")[2].strip()) for name, text in code_blocks(page) if name == "python"
        ]
        self.assertEqual(listed, [[config.name]])
        self.assertIn(f"**{menu.label}**", page)
        self.assertFalse(
            (repository() / "netbox_timing" / "static").exists(), "the page says there are no static files"
        )

    def test_installation_commands_exist(self) -> None:
        """Every management command of the installation page exists, and its Python code can be compiled."""
        shell = "".join(text for name, text in code_blocks(pages()["installation-runbook.md"]) if name == "bash")
        names = set(re.findall(r"manage\.py (\w+)", shell))
        self.assertEqual(names, {"migrate", "reindex", "shell", "showmigrations"})
        self.assertLessEqual(names, set(get_commands()))
        self.assertEqual(set(re.findall(r"manage\.py (?:showmigrations|migrate) (\w+)", shell)), {"netbox_timing"})
        codes = re.findall(r'shell -c "(.+?)"$', shell, re.MULTILINE | re.DOTALL)
        self.assertEqual(len(codes), shell.count("shell -c"))
        for code in codes:
            with self.subTest(code):
                compile(code, "installation-runbook.md", "exec")

    def test_installation_commands_belong_to_one_variant(self) -> None:
        """All shell commands stand under the bare-metal variant, and the container variant is marked as without any."""
        page = pages()["installation-runbook.md"]
        bare = section(page, "## Bare-metal variant")
        shell = [text for name, text in code_blocks(page) if name == "bash"]
        self.assertEqual([text for name, text in code_blocks(bare) if name == "bash"], shell)
        self.assertIn("This page has no commands for containers", running_text(section(page, "## Container variant")))

    def test_installation_saves_are_found_again(self) -> None:
        """The restore looks for the files and folders under the names the save and the upgrade give them."""
        page = pages()["installation-runbook.md"]
        restore = section(page, "### Restore the saved database")
        for heading, variable in (("### Save the database", "DUMP"), ("### Upgrade", "OLD")):
            with self.subTest(heading):
                (written,) = re.findall(
                    rf"^export {variable}=(\S+)\$\(date \+%Y%m%d-%H%M%S\)", section(page, heading), re.MULTILINE
                )
                (read,) = re.findall(rf"^export {variable}=\$\(ls (?:-d )?(\S+)\*", restore, re.MULTILINE)
                self.assertEqual(written, read)
        self.assertLess(restore.index("--file=/dev/null"), restore.index("dropdb"))

    def test_installation_counts_the_rows(self) -> None:
        """The command before the removal prints the number of rows of each of the four lists."""
        self.make_ring(self.make_domain("Ring"))
        shell = section(pages()["installation-runbook.md"], "### Remove")
        (code,) = [code for code in re.findall(r'shell -c "(.+?)"$', shell, re.MULTILINE) if "count()" in code]
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            exec(code, {})
        rows = (TimingDomain, 1), (ClockNode, 4), (TimingPort, 8), (TimingSource, 6)
        self.assertEqual(
            output.getvalue().splitlines(), [f"{number} {model._meta.verbose_name_plural}" for model, number in rows]
        )

    def test_installation_check_before_uninstall(self) -> None:
        """The check before the removal of the package fails while PLUGINS names the plugin, in whatever form."""
        shell = section(pages()["installation-runbook.md"], "### Remove")
        before, found, _ = shell.partition("pip uninstall")
        self.assertTrue(found)
        (code,) = [code for code in re.findall(r'shell -c "(.+?)"$', before, re.MULTILINE) if "PLUGINS" in code]
        with self.settings(PLUGINS=["other", "netbox_timing"]), self.assertRaises(SystemExit) as stopped:
            exec(code, {})
        self.assertEqual(stopped.exception.code, "STOP: PLUGINS still names netbox_timing")
        output = io.StringIO()
        with self.settings(PLUGINS=["other"]), contextlib.redirect_stdout(output):
            exec(code, {})
        self.assertEqual(output.getvalue(), "PLUGINS no longer names netbox_timing\n")

    def test_installation_removes_attached_rows(self) -> None:
        """The code of the section about removal deletes the notes and tags of the plugin's rows and no others."""
        clock = self.make_clock(self.make_domain("Metro"), "gm1", choices.RoleChoices.T_GM)
        tag = Tag.objects.create(name="Core", slug="core")
        for row in (clock, clock.device):
            row.tags.add(tag)
            JournalEntry.objects.create(assigned_object=row, kind=JournalEntryKindChoices.KIND_INFO, comments="note")
        shell = section(pages()["installation-runbook.md"], "### Remove")
        codes = [code for code in re.findall(r'shell -c "(.+?)"$', shell, re.MULTILINE | re.DOTALL) if "extras" in code]
        self.assertEqual(len(codes), 1)
        exec(codes[0], {})
        self.assertEqual((clock.journal_entries.count(), clock.tags.count()), (0, 0))
        self.assertEqual((clock.device.journal_entries.count(), clock.device.tags.count()), (1, 1))

    def test_help_button_opens_the_section_of_the_model(self) -> None:
        """The Help button of each add and edit form leads to the heading of the model in the public documentation."""
        chain = self.make_chain(self.make_domain())
        rows = {
            "timing-domain": chain.domain,
            "clock": chain.clocks[0],
            "timing-port": TimingPort.objects.first(),
            "timing-source": TimingSource.objects.first(),
        }
        headings = {anchor(text) for text in re.findall(r"^#+ (.+)$", pages()["models.md"], re.MULTILINE)}
        self.client.force_login(User.objects.create_superuser("helped"))
        for target, row in rows.items():
            name = f"plugins:netbox_timing:{row._meta.model_name}"
            for page in (reverse(f"{name}_add"), reverse(f"{name}_edit", args=[row.pk])):
                with self.subTest(page):
                    html = self.client.get(page).text
                    link = re.search(r'<a href="([^"]+)"[^>]*title="View model documentation"', html)
                    self.assertEqual(
                        link and link[1],
                        f"https://github.com/djohnnes/netbox-timing/blob/main/docs/models.md#{target}",
                    )
                    self.assertIn(target, headings)

    def test_navigation_and_links(self) -> None:
        """The navigation holds every page once, and every link leads to a page and a heading that exist."""
        found = pages()
        navigation = re.findall(r": ([\w-]+\.md)$", (repository() / "mkdocs.yml").read_text("utf-8"), re.MULTILINE)
        self.assertEqual(sorted(navigation), sorted(found))
        anchors = {
            name: {anchor(heading) for heading in re.findall(r"^#+ (.+)$", text, re.MULTILINE)}
            for name, text in found.items()
        }
        for name, text in found.items():
            for page, target in re.findall(r"\]\(([\w-]+\.md)?(?:#([\w-]+))?\)", text):
                with self.subTest(page=name, link=f"{page}#{target}"):
                    self.assertIn(page or name, found)
                    if target:
                        self.assertIn(target, anchors[page or name])

    def test_links_stay_in_the_documentation(self) -> None:
        """Every link and picture without a web address is a file of the documentation folder."""
        folder = (repository() / "docs").resolve()
        for name, text in pages().items():
            for target in re.findall(r"\]\((?!https?:|mailto:|#)([^)#\s]+)", text):
                with self.subTest(page=name, link=target):
                    found = (folder / target).resolve()
                    self.assertTrue(found.is_relative_to(folder) and found.is_file())
