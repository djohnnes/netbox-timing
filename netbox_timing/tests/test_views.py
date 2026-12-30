"""The pages of the plugin: lists, details, forms, bulk edit and bulk delete, the menu, the paths and the actions."""

import json
import re
from typing import Any
from unittest import mock

from dcim.models import Device
from django.db import connection
from django.test.html import Element, parse_html
from django.test.utils import CaptureQueriesContext
from django.urls import resolve, reverse
from extras.models import JournalEntry, Tag
from netbox.registry import registry
from tenancy.models import Tenant
from users.models import Owner
from utilities.testing import post_data

from netbox_timing.actions import ActionFailure, ActionRefused
from netbox_timing.analysis.drift import DriftClock, DriftEntry, DriftNotJudged, DriftResult
from netbox_timing.analysis.failure import FailureEntry, FailureResult
from netbox_timing.choices import (
    ClockStatusChoices,
    PrimaryReferenceChoices,
    ProfileChoices,
    QualityLevelChoices,
    RoleChoices,
    SynceOptionChoices,
)
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.tests.pages import PageTestCase, attributes, cards, table_rows, text_of, without_token

HTML_NAME = "<b>Bold</b>"


class ModelPages(PageTestCase):
    """What the page tests of the four models share; a model names its class, its path and its menu entry."""

    model: Any
    path: str
    entry: str

    def setUp(self) -> None:
        """Let the user do everything."""
        super().setUp()
        self.allow_all()

    @property
    def name(self) -> str:
        """Return the model name as permissions and routes spell it."""
        return self.model._meta.model_name

    def url(self, action: str = "", row: Any = None) -> str:
        """Return the address of a page of the model, or of one of its rows."""
        suffix = f"_{action}" if action else ""
        return reverse(f"plugins:netbox_timing:{self.name}{suffix}", args=[row.pk] if row else None)

    def assert_values(self, row: Any, values: dict[str, Any]) -> None:
        """Assert that the stored row has these values."""
        row = self.model.objects.get(pk=row.pk)
        self.assertEqual({name: getattr(row, name) for name in values}, values)

    # --- What each view test asserts; the classes below give the rows and the values ---

    def check_list(self, shown: Any, other: Any, query: str) -> None:
        """Assert that the list links every row, names every action, offers the import file, and filters."""
        response = self.page(self.url("list"))
        for row in (shown, other):
            self.assertContains(response, f'href="{row.get_absolute_url()}"')
        for action in ("add", "bulk_import", "bulk_edit", "bulk_delete"):
            self.assertContains(response, self.url(action))
        self.assertNotContains(response, "bulk_rename")
        columns = {name for name, _label in response.context["table"].available_columns}
        columns |= {name for name, _label in response.context["table"].selected_columns}
        self.assertLessEqual(self.field_names() | {"tags"}, columns)
        response = self.page(f"{self.url('list')}?{query}")
        self.assertContains(response, f'href="{shown.get_absolute_url()}"')
        self.assertNotContains(response, f'href="{other.get_absolute_url()}"')
        self.assertContains(response, f'href="?{query}&amp;export=import"')

    def field_names(self) -> set[str]:
        """Return the names of all fields that a user can fill in, without the tags."""
        skipped = {"id", "created", "last_updated", "custom_field_data"}
        return {field.name for field in self.model._meta.concrete_fields} - skipped

    def check_detail(self, row: Any, shown: dict[str, tuple[str, str]]) -> Any:
        """Assert that the page shows every field; ``shown`` names label and text for all but the common ones."""
        self.assertEqual(self.field_names() - {"comments", "owner"}, set(shown))
        response = self.page(row.get_absolute_url())
        found = attributes(response)
        expected = dict(shown.values())
        self.assertEqual({label: found.get(label) for label in expected}, expected)
        return response

    def check_comments_owner_and_tags(self, row: Any) -> None:
        """Assert that the detail page shows the comments, the owner and the tags."""
        row.owner = Owner.objects.create(name="Core team")
        row.comments = "Some **strong** remark"
        row.save()
        row.tags.add(Tag.objects.create(name="Backbone", slug="backbone"))
        response = self.page(row.get_absolute_url())
        self.assertContains(response, "Some <strong>strong</strong> remark")
        self.assertContains(response, "Core team")
        self.assertContains(response, "Backbone")

    def check_add(self, data: dict[str, Any], missing: str) -> None:
        """Assert that the add page stores the row it gets, and nothing when a required field is missing."""
        self.page(self.url("add"))
        before = self.model.objects.count()
        sent = post_data(data)
        response = self.send(self.url("add"), {**sent, missing: ""})
        self.assertEqual(list(response.context["form"].errors), [missing])
        self.assertEqual(self.model.objects.count(), before)
        response = self.send(self.url("add"), sent, 302)
        self.assertEqual(self.model.objects.count(), before + 1)
        row = self.model.objects.latest("pk")
        self.assertEqual(response.url, row.get_absolute_url())
        self.assert_values(row, data)

    def check_edit(self, row: Any, data: dict[str, Any], changed: dict[str, Any], refused: dict[str, Any]) -> None:
        """Assert that the edit page shows and stores values, and refuses values that break a rule."""
        response = self.page(self.url("edit", row))
        self.assertEqual(response.context["form"].instance, row)
        sent = post_data(data)
        response = self.send(self.url("edit", row), {**sent, **post_data(refused)})
        self.assertTrue(response.context["form"].errors)
        self.assert_values(row, data)
        self.send(self.url("edit", row), {**sent, **post_data(changed)}, 302)
        self.assert_values(row, {**data, **changed})

    def check_delete(self, free: Any, protected: Any = None) -> None:
        """Assert that the delete page deletes a free row and keeps one that others need."""
        self.page(self.url("delete", free))
        self.assertTrue(self.model.objects.filter(pk=free.pk).exists())
        self.send(self.url("delete", free), {"confirm": True}, 302)
        self.assertFalse(self.model.objects.filter(pk=free.pk).exists())
        if protected is not None:
            self.client.post(self.url("delete", protected), {"confirm": True})
            self.assertTrue(self.model.objects.filter(pk=protected.pk).exists())

    def check_changelog(self, row: Any, data: dict[str, Any]) -> None:
        """Assert that the change log page is linked and lists a change made on the edit page."""
        url = self.url("changelog", row)
        self.assertContains(self.page(row.get_absolute_url()), f'href="{url}"')
        self.assertEqual(len(self.page(url).context["table"].rows), 0)
        self.send(self.url("edit", row), post_data(data), 302)
        rows = self.page(url).context["table"].rows
        self.assertEqual([entry.record.action for entry in rows], ["update"])
        self.assertEqual(rows[0].record.changed_object_id, row.pk)

    def check_journal(self, row: Any) -> None:
        """Assert that the journal page is linked from the detail page and shows the entries of the row."""
        self.assertContains(self.page(row.get_absolute_url()), f'href="{self.url("journal", row)}"')
        JournalEntry.objects.create(assigned_object=row, created_by=self.user, comments="Replaced the antenna")
        self.assertContains(self.page(self.url("journal", row)), "Replaced the antenna")

    def check_menu(self) -> None:
        """Assert that the menu leads to the list with its two buttons, for a user who may use them."""
        self.user.is_superuser = False
        self.user.save()
        link, add, load = self.url("list"), self.url("add"), self.url("bulk_import")
        page = self.page(reverse("home")).content.decode()
        self.assertNotIn(f'href="{link}"', page)
        self.allow(f"view_{self.name}")
        page = self.page(reverse("home")).content.decode()
        self.assertRegex(page, rf'<a href="{link}"[^>]*>\s*{self.entry}\s*</a>')
        self.assertNotIn(f'href="{add}"', page)
        self.allow(f"add_{self.name}")
        page = self.page(reverse("home")).content.decode()
        self.assertIn(f'href="{add}"', page)
        self.assertIn(f'href="{load}"', page)


class TimingDomainViewTest(ModelPages):
    """The pages of a domain."""

    model = TimingDomain
    path = "domains"
    entry = "Timing domains"

    def data(self, **fields: Any) -> dict[str, Any]:
        """Return values for every field of a domain that the rules accept."""
        return {
            "name": "Metro",
            **self.domain_fields(),
            "tenant": Tenant.objects.get_or_create(name="Carrier", slug="carrier")[0],
            "network_limit_ns": 1100,
            "dynamic_allowance_ns": 200,
            "synce_option": SynceOptionChoices.OPTION_1,
            "description": "Ring north",
            "comments": "Built in spring",
            **fields,
        }

    def test_list(self) -> None:
        """The list shows the domains and offers every action."""
        self.check_list(self.make_domain("Metro"), self.make_domain("Access"), "q=Metro")

    def test_detail_shows_every_field(self) -> None:
        """The detail page shows every field with its label, and limits with their unit."""
        domain = self.store(TimingDomain(**self.data()))
        self.check_detail(
            domain,
            {
                "name": ("Name", "Metro"),
                "tenant": ("Tenant", "Carrier"),
                "profile": ("Profile", domain.get_profile_display()),
                "domain_number": ("Domain number", "24"),
                "transport": ("Transport", domain.get_transport_display()),
                "delay_mechanism": ("Delay mechanism", domain.get_delay_mechanism_display()),
                "network_limit_ns": ("Network limit", "1100 ns"),
                "dynamic_allowance_ns": ("Dynamic allowance", "200 ns"),
                "synce_option": ("SyncE option", domain.get_synce_option_display()),
                "description": ("Description", "Ring north"),
            },
        )
        self.check_comments_owner_and_tags(domain)

    def test_detail_hides_tenant(self) -> None:
        """A tenant the user may not view is not named."""
        domain = self.store(TimingDomain(**self.data()))
        self.user.is_superuser = False
        self.user.save()
        self.allow("view_timingdomain")
        response = self.page(domain.get_absolute_url())
        self.assertEqual(attributes(response)["Tenant"], "Not visible to you")
        self.assertNotContains(response, "Carrier")

    def test_detail_lists_warnings(self) -> None:
        """The detail page of a domain shows its warnings, or a sentence when there are none."""
        domain = self.make_domain("Metro")
        self.assertContains(self.page(domain.get_absolute_url()), "There are no warnings.")
        self.make_chain(domain)
        rows = table_rows(cards(self.page(domain.get_absolute_url()))["Warnings"])
        self.assertEqual([row[0] for row in rows].count("SyncE missing"), 3)
        self.assertTrue(rows[0][1].startswith("BC1 rank 1: SyncE is not enabled on BC1 up, GM down"), rows[0])
        self.assertNotIn("(Metro)", " ".join(cell for row in rows for cell in row))

    def test_names_are_escaped(self) -> None:
        """A name with markup is shown as text on every page of the domain."""
        domain = self.make_domain(HTML_NAME)
        plan = self.make_chain(domain, active=True)
        self.make_clock(domain, "<i>Planned</i>", RoleChoices.T_BC)
        pages = [domain.get_absolute_url(), plan.gm.get_absolute_url(), plan.sources[2, 1].get_absolute_url()]
        pages += [self.url(action, domain) for action in ("tree", "activate", "failure", "drift")]
        pages.append(reverse("plugins:netbox_timing:timingsource_make_primary", args=[plan.sources[2, 1].pk]))
        pages.append(reverse("dcim:device_timing", args=[plan.gm.device_id]))
        for page in pages:
            with self.subTest(page=page):
                html = self.page(page).content.decode()
                self.assertIn("&lt;b&gt;Bold&lt;/b&gt;", html)
                self.assertNotIn(HTML_NAME, html)
                self.assertNotIn("<i>Planned</i>", html)

    def test_add(self) -> None:
        """A domain is added with all its fields."""
        self.check_add(self.data(), "name")

    def test_edit(self) -> None:
        """A domain is changed; a domain number outside the profile is refused."""
        data = self.data()
        domain = self.store(TimingDomain(**data))
        self.check_edit(domain, data, {"name": "Metro 2", "domain_number": 43, "tenant": None}, {"domain_number": 44})

    def test_delete(self) -> None:
        """A domain without clocks is deleted; one with clocks is kept."""
        used = self.make_domain("Used")
        self.make_clock(used, "GM", RoleChoices.T_GM)
        self.check_delete(self.make_domain("Free"), used)

    def test_changelog(self) -> None:
        """The change log page of a domain lists its changes."""
        data = self.data()
        self.check_changelog(self.store(TimingDomain(**data)), {**data, "description": "Changed"})

    def test_menu(self) -> None:
        """The menu has an entry for the domains."""
        self.check_menu()

    def test_journal(self) -> None:
        """The journal page of a domain is reachable."""
        self.check_journal(self.make_domain())


class ClockNodeViewTest(ModelPages):
    """The pages of a clock."""

    model = ClockNode
    path = "clocks"
    entry = "Clocks"

    def data(self, **fields: Any) -> dict[str, Any]:
        """Return values for every field of a grandmaster that the rules accept."""
        return {
            "device": Device.objects.filter(name="GM").first() or self.make_device("GM"),
            "domain": TimingDomain.objects.filter(name="Metro").first() or self.make_domain("Metro"),
            "status": ClockStatusChoices.PLANNED,
            "role": RoleChoices.T_GM,
            "slave_only": False,
            "primary_reference": PrimaryReferenceChoices.PRTC_A,
            "clock_class": 6,
            "clock_accuracy": 0x21,
            "offset_scaled_log_variance": 0x4E5D,
            "priority1": 128,
            "priority2": 120,
            "local_priority": 127,
            "performance_class": None,
            "holdover_spec": "72 h",
            "description": "Roof antenna",
            "comments": "Second floor",
            **fields,
        }

    def test_list(self) -> None:
        """The list shows the clocks and offers every action."""
        domain = self.make_domain("Metro")
        shown = self.make_clock(domain, "BC", RoleChoices.T_BC)
        self.check_list(shown, self.make_clock(domain, "GM", RoleChoices.T_GM), "role=t-bc")

    def test_detail_shows_every_field(self) -> None:
        """The detail page shows every field with its label."""
        clock = self.store(ClockNode(**self.data()))
        # Shown as stored; the combination itself is not the subject here.
        ClockNode.objects.filter(pk=clock.pk).update(slave_only=True, performance_class="B")
        clock.refresh_from_db()
        self.check_detail(
            clock,
            {
                "device": ("Device", "GM"),
                "domain": ("Domain", "Metro"),
                "status": ("Status", "Planned"),
                "role": ("Role", "T-GM"),
                "slave_only": ("Slave only", "Yes"),
                "primary_reference": ("Primary reference", "PRTC-A"),
                "clock_class": ("Clock class", "6"),
                "clock_accuracy": ("Clock accuracy", "0x21"),
                "offset_scaled_log_variance": ("Offset scaled log variance", "0x4E5D"),
                "priority1": ("Priority 1", "128"),
                "priority2": ("Priority 2", "120"),
                "local_priority": ("Local priority", "127"),
                "performance_class": ("Performance class", clock.get_performance_class_display()),
                "holdover_spec": ("Holdover specification", "72 h"),
                "description": ("Description", "Roof antenna"),
            },
        )
        ClockNode.objects.filter(pk=clock.pk).update(slave_only=False, performance_class=None)
        clock.refresh_from_db()
        found = attributes(self.page(clock.get_absolute_url()))
        self.assertEqual((found["Slave only"], found["Performance class"]), ("No", "—"))
        self.check_comments_owner_and_tags(clock)

    def test_table_and_detail_show_hex(self) -> None:
        """Clock accuracy and offset scaled log variance are shown in hexadecimal, an empty value as a dash."""
        clock = self.store(ClockNode(**self.data()))
        found = attributes(self.page(clock.get_absolute_url()))
        self.assertEqual((found["Clock accuracy"], found["Offset scaled log variance"]), ("0x21", "0x4E5D"))
        table = self.page(self.url("list")).context["table"]
        row = table.rows[0]
        self.assertEqual(text_of(str(row.get_cell("clock_accuracy"))), "0x21")
        self.assertEqual(text_of(str(row.get_cell("offset_scaled_log_variance"))), "0x4E5D")
        ClockNode.objects.filter(pk=clock.pk).update(clock_accuracy=None, offset_scaled_log_variance=None)
        found = attributes(self.page(clock.get_absolute_url()))
        self.assertEqual((found["Clock accuracy"], found["Offset scaled log variance"]), ("—", "—"))

    def test_add(self) -> None:
        """A clock is added with all its fields."""
        self.check_add(self.data(), "device")

    def test_edit(self) -> None:
        """A clock is changed; a role the profile does not know is refused."""
        data = self.data()
        clock = self.store(ClockNode(**data))
        self.check_edit(clock, data, {"priority2": 1, "description": "Moved"}, {"role": RoleChoices.GRANDMASTER})

    def test_delete(self) -> None:
        """A clock is deleted; one that an active clock follows is kept."""
        plan = self.make_chain(self.make_domain("Metro"), active=True)
        self.check_delete(plan.clocks[3], plan.clocks[1])

    def test_changelog(self) -> None:
        """The change log page of a clock lists its changes."""
        data = self.data()
        self.check_changelog(self.store(ClockNode(**data)), {**data, "description": "Changed"})

    def test_menu(self) -> None:
        """The menu has an entry for the clocks."""
        self.check_menu()

    def test_journal(self) -> None:
        """The journal page of a clock is reachable."""
        self.check_journal(self.make_clock(self.make_domain(), "BC", RoleChoices.T_BC))


class TimingPortViewTest(ModelPages):
    """The pages of a port."""

    model = TimingPort
    path = "ports"
    entry = "Ports"

    def make_boundary_clock(self) -> ClockNode:
        """Create a boundary clock in a domain with a SyncE option."""
        domain = self.make_domain("Metro", synce_option=SynceOptionChoices.OPTION_1)
        return self.make_clock(domain, "BC", RoleChoices.T_BC)

    def data(self, clock: ClockNode, **fields: Any) -> dict[str, Any]:
        """Return values for the fields of a port that the rules accept."""
        return {
            "clock": clock,
            "interface": self.make_interface(clock.device, "eth1"),
            "master_only": True,
            "local_priority": 100,
            "log_announce_interval": -3,
            "log_sync_interval": -4,
            "log_min_delay_req_interval": -4,
            "delay_asymmetry_ns": -5,
            "synce_enabled": True,
            "synce_ql_out": QualityLevelChoices.PRC,
            "synce_ql_in_expected": QualityLevelChoices.PRC,
            **fields,
        }

    def test_list(self) -> None:
        """The list shows the ports and offers every action."""
        clock = self.make_boundary_clock()
        shown = self.make_port(clock, "eth1", master_only=True)
        self.check_list(shown, self.make_port(clock, "eth2"), "master_only=true")

    def test_detail_shows_every_field(self) -> None:
        """The detail page shows every field with its label, and the asymmetry with its unit."""
        clock = self.make_boundary_clock()
        port = self.store(TimingPort(**self.data(clock)))
        address = self.make_address(port.interface, "192.0.2.1/31")
        multicast = TimingPort._meta.get_field("multicast_address").choices[0][0]
        # Shown as stored; the combination itself is not the subject here.
        TimingPort.objects.filter(pk=port.pk).update(
            ip_address=address, multicast_address=multicast, log_min_pdelay_req_interval=1
        )
        port.refresh_from_db()
        self.check_detail(
            port,
            {
                "clock": ("Clock", "BC (Metro)"),
                "interface": ("Interface", "eth1"),
                "master_only": ("Master only", "Yes"),
                "local_priority": ("Local priority", "100"),
                "ip_address": ("IP address", "192.0.2.1/31"),
                "multicast_address": ("Multicast address", port.get_multicast_address_display()),
                "log_announce_interval": ("Announce", "-3 (8 per second)"),
                "log_sync_interval": ("Sync", "-4 (16 per second)"),
                "log_min_delay_req_interval": ("Minimum delay request", "-4 (at most 16 per second)"),
                "log_min_pdelay_req_interval": ("Minimum peer delay request", "1 (at most one every 2 s)"),
                "delay_asymmetry_ns": ("Delay asymmetry", "-5 ns"),
                "synce_enabled": ("SyncE enabled", "Yes"),
                "synce_ql_out": ("Quality level sent", port.get_synce_ql_out_display()),
                "synce_ql_in_expected": ("Quality level expected", port.get_synce_ql_in_expected_display()),
            },
        )
        port.tags.add(Tag.objects.create(name="Backbone", slug="backbone"))
        self.assertContains(self.page(port.get_absolute_url()), "Backbone")

    def test_intervals_are_explained(self) -> None:
        """Beside the logarithm stands how often a message is sent, as long as that helps anybody."""
        port = self.make_port(self.make_boundary_clock())
        for value, shown in (
            (None, "—"),
            (-7, "-7 (128 per second)"),
            (-1, "-1 (2 per second)"),
            (0, "0 (1 per second)"),
            (3, "3 (every 8 s)"),
            (16, "16 (every 65536 s)"),
            (17, "17"),
            (-128, "-128"),
        ):
            with self.subTest(value=value):
                TimingPort.objects.filter(pk=port.pk).update(log_sync_interval=value)
                self.assertEqual(attributes(self.page(port.get_absolute_url()))["Sync"], shown)

    def test_minimum_intervals_are_explained(self) -> None:
        """A minimum interval is explained as the highest rate that is allowed."""
        port = self.make_port(self.make_boundary_clock())
        for value, shown in (
            (None, "—"),
            (-4, "-4 (at most 16 per second)"),
            (0, "0 (at most 1 per second)"),
            (3, "3 (at most one every 8 s)"),
            (17, "17"),
        ):
            with self.subTest(value=value):
                TimingPort.objects.filter(pk=port.pk).update(
                    log_min_delay_req_interval=value, log_min_pdelay_req_interval=value
                )
                found = attributes(self.page(port.get_absolute_url()))
                self.assertEqual(found["Minimum delay request"], shown)
                self.assertEqual(found["Minimum peer delay request"], shown)

    def test_detail_shows_zero(self) -> None:
        """An asymmetry of zero is shown as 0 ns and differs from an empty one."""
        port = self.make_port(self.make_boundary_clock(), delay_asymmetry_ns=0)
        self.assertEqual(attributes(self.page(port.get_absolute_url()))["Delay asymmetry"], "0 ns")
        port.delay_asymmetry_ns = None
        self.store(port)
        self.assertEqual(attributes(self.page(port.get_absolute_url()))["Delay asymmetry"], "—")

    def test_add(self) -> None:
        """A port is added with its fields."""
        self.check_add(self.data(self.make_boundary_clock()), "interface")

    def test_edit(self) -> None:
        """A port is changed; a master-only port that is a source port, or a second clock, is refused."""
        clock = self.make_boundary_clock()
        data = self.data(clock)
        port = self.store(TimingPort(**data))
        elsewhere = self.make_interface(self.make_device("Elsewhere"), "eth1")
        self.check_edit(port, data, {"local_priority": 1, "synce_ql_out": None}, {"interface": elsewhere})

    def test_delete(self) -> None:
        """A port is deleted; one that an active clock receives from is kept."""
        plan = self.make_chain(self.make_domain("Metro"), active=True)
        self.check_delete(self.make_port(plan.gm, "spare"), plan.sources[2, 1].upstream)

    def test_changelog(self) -> None:
        """The change log page of a port lists its changes."""
        data = self.data(self.make_boundary_clock())
        self.check_changelog(self.store(TimingPort(**data)), {**data, "delay_asymmetry_ns": 7})

    def test_menu(self) -> None:
        """The menu has an entry for the ports."""
        self.check_menu()

    def test_journal(self) -> None:
        """The journal page of a port is reachable."""
        self.check_journal(self.make_port(self.make_boundary_clock()))


class TimingSourceViewTest(ModelPages):
    """The pages of a source."""

    model = TimingSource
    path = "sources"
    entry = "Sources"

    def test_list(self) -> None:
        """The list shows the sources and offers every action."""
        plan = self.make_ring(self.make_domain("Metro"))
        self.check_list(plan.sources[2, 1], plan.sources[2, 2], "rank=1")

    def test_detail_shows_every_field(self) -> None:
        """The detail page shows every field with its label, and the time error with its unit."""
        source = self.make_chain(self.make_domain("Metro")).sources[2, 1]
        self.check_detail(
            source,
            {
                "clock": ("Clock", "BC1 (Metro)"),
                "rank": ("Rank", "1"),
                "port": ("Receiving port", "BC1 (Metro) up"),
                "upstream": ("Upstream port", "GM (Metro) down"),
                "link_time_error_ns": ("Link time error", "10 ns"),
            },
        )
        source.link_time_error_ns = 0
        self.store(source)
        self.assertEqual(attributes(self.page(source.get_absolute_url()))["Link time error"], "0 ns")
        source.tags.add(Tag.objects.create(name="Backbone", slug="backbone"))
        self.assertContains(self.page(source.get_absolute_url()), "Backbone")

    def test_detail_hides_upstream(self) -> None:
        """An upstream port the user may not view is not named."""
        source = self.make_chain(self.make_domain("Metro")).sources[2, 1]
        self.user.is_superuser = False
        self.user.save()
        self.allow("view_timingsource")
        self.grant(self.user, "netbox_timing.view_timingport", {"clock__device__name": "BC1"})
        response = self.page(source.get_absolute_url())
        found = attributes(response)
        self.assertEqual((found["Receiving port"], found["Upstream port"]), ("BC1 (Metro) up", "Not visible to you"))
        self.assertNotContains(response, "GM (Metro)")

    def sources(self) -> tuple[ClockNode, dict[str, Any]]:
        """Return a clock and values for every field of a source of it."""
        domain = self.make_domain("Metro")
        gm = self.make_clock(domain, "GM", RoleChoices.T_GM)
        clock = self.make_clock(domain, "BC", RoleChoices.T_BC)
        port, upstream = self.make_port(clock), self.make_port(gm)
        return clock, {"clock": clock, "rank": 1, "port": port, "upstream": upstream, "link_time_error_ns": 0}

    def test_add(self) -> None:
        """A source is added with all its fields."""
        self.check_add(self.sources()[1], "upstream")

    def test_edit(self) -> None:
        """A source is changed; a clock cannot be its own upstream clock."""
        clock, data = self.sources()
        source = self.store(TimingSource(**data))
        own = self.make_port(clock, "eth2")
        self.check_edit(source, data, {"rank": 3, "link_time_error_ns": None}, {"upstream": own})

    def test_delete(self) -> None:
        """A source of a planned clock is deleted; the only source of an active clock is kept."""
        domain = self.make_domain("Metro")
        plan = self.make_chain(domain, active=True)
        spare = self.make_clock(domain, "Spare", RoleChoices.T_BC)
        free = self.make_source(self.make_port(spare), self.make_port(plan.gm, "spare"))
        self.check_delete(free, plan.sources[4, 1])

    def test_changelog(self) -> None:
        """The change log page of a source lists its changes."""
        data = self.sources()[1]
        self.check_changelog(self.store(TimingSource(**data)), {**data, "rank": 2})

    def test_menu(self) -> None:
        """The menu has an entry for the sources."""
        self.check_menu()

    def test_journal(self) -> None:
        """The journal page of a source is reachable."""
        self.check_journal(self.store(TimingSource(**self.sources()[1])))


class BulkPages(ModelPages):
    """What the tests of the bulk pages share."""

    # What NetBox adds to a bulk edit form; the owner group only narrows the choice of the owner.
    COMMON = frozenset({"owner_group", "pk", "add_tags", "remove_tags", "changelog_message", "background_job"})

    def edit_form(self, rows: list[Any]) -> Any:
        """Return the bulk edit form for some rows."""
        return self.send(self.url("bulk_edit"), {"pk": [row.pk for row in rows]}).context["form"]

    def check_bulk_edit(self, rows: list[Any], untouched: Any, offered: set[str], data: dict[str, Any]) -> None:
        """Assert that the form offers exactly the given fields and changes the chosen rows, and no other."""
        self.assertEqual(set(self.edit_form(rows).fields) - self.COMMON, offered)
        old = {name: getattr(self.model.objects.get(pk=untouched.pk), name) for name in data}
        self.send(self.url("bulk_edit"), {"pk": [row.pk for row in rows], "_apply": "1", **post_data(data)}, 302)
        for row in rows:
            self.assert_values(row, data)
        self.assert_values(untouched, old)

    def check_set_null(self, rows: list[Any], filled: dict[str, Any]) -> None:
        """Every optional field, and no other, can be set to empty; ``filled`` gives a value for each."""
        self.assertEqual(set(self.edit_form(rows).nullable_fields), set(filled))
        self.model.objects.filter(pk__in=[row.pk for row in rows]).update(**filled)
        self.send(
            self.url("bulk_edit"),
            {"pk": [row.pk for row in rows], "_apply": "1", "_nullify": list(filled)},
            302,
        )
        texts = ("holdover_spec", "description", "comments")
        for row in rows:
            self.assert_values(row, {name: "" if name in texts else None for name in filled})

    def check_bulk_delete(self, rows: list[Any], kept: Any) -> None:
        """Assert that the page asks first and then deletes the chosen rows, and no other."""
        chosen = {"pk": [row.pk for row in rows]}
        self.assertHttpStatus(self.client.get(self.url("bulk_delete")), 302)
        self.send(self.url("bulk_delete"), chosen)
        self.assertEqual(self.model.objects.filter(pk__in=chosen["pk"]).count(), len(rows))
        self.send(self.url("bulk_delete"), {**chosen, "confirm": "1", "_confirm": "1"}, 302)
        self.assertFalse(self.model.objects.filter(pk__in=chosen["pk"]).exists())
        self.assertTrue(self.model.objects.filter(pk=kept.pk).exists())

    def delete_all(self, query: str) -> None:
        """Delete all rows that match a filter as the list does: ask with "select all", then confirm."""
        url = f"{self.url('bulk_delete')}?{query}"
        asked = self.send(url, {"_all": "on"})
        chosen = [str(pk) for pk in asked.context["form"].initial["pk"]]
        for pk in chosen:
            self.assertContains(asked, f'<input type="hidden" name="pk" value="{pk}"')
        self.send(url, {"pk": chosen, "confirm": "1", "_confirm": ""}, 302)


class TimingDomainBulkTest(BulkPages):
    """Bulk edit and bulk delete of domains."""

    model = TimingDomain
    OFFERED = {
        "tenant",
        "profile",
        "transport",
        "delay_mechanism",
        "domain_number",
        "network_limit_ns",
        "dynamic_allowance_ns",
        "synce_option",
        "description",
        "comments",
        "owner",
    }

    def test_bulk_edit(self) -> None:
        """All offered fields of several domains are changed at once."""
        rows = [self.make_domain("One"), self.make_domain("Two")]
        data = {
            **self.domain_fields(ProfileChoices.G8275_2),
            "tenant": Tenant.objects.create(name="Carrier", slug="carrier"),
            "synce_option": SynceOptionChoices.OPTION_2,
            "description": "Changed",
            "comments": "Together",
            "owner": Owner.objects.create(name="Core team"),
        }
        self.check_bulk_edit(rows, self.make_domain("Three"), self.OFFERED, data)
        # Only this profile has a time-error budget.
        limits = {"network_limit_ns": 1500, "dynamic_allowance_ns": 250}
        self.assertEqual({*data, *limits}, self.OFFERED)
        rows = [self.make_domain("Four"), self.make_domain("Five")]
        self.check_bulk_edit(rows, TimingDomain.objects.get(name="Three"), self.OFFERED, limits)

    def test_bulk_set_null(self) -> None:
        """The optional fields of domains can be set to empty."""
        self.check_set_null(
            [self.make_domain("One"), self.make_domain("Two")],
            {
                "tenant": Tenant.objects.create(name="Carrier", slug="carrier"),
                "network_limit_ns": 1500,
                "dynamic_allowance_ns": 250,
                "synce_option": SynceOptionChoices.OPTION_2,
                "description": "Text",
                "comments": "Text",
                "owner": Owner.objects.create(name="Core team"),
            },
        )

    def test_bulk_delete(self) -> None:
        """Several domains are deleted at once."""
        self.check_bulk_delete([self.make_domain("One"), self.make_domain("Two")], self.make_domain("Three"))


class ClockNodeBulkTest(BulkPages):
    """Bulk edit and bulk delete of clocks."""

    model = ClockNode
    OFFERED = {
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
    }

    def test_bulk_edit(self) -> None:
        """The offered fields of several clocks are changed at once."""
        domain = self.make_domain("Metro")
        rows = [self.make_clock(domain, name, RoleChoices.T_BC) for name in ("One", "Two")]
        data = {
            "status": ClockStatusChoices.DECOMMISSIONING,
            "role": RoleChoices.T_GM,
            "primary_reference": PrimaryReferenceChoices.PRTC_A,
            "clock_class": 6,
            "clock_accuracy": 0x21,
            "offset_scaled_log_variance": 0x4E5D,
            "priority1": 128,
            "priority2": 7,
            "local_priority": 9,
            "holdover_spec": "72 h",
            "description": "Changed",
            "comments": "Together",
            "owner": Owner.objects.create(name="Core team"),
        }
        self.check_bulk_edit(rows, self.make_clock(domain, "Three", RoleChoices.T_BC), self.OFFERED, data)
        boundary = {"performance_class": "C"}
        rows = [self.make_clock(domain, name, RoleChoices.T_BC) for name in ("Four", "Five")]
        self.check_bulk_edit(rows, ClockNode.objects.get(device__name="Three"), self.OFFERED, boundary)
        general = self.make_domain("General", ProfileChoices.IEEE1588_HA)
        slaves = [self.make_clock(general, name, RoleChoices.ORDINARY) for name in ("Six", "Seven")]
        self.check_bulk_edit(slaves, rows[0], self.OFFERED, {"slave_only": True})

    def test_bulk_set_null(self) -> None:
        """The optional fields of clocks can be set to empty."""
        domain = self.make_domain("Plan", ProfileChoices.IEEE1588_HA)
        self.check_set_null(
            [self.make_clock(domain, name, RoleChoices.BOUNDARY) for name in ("One", "Two")],
            {
                "primary_reference": PrimaryReferenceChoices.GNSS,
                "clock_class": 6,
                "clock_accuracy": 0x21,
                "offset_scaled_log_variance": 0x4E5D,
                "priority1": 1,
                "priority2": 2,
                "local_priority": 3,
                "performance_class": "B",
                "holdover_spec": "72 h",
                "description": "Text",
                "comments": "Text",
                "owner": Owner.objects.create(name="Core team"),
            },
        )

    def test_bulk_delete(self) -> None:
        """Several clocks are deleted at once."""
        domain = self.make_domain("Metro")
        rows = [self.make_clock(domain, name, RoleChoices.T_BC) for name in ("One", "Two", "Three")]
        self.check_bulk_delete(rows[:2], rows[2])

    def test_bulk_delete_all_matching(self) -> None:
        """All clocks of an active chain that match a filter are deleted, whatever the order of their names."""
        for names in (("A", "B", "C", "D"), ("Z", "Y", "X", "W")):
            with self.subTest(names=names):
                domain = self.make_domain(f"Plan {names[0]}")
                self.make_chain(domain, names, active=True)
                other = self.make_clock(self.make_domain(f"Other {names[0]}"), names[0] * 2, RoleChoices.T_GM)
                self.delete_all(f"domain_id={domain.pk}")
                self.assertFalse(domain.clocks.exists())
                self.assertTrue(ClockNode.objects.filter(pk=other.pk).exists())


class TimingPortBulkTest(BulkPages):
    """Bulk edit and bulk delete of ports."""

    model = TimingPort
    OFFERED = {
        "master_only",
        "local_priority",
        "multicast_address",
        "log_announce_interval",
        "log_sync_interval",
        "log_min_delay_req_interval",
        "log_min_pdelay_req_interval",
        "delay_asymmetry_ns",
        "synce_enabled",
        "synce_ql_out",
        "synce_ql_in_expected",
    }

    def test_bulk_edit(self) -> None:
        """The offered fields of several ports are changed at once."""
        domain = self.make_domain("Metro", synce_option=SynceOptionChoices.OPTION_1)
        clock = self.make_clock(domain, "BC", RoleChoices.T_BC)
        rows = [self.make_port(clock, name) for name in ("eth1", "eth2")]
        data = {
            "master_only": True,
            "local_priority": 100,
            "multicast_address": TimingPort._meta.get_field("multicast_address").choices[0][0],
            "delay_asymmetry_ns": -5,
            "synce_enabled": True,
            "synce_ql_out": QualityLevelChoices.PRC,
            "synce_ql_in_expected": QualityLevelChoices.PRC,
        }
        self.check_bulk_edit(rows, self.make_port(clock, "eth3"), self.OFFERED, data)
        plain = self.make_clock(self.make_domain("Plan", ProfileChoices.IEEE1588_HA), "Plain", RoleChoices.BOUNDARY)
        rows = [self.make_port(plain, name) for name in ("eth1", "eth2")]
        intervals = {"log_announce_interval": 0, "log_sync_interval": -1, "log_min_delay_req_interval": 1}
        self.check_bulk_edit(rows, self.make_port(plain, "eth3"), self.OFFERED, intervals)

    def test_bulk_set_null(self) -> None:
        """The optional fields of ports can be set to empty."""
        clock = self.make_clock(self.make_domain("Plan", ProfileChoices.IEEE1588_HA), "BC", RoleChoices.BOUNDARY)
        self.check_set_null(
            [self.make_port(clock, name) for name in ("eth1", "eth2")],
            {
                "local_priority": 5,
                "multicast_address": TimingPort._meta.get_field("multicast_address").choices[0][0],
                "log_announce_interval": 1,
                "log_sync_interval": 1,
                "log_min_delay_req_interval": 1,
                "log_min_pdelay_req_interval": 1,
                "delay_asymmetry_ns": 1,
                "synce_ql_out": QualityLevelChoices.PRC,
                "synce_ql_in_expected": QualityLevelChoices.PRC,
            },
        )

    def test_bulk_delete(self) -> None:
        """Several ports are deleted at once."""
        clock = self.make_clock(self.make_domain("Metro"), "BC", RoleChoices.T_BC)
        rows = [self.make_port(clock, name) for name in ("eth1", "eth2", "eth3")]
        self.check_bulk_delete(rows[:2], rows[2])

    def test_bulk_delete_all_matching(self) -> None:
        """All ports of a planned chain are deleted together with its sources, whatever the order of their names."""
        domain = self.make_domain("Metro")
        self.make_chain(domain, ("Z", "B", "Y", "A"))
        other = self.make_port(self.make_clock(self.make_domain("Other"), "BC", RoleChoices.T_BC))
        self.delete_all(f"domain_id={domain.pk}")
        self.assertEqual(list(TimingPort.objects.all()), [other])
        self.assertFalse(TimingSource.objects.exists())


class TimingSourceBulkTest(BulkPages):
    """Bulk edit and bulk delete of sources."""

    model = TimingSource
    OFFERED = {"rank", "link_time_error_ns"}

    def test_bulk_edit(self) -> None:
        """Rank and time error of several sources are changed at once."""
        plan = self.make_chain(self.make_domain("Metro"))
        rows = [plan.sources[2, 1], plan.sources[3, 1]]
        self.check_bulk_edit(rows, plan.sources[4, 1], self.OFFERED, {"rank": 4, "link_time_error_ns": 0})

    def test_bulk_set_null(self) -> None:
        """The time error of sources can be set to empty."""
        plan = self.make_chain(self.make_domain("Metro"))
        self.check_set_null([plan.sources[2, 1], plan.sources[3, 1]], {"link_time_error_ns": 7})

    def test_bulk_delete(self) -> None:
        """Several sources are deleted at once."""
        plan = self.make_chain(self.make_domain("Metro"))
        self.check_bulk_delete([plan.sources[2, 1], plan.sources[3, 1]], plan.sources[4, 1])


class ImportPageTest(PageTestCase):
    """The page that takes a CSV file."""

    MODELS = ("timingdomain", "clocknode", "timingport", "timingsource")

    def panes(self, url: str) -> list[tuple[str, bool]]:
        """Return the panes that are direct children of the tab content of a page, and whether each is active.

        Asserts that the page has no pane in any other place, because the browser then never hides it.
        """

        def elements(parent: Element) -> list[Element]:
            """Return the elements below an element, itself included."""
            below = [child for child in parent.children if isinstance(child, Element)]
            return [parent, *(found for child in below for found in elements(child))]

        def classes(element: Element) -> list[str]:
            """Return the CSS classes of an element."""
            return (dict(element.attributes).get("class") or "").split()

        found = elements(parse_html(self.page(url).content.decode()))
        (content,) = [element for element in found if "tab-content" in classes(element)]
        direct = [child for child in content.children if isinstance(child, Element) and "tab-pane" in classes(child)]
        self.assertEqual(len(direct), len([element for element in found if "tab-pane" in classes(element)]))
        return [(dict(pane.attributes)["id"], "active" in classes(pane)) for pane in direct]

    def test_tabs_like_netbox(self) -> None:
        """Every import page has the panes of NetBox's own import page of sites, and shows only the first."""
        self.allow_all()
        model = self.panes(reverse("dcim:site_bulk_import"))
        self.assertEqual(model, [("import-form", True), ("upload-form", False), ("datafile-form", False)])
        for name in self.MODELS:
            with self.subTest(model=name):
                self.assertEqual(self.panes(reverse(f"plugins:netbox_timing:{name}_bulk_import")), model)

    def test_column_names_can_break(self) -> None:
        """A name in the table of the columns breaks only after an underscore, and its choices still open."""
        self.allow_all()
        for name in self.MODELS:
            with self.subTest(model=name):
                response = self.page(reverse(f"plugins:netbox_timing:{name}_bulk_import"))
                self.assertTemplateUsed(response, "netbox_timing/bulk_import.html")
                html = response.content.decode()
                cells = re.findall(r'<td class="font-monospace(?: fw-bold)?">\s*(\S+)\s*</td>\s*<td>\s*<', html)
                names = list(response.context["fields"])
                self.assertEqual(cells, [column.replace("_", "_<wbr>") for column in names])
                self.assertNotRegex(html, r'(?:id|data-bs-target|aria-label)="[^"]*<wbr>')
                self.assertNotIn("overflow-wrap", html)
                self.assertNotIn("word-break", html)


class HiddenChoicesTest(PageTestCase):
    """A related row that the user may not view counts as not given on the add and edit pages."""

    def setUp(self) -> None:
        """Create a grandmaster the user may view, and a slave clock on a virtual chassis that is hidden."""
        super().setUp()
        self.allow("add_timingport", "change_timingport", "view_timingport", "add_timingsource", "add_clocknode")
        self.allow("change_timingsource", "view_timingsource")
        self.domain = self.make_domain("Metro")
        self.shown = self.make_clock(self.domain, "Shown", RoleChoices.T_GM)
        one, two = self.make_device("Hidden 1"), self.make_device("Hidden 2")
        self.make_chassis("Chassis", one, two)
        self.hidden = self.make_clock(self.domain, one, RoleChoices.T_TSC)
        self.grant(self.user, "netbox_timing.view_clocknode", {"pk": self.shown.pk})

    def form(self, model: str, query: str = "", row: Any = None, htmx: bool = False) -> Any:
        """Return the form of the add page, or of the edit page of a row, opened with these values."""
        action = "edit" if row else "add"
        url = reverse(f"plugins:netbox_timing:{model}_{action}", args=[row.pk] if row else None)
        headers = {"HX-Request": "true", "HX-Target": "form_fields"} if htmx else {}
        response = self.client.get(f"{url}?{query}", headers=headers)
        self.assertHttpStatus(response, 200)
        return response.context["form"]

    @staticmethod
    def offers(form: Any) -> dict[str, Any]:
        """Return the choice of ``master_only`` and what the lists of related rows are limited to."""
        attrs = {
            name: {key: value for key, value in field.widget.attrs.items() if "param" in key}
            for name, field in form.fields.items()
            if name in ("interface", "ip_address", "port", "upstream")
        }
        return {"master_only": form.initial.get("master_only"), "clock": form.initial.get("clock"), **attrs}

    def test_hidden_clock_in_the_address_of_a_port(self) -> None:
        """A hidden clock gives the same form as no clock and as an unknown one, on opening and on a reload."""
        for htmx in (False, True):
            with self.subTest(htmx=htmx):
                without = self.offers(self.form("timingport", htmx=htmx))
                self.assertEqual(self.offers(self.form("timingport", f"clock={self.hidden.pk}", htmx=htmx)), without)
                self.assertEqual(self.offers(self.form("timingport", "clock=99999999", htmx=htmx)), without)
                self.assertEqual(self.offers(self.form("timingport", "clock=x", htmx=htmx)), without)
                shown = self.offers(self.form("timingport", f"clock={self.shown.pk}", htmx=htmx))
                self.assertIs(shown["master_only"], True)
                self.assertIn(str(self.shown.device_id), str(shown["interface"]))

    def test_visible_after_the_permission(self) -> None:
        """The same address gives the offer for the role once the user may view the clock."""
        self.grant(self.user, "netbox_timing.view_clocknode", {"pk": self.hidden.pk})
        offers = self.offers(self.form("timingport", f"clock={self.hidden.pk}"))
        self.assertIs(offers["master_only"], False)
        for device in self.hidden.device.virtual_chassis.members.all():
            self.assertIn(str(device.pk), str(offers["interface"]))

    def test_hidden_clock_in_the_address_of_a_source(self) -> None:
        """The source form does not tell the domain of a hidden clock."""
        without = self.offers(self.form("timingsource"))
        self.assertEqual(self.offers(self.form("timingsource", f"clock={self.hidden.pk}")), without)
        self.assertNotEqual(self.offers(self.form("timingsource", f"clock={self.shown.pk}")), without)

    def test_every_related_field(self) -> None:
        """Each related field of each form drops the ID of a hidden row and keeps that of a visible one."""
        self.allow("add_timingdomain")
        interface = self.make_interface(self.shown.device, "eth1")
        port = self.make_port(self.shown, interface)
        upstream = self.make_port(self.make_clock(self.domain, "Upstream", RoleChoices.T_BC))
        rows = {
            "clocknode": {"device": self.shown.device, "domain": self.domain},
            "timingport": {
                "clock": self.shown,
                "interface": interface,
                "ip_address": self.make_address(interface, "192.0.2.1/31"),
            },
            "timingsource": {"clock": self.shown, "port": port, "upstream": upstream},
            "timingdomain": {
                "tenant": Tenant.objects.create(name="Carrier", slug="carrier"),
                "owner": Owner.objects.create(name="Core team"),
            },
        }
        self.remove_permissions("netbox_timing.view_timingport", "netbox_timing.view_clocknode")
        for model, fields in rows.items():
            query = "&".join(f"{name}={row.pk}" for name, row in fields.items())
            with self.subTest(model=model):
                initial = self.form(model, query).initial
                self.assertEqual({name: initial.get(name) for name in fields}, dict.fromkeys(fields))
        self.allow_all()
        for model, fields in rows.items():
            query = "&".join(f"{name}={row.pk}" for name, row in fields.items())
            with self.subTest(model=model, visible=True):
                initial = self.form(model, query).initial
                self.assertEqual(
                    {name: initial.get(name) for name in fields}, {name: str(row.pk) for name, row in fields.items()}
                )

    def test_edit_form_of_a_hidden_clock(self) -> None:
        """The edit form of a port or source does not tell what belongs to its hidden clock."""
        port = self.make_port(self.hidden)
        source = self.make_source(port, self.make_port(self.shown))
        form = self.form("timingport", row=port)
        self.assertEqual(form.initial["clock"], "")
        offers = self.offers(form)
        self.assertEqual(offers["interface"], self.offers(self.form("timingport"))["interface"])
        offers = self.offers(self.form("timingsource", row=source))
        self.assertEqual(offers["port"], self.offers(self.form("timingsource"))["port"])
        own = self.form("timingport", row=self.make_port(self.shown, "eth2"))
        self.assertEqual(own.initial["clock"], self.shown.pk)

    def test_hidden_clock_is_refused_when_sent(self) -> None:
        """A sent hidden clock is refused with the words for an unknown one, and the form tells nothing about it."""
        self.allow("dcim.view_interface")
        url = reverse("plugins:netbox_timing:timingport_add")
        interface = self.make_interface(self.hidden.device, "eth1")
        answers = []
        for clock in (self.hidden.pk, 99999999):
            response = self.send(url, {"clock": clock, "interface": interface.pk, "master_only": "False"})
            form = response.context["form"]
            answers.append((form.errors["clock"], self.offers(form)["interface"]))
        self.assertEqual(answers[0], answers[1])
        self.assertFalse(TimingPort.objects.exists())

    def test_hidden_address_is_not_taken_away(self) -> None:
        """An edit that sends a hidden IP address is refused and does not empty the stored one."""
        domain = self.make_domain("Routed", ProfileChoices.G8275_2)
        clock = self.make_clock(domain, "Routed", RoleChoices.T_BC_P)
        self.grant(self.user, "netbox_timing.view_clocknode", {"pk": clock.pk})
        self.allow("dcim.view_interface")
        interface = self.make_interface(clock.device, "eth1")
        address = self.make_address(interface, "192.0.2.1/31")
        port = self.make_port(clock, interface, ip_address=address)
        data = {"clock": clock.pk, "interface": interface.pk, "master_only": "False", "ip_address": address.pk}
        url = reverse("plugins:netbox_timing:timingport_edit", args=[port.pk])
        self.assertEqual(list(self.send(url, data).context["form"].errors), ["ip_address"])
        port.refresh_from_db()
        self.assertEqual(port.ip_address, address)
        self.allow("ipam.view_ipaddress")
        self.send(url, data, 302)


class ActivatePageTest(PageTestCase):
    """The page that sets planned clocks to active."""

    user_permissions = (
        "netbox_timing.view_timingdomain",
        "netbox_timing.view_clocknode",
        "netbox_timing.change_clocknode",
    )

    def setUp(self) -> None:
        """Create a domain with a planned chain."""
        super().setUp()
        self.allow("view_timingport", "view_timingsource")
        self.domain = self.make_domain("Metro")
        self.plan = self.make_chain(self.domain)
        self.url = self.address(self.domain)

    @staticmethod
    def address(domain: TimingDomain) -> str:
        """Return the address of the page for a domain."""
        return reverse("plugins:netbox_timing:timingdomain_activate", args=[domain.pk])

    def statuses(self) -> list[str]:
        """Return the stored statuses of the chain from the grandmaster down."""
        stored = dict(ClockNode.objects.values_list("pk", "status"))
        return [stored[clock.pk] for clock in self.plan.clocks]

    @staticmethod
    def boxes(response: Any) -> dict[str, tuple[bool, bool, str]]:
        """Return for each listed clock whether it is chosen, whether it can be chosen, and its reason."""
        return {
            row["clock"].device.name: (row["chosen"], row["changeable"], row["reason"])
            for row in response.context["rows"]
        }

    def test_button_on_domain_page(self) -> None:
        """The domain page has the button for a user who may change clocks."""
        page = self.page(self.domain.get_absolute_url())
        self.assertRegex(page.content.decode(), rf'<a href="{self.url}" class="btn btn-primary">[^/]*</i> Activate')
        self.remove_permissions("netbox_timing.change_clocknode")
        self.assertNotContains(self.page(self.domain.get_absolute_url()), self.url)
        self.add_permissions("netbox_timing.change_clocknode")
        self.assertNotContains(self.page(self.url), "mdi-check-circle-outline")
        self.remove_permissions("netbox_timing.change_clocknode")
        self.page(self.url, 403)
        self.send(self.url, {"clocks": [self.plan.gm.pk]}, 403)
        self.assertEqual(self.statuses(), ["planned"] * 4)

    def test_button_needs_a_visible_planned_clock(self) -> None:
        """The button is there as long as the domain has a planned clock that the user may view."""
        empty = self.make_domain("Empty")
        self.assertNotContains(self.page(empty.get_absolute_url()), self.address(empty))
        self.activate(*self.plan.clocks[:3])
        self.assertContains(self.page(self.domain.get_absolute_url()), self.url)
        self.remove_permissions("netbox_timing.view_clocknode")
        self.grant(self.user, "netbox_timing.view_clocknode", {"device__name__in": ["GM", "BC1", "BC2"]})
        self.assertNotContains(self.page(self.domain.get_absolute_url()), self.url)
        self.allow("view_clocknode")
        self.activate(self.plan.clocks[3])
        self.assertNotContains(self.page(self.domain.get_absolute_url()), self.url)

    def test_lists_planned_all_chosen(self) -> None:
        """The page lists the planned clocks of the domain, all chosen, and changes nothing by itself."""
        self.make_clock(self.domain, "Leaving", RoleChoices.T_BC, status=ClockStatusChoices.DECOMMISSIONING)
        self.make_clock(self.make_domain("Other"), "Foreign", RoleChoices.T_BC)
        self.activate(self.plan.gm)
        response = self.page(self.url)
        self.assertEqual(self.boxes(response), dict.fromkeys(("BC1", "BC2", "TSC"), (True, True, "")))
        for clock in self.plan.clocks[1:]:
            self.assertInHTML(
                f'<input type="checkbox" class="form-check-input" name="clocks" value="{clock.pk}" '
                f'aria-label="{clock.device}" checked>',
                response.content.decode(),
            )
        self.assertTrue(response.context["all_chosen"])
        self.assertEqual(self.statuses(), ["active", "planned", "planned", "planned"])

    def test_shows_reasons(self) -> None:
        """Each clock that cannot become active stands with its reasons, before and after sending."""
        alone = self.make_clock(self.domain, "Alone", RoleChoices.T_BC)
        response = self.page(self.url)
        boxes = self.boxes(response)
        reason = "An active clock needs a primary reference or a rank 1 source."
        self.assertEqual(boxes["Alone"][2], reason)
        rows = {row[1]: row[2] for row in table_rows(cards(response)["Activate planned clocks"])}
        self.assertEqual(rows, {"GM": "—", "BC1": "—", "BC2": "—", "TSC": "—", "Alone": reason})
        self.assertContains(response, '<tr class="bg-warning-subtle">', count=1)
        self.assertNotContains(response, "table-warning")
        self.assertEqual({name for name, box in boxes.items() if box[2]}, {"Alone"})
        response = self.send(self.url, {"clocks": [clock.pk for clock in (*self.plan.clocks, alone)]})
        self.assertContains(response, "Nothing was changed")
        self.assertEqual(self.boxes(response), boxes)
        self.assertEqual(self.statuses(), ["planned"] * 4)

    def test_take_out_and_submit(self) -> None:
        """Only the chosen clocks become active, and the user is told how many."""
        chosen = self.plan.clocks[:2]
        response = self.send(self.url, {"clocks": [clock.pk for clock in reversed(chosen)]}, 302)
        self.assertEqual(response.url, self.domain.get_absolute_url())
        self.assertEqual(self.messages(response), ["2 clocks are now active."])
        self.assertEqual(self.statuses(), ["active", "active", "planned", "planned"])

    def test_empty_selection_refused_on_page(self) -> None:
        """Sending no clock is refused and changes nothing, also in a domain without planned clocks."""
        for domain in (self.domain, self.make_domain("Empty")):
            with self.subTest(domain=domain.name):
                response = self.send(self.address(domain))
                self.assertContains(response, "Nothing was changed")
                self.assertTrue(response.context["refusal"].detail)
        self.assertEqual(self.statuses(), ["planned"] * 4)

    def test_domain_without_planned_clocks(self) -> None:
        """A domain without planned clocks shows a sentence and no button to send."""
        response = self.page(self.address(self.make_domain("Empty")))
        self.assertContains(response, "This domain has no planned clocks.")
        self.assertNotContains(response, '<button type="submit" class="btn btn-primary">Activate')

    def test_refusal_keeps_the_selection(self) -> None:
        """After a refusal the page shows the reasons, rows that are not listed, and the selection as it was sent."""
        gm, first = self.plan.clocks[:2]
        failures = (
            ActionFailure(first.pk, str(first), "No <u>source</u>"),
            ActionFailure(0, "", "Not a planned clock of this domain"),
        )
        refusal = ActionRefused("Two clocks cannot become active.", failures)
        with mock.patch("netbox_timing.views.domain.activate", side_effect=refusal) as activate:
            response = self.send(self.url, {"clocks": [first.pk, "x1", "9" * 5000]})
        activate.assert_called_once_with(self.domain, self.user, [first.pk, 0, 0])
        boxes = self.boxes(response)
        self.assertEqual(boxes["BC1"], (True, True, "No <u>source</u>"))
        self.assertEqual(boxes[gm.device.name], (False, True, ""))
        self.assertFalse(response.context["all_chosen"])
        self.assertContains(response, "Two clocks cannot become active.")
        self.assertIn("ID 0: Not a planned clock of this domain", text_of(response.content.decode()))
        self.assertNotContains(response, "<u>source</u>")

    def test_hidden_and_unchangeable_clocks(self) -> None:
        """A hidden clock is mentioned and not named; one that may not be changed is listed and cannot be chosen."""
        self.remove_permissions("netbox_timing.view_clocknode", "netbox_timing.change_clocknode")
        self.grant(self.user, "netbox_timing.view_clocknode", {"device__name__in": ["GM", "BC1"]})
        self.grant(self.user, "netbox_timing.change_clocknode", {"device__name": "GM"})
        response = self.page(self.url)
        boxes = self.boxes(response)
        self.assertEqual({name: box[:2] for name, box in boxes.items()}, {"GM": (True, True), "BC1": (False, False)})
        self.assertContains(response, "This domain has planned clocks that you may not view.")
        self.assertContains(response, "You may not change this clock.", count=1)
        for name in ("BC2", "TSC"):
            self.assertNotIn(name, without_token(response))


class MakePrimaryPageTest(PageTestCase):
    """The page that moves a source to rank 1."""

    def setUp(self) -> None:
        """Create a clock with a primary source and a fallback that can take its place."""
        super().setUp()
        self.allow("view_timingdomain", "view_clocknode", "view_timingport", "view_timingsource", "change_timingsource")
        self.plan = self.make_ring(self.make_domain("Metro"))
        self.first, self.second = self.plan.sources[4, 1], self.plan.sources[4, 2]

    @staticmethod
    def address(source: TimingSource) -> str:
        """Return the address of the page for a source."""
        return reverse("plugins:netbox_timing:timingsource_make_primary", args=[source.pk])

    def ranks(self) -> tuple[int, int]:
        """Return the stored ranks of the two sources."""
        ranks = dict(TimingSource.objects.values_list("pk", "rank"))
        return ranks[self.first.pk], ranks[self.second.pk]

    def test_button_on_source_page(self) -> None:
        """A fallback has the button; the primary source, and a user who may not change sources, have none."""
        page = self.page(self.second.get_absolute_url()).content.decode()
        self.assertRegex(page, rf'<a href="{self.address(self.second)}" class="btn btn-primary">[^/]*</i> Make primary')
        self.assertNotContains(self.page(self.first.get_absolute_url()), self.address(self.first))
        self.assertNotContains(self.page(self.address(self.second)), "mdi-arrow-up-bold-circle-outline")
        self.remove_permissions("netbox_timing.change_timingsource")
        self.assertNotContains(self.page(self.second.get_absolute_url()), self.address(self.second))
        self.page(self.address(self.second), 403)
        self.send(self.address(self.second), status=403)
        self.assertEqual(self.ranks(), (1, 2))

    def test_shows_the_change_first(self) -> None:
        """The page shows the ranks before and after the change, and changes nothing by itself."""
        response = self.page(self.address(self.second))
        self.assertEqual(
            table_rows(cards(response)["Make this source primary"]),
            [
                ["C (Metro) rank 1", "B (Metro) east", "1", "2"],
                ["C (Metro) rank 2", "GM (Metro) west", "2", "1"],
            ],
        )
        self.assertEqual(self.ranks(), (1, 2))

    def test_marks_the_source(self) -> None:
        """The row of the source stands out in a colour that the light and the dark theme both have."""
        response = self.page(self.address(self.second))
        self.assertRegex(
            response.content.decode(),
            rf'<tr class="bg-primary-subtle fw-bold">\s*<td><a href="{self.second.get_absolute_url()}">',
        )
        self.assertContains(response, "<tr class=", count=1)
        self.assertNotContains(response, "table-primary")

    def test_loop_is_refused_on_the_page(self) -> None:
        """A fallback whose clock follows this one cannot become primary; the page says so and nothing changes."""
        fallback = self.plan.sources[2, 2]
        response = self.send(self.address(fallback))
        self.assertContains(response, "Nothing was changed")
        self.assertContains(response, "No rank has been changed, because the source cannot be made primary.")
        (failure,) = response.context["refusal"].failures
        self.assertEqual(failure.display, "A (Metro) rank 2")
        self.assertIn(f"{failure.display}: {failure.reason}", text_of(response.content.decode()))
        self.assertIn("loop", failure.reason)
        fallback.refresh_from_db()
        self.assertEqual(fallback.rank, 2)

    def test_submit_makes_primary(self) -> None:
        """Sending the page gives the source rank 1 and moves the former primary source behind it."""
        response = self.send(self.address(self.second), status=302)
        self.assertEqual(response.url, self.second.get_absolute_url())
        self.assertEqual(self.messages(response), ["The source now has rank 1."])
        self.assertEqual(self.ranks(), (2, 1))

    def test_already_primary(self) -> None:
        """Sending the page for a primary source succeeds and changes nothing."""
        response = self.send(self.address(self.first), status=302)
        self.assertEqual(self.messages(response), ["The source already has rank 1; nothing was changed."])
        self.assertEqual(self.ranks(), (1, 2))

    def test_refusal_is_shown(self) -> None:
        """A refusal stands on the page with its rows."""
        refusal = ActionRefused("This would close a loop.", [ActionFailure(1, "A <u>(Metro)</u>", "Loop")])
        with mock.patch("netbox_timing.views.source.make_primary", side_effect=refusal):
            response = self.send(self.address(self.second))
        text = text_of(response.content.decode())
        self.assertIn("Nothing was changed This would close a loop. A <u>(Metro)</u>: Loop", text)
        self.assertNotContains(response, "<u>(Metro)</u>")

    def test_permission_on_the_row(self) -> None:
        """A source the user may view but not change is refused, and a hidden upstream port is not named."""
        self.remove_permissions("netbox_timing.change_timingsource", "netbox_timing.view_timingport")
        self.grant(self.user, "netbox_timing.change_timingsource", {"rank": 2})
        self.grant(self.user, "netbox_timing.view_timingport", {"clock__device__name": "C"})
        self.page(self.address(self.first), 403)
        response = self.page(self.address(self.second))
        rows = table_rows(cards(response)["Make this source primary"])
        self.assertEqual([row[1] for row in rows], ["Not visible to you", "Not visible to you"])
        for name in ("B (Metro)", "GM (Metro)"):
            self.assertNotContains(response, name)


class QuestionPageTest(PageTestCase):
    """How the failure question and the drift check show their answers."""

    def setUp(self) -> None:
        """Create an active ring."""
        super().setUp()
        self.allow("view_timingdomain", "view_clocknode", "view_timingport", "view_timingsource")
        self.domain = self.make_domain("Metro")
        self.plan = self.make_ring(self.domain, active=True)

    def url(self, page: str) -> str:
        """Return the address of a page below the domain."""
        return reverse(f"plugins:netbox_timing:timingdomain_{page}", args=[self.domain.pk])

    def answer(self, result: FailureResult) -> Any:
        """Return the failure page with this answer."""
        with (
            mock.patch("netbox_timing.views.domain.find_failed_clock", return_value=result.clock),
            mock.patch("netbox_timing.views.domain.answer_failure", return_value=result),
        ):
            return self.send(self.url("failure"), {"clock": result.clock.pk})

    def test_failure_groups(self) -> None:
        """Each group lists its clocks with rank and upstream clock; an empty group says so."""
        gm, one, two, three = self.plan.clocks
        result = FailureResult(
            clock=one,
            primary=(FailureEntry(gm, free_running=True), FailureEntry(three, self.plan.sources[4, 1])),
            fallback=(FailureEntry(two, self.plan.sources[3, 2]),),
        )
        response = self.answer(result)
        self.assertContains(response, "If A fails")
        found = cards(response)
        self.assertEqual(
            table_rows(found["Keep their primary source 2"]),
            [
                ["GM Free running", "T-GM", "—", "Own reference PRTC-A"],
                ["C", "T-BC", "1", "B"],
            ],
        )
        self.assertEqual(table_rows(found["Move to a fallback 1"]), [["B", "T-BC", "2", "C"]])
        self.assertIn("No clock goes into holdover.", found["Go into holdover 0"])
        self.assertNotContains(response, "may not view")

    def test_failure_hides_upstream(self) -> None:
        """A hidden upstream clock is not named, and the page says that rows are hidden."""
        self.remove_permissions("netbox_timing.view_clocknode")
        self.grant(self.user, "netbox_timing.view_clocknode", {"device__name__in": ["A", "B"]})
        gm, one, two, three = self.plan.clocks
        response = self.answer(
            FailureResult(
                clock=one, fallback=(FailureEntry(two, self.plan.sources[3, 2], source_hidden=True),), hidden_rows=True
            )
        )
        self.assertEqual(
            table_rows(cards(response)["Move to a fallback 1"]), [["B", "T-BC", "2", "Not visible to you"]]
        )
        self.assertContains(response, "Rows that you may not view took part in this answer.")
        for hidden in (three, gm):
            self.assertNotContains(response, f'{hidden.get_absolute_url()}"')
            self.assertNotRegex(text_of(response.content.decode()), rf"\b{hidden.device}\b")

    def test_drift_groups(self) -> None:
        """Every group of the drift check is shown with its clocks and entries, and names are shown as text."""
        gm, one, two, three = self.plan.clocks
        entry = DriftEntry(1, "A", "west", 24, "slave", "GM", "east")
        strange = DriftEntry(2, "<u>X</u>", "eth0", 24, "master")
        unjudged = DriftEntry(3, "GM", "west", 24, "slave", "<u>Y</u>", "eth1")
        result = DriftResult(
            primary=(DriftClock(one, 1, (entry,)),),
            fallback=(DriftClock(two, 2),),
            not_in_plan=(DriftClock(three),),
            no_entries=(DriftClock(gm),),
            unknown_entries=(strange,),
            not_judged=(DriftNotJudged(unjudged, gm, "Only planned"),),
            ignored=2,
            hidden_rows=True,
        )
        with mock.patch("netbox_timing.views.domain.compare", return_value=result):
            response = self.send(self.url("drift"), {"text": "[]"})
        found = cards(response)
        self.assertEqual(
            table_rows(found["Follow their primary source 1"]),
            [["A", "Entry 1: A west, state slave, parent GM east"]],
        )
        self.assertEqual(table_rows(found["Follow a fallback 1"]), [["B", "2", "—"]])
        self.assertEqual(table_rows(found["Follow a parent that is not in their source plan 1"]), [["C", "—"]])
        self.assertIn("No clock is in this group.", found["Have no port in state slave 0"])
        self.assertEqual(table_rows(found["Have no entries 1"]), [["GM"]])
        self.assertIn("Entry 2: <u>X</u> eth0, state master", text_of(found["Entries not in the plan 1"]))
        self.assertEqual(
            table_rows(found["Entries not judged 1"]),
            [["GM", "Entry 3: GM west, state slave, parent <u>Y</u> eth1", "Only planned"]],
        )
        self.assertContains(response, "2 entries have another domain number and were ignored.")
        self.assertContains(response, "Rows that you may not view took part in this check")
        self.assertContains(
            response,
            "Clocks with a primary reference, grandmasters, transparent clocks and clocks that are planned or being "
            "decommissioned are not expected to report, so they are missing from 'Have no entries'. "
            "Entries for them are listed under 'Entries not judged'.",
            count=1,
        )
        self.assertNotContains(response, "<u>")

    def test_drift_example(self) -> None:
        """The page shows a list with one entry, which the check takes as it is."""
        response = self.page(self.url("drift"))
        self.assertContains(response, "The input is a JSON list.")
        example = re.findall(r"<pre[^>]*>(.*?)</pre>", response.content.decode(), re.S)[0]
        self.assertEqual(json.loads(example)[0]["domain_number"], self.plan.gm.domain.domain_number)
        answer = self.send(self.url("drift"), {"text": example})
        self.assertEqual([found.device for found in answer.context["result"].unknown_entries], ["bc1"])

    def test_drift_needs_one_input(self) -> None:
        """The drift check asks for a file or a text when it gets neither."""
        response = self.send(self.url("drift"))
        self.assertContains(response, "Choose a file or paste a text, one of the two.")
        self.assertNotIn("result", response.context)

    def test_activate_queries_do_not_grow(self) -> None:
        """More planned clocks need no more queries on the page of Activate."""
        self.allow("change_clocknode")
        counts = []
        for size in (2, 8):
            domain = self.make_domain(f"Plan {size}")
            names = tuple(f"Clock {size}-{number}" for number in range(size))
            self.make_chain(domain, names, (RoleChoices.T_GM, *[RoleChoices.T_BC] * (size - 1)))
            url = reverse("plugins:netbox_timing:timingdomain_activate", args=[domain.pk])
            self.page(url)
            with CaptureQueriesContext(connection) as queries:
                self.page(url)
            counts.append(len(queries))
        self.assertEqual(counts[0], counts[1])


class MenuTest(PageTestCase):
    """The menu of the plugin."""

    def test_menu_entries(self) -> None:
        """One menu holds exactly the four entries, each leading to its list."""
        menus = [menu for menu in registry["plugins"]["menus"] if str(menu.label) == "Network timing"]
        self.assertEqual(len(menus), 1)
        items = [item for group in menus[0].groups for item in group.items]
        self.assertEqual(
            [(str(item.link_text), reverse(item.link)) for item in items],
            [
                ("Timing domains", "/plugins/timing/domains/"),
                ("Clocks", "/plugins/timing/clocks/"),
                ("Ports", "/plugins/timing/ports/"),
                ("Sources", "/plugins/timing/sources/"),
            ],
        )
        links = [item.link for menu in registry["plugins"]["menus"] for group in menu.groups for item in group.items]
        self.assertEqual(len([link for link in links if "netbox_timing" in link]), 4)
        self.assertFalse(any("netbox_timing" in item.link for item in self.loose_items()))

    @staticmethod
    def loose_items() -> list[Any]:
        """Return the entries that plugins add to the shared menu "Plugins"."""
        return [item for items in registry["plugins"]["menu_items"].values() for item in items]


class PathTest(PageTestCase):
    """The paths of the pages and of the REST API."""

    def setUp(self) -> None:
        """Create a plan with a row of each model."""
        super().setUp()
        self.allow_all()
        self.domain = self.make_domain("Metro")
        self.source = self.make_chain(self.domain).sources[2, 1]
        self.rows = {
            "domains": self.domain,
            "clocks": self.source.clock,
            "ports": self.source.port,
            "sources": self.source,
        }

    def test_ui_paths(self) -> None:
        """The lists, the details and the further pages answer below ``/plugins/timing/`` at these fixed paths."""
        for path, row in self.rows.items():
            with self.subTest(path=path):
                self.assertEqual(row.get_absolute_url(), f"/plugins/timing/{path}/{row.pk}/")
                for page in ("", f"{row.pk}/", f"{row.pk}/changelog/", f"{row.pk}/journal/"):
                    self.page(f"/plugins/timing/{path}/{page}")
        for page in ("tree", "activate", "failure", "drift"):
            with self.subTest(page=page):
                self.page(f"/plugins/timing/domains/{self.domain.pk}/{page}/")
        self.page(f"/plugins/timing/sources/{self.source.pk}/make-primary/")

    def test_api_paths(self) -> None:
        """The REST lists and actions answer at these fixed paths; of the actions only the tree is read with GET."""
        root = "/api/plugins/timing"
        for path, row in self.rows.items():
            with self.subTest(path=path):
                self.page(f"{root}/{path}/")
                self.page(f"{root}/{path}/{row.pk}/")
        self.page(f"{root}/domains/{self.domain.pk}/tree/")
        self.send(f"{root}/domains/{self.domain.pk}/tree/", status=405)
        for action in (
            f"domains/{self.domain.pk}/activate/",
            f"domains/{self.domain.pk}/failure/",
            f"domains/{self.domain.pk}/drift/",
            f"sources/{self.source.pk}/make-primary/",
        ):
            with self.subTest(action=action):
                resolve(f"{root}/{action}")
                self.page(f"{root}/{action}", 405)
