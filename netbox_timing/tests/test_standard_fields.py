"""The fields that NetBox adds to every form do for the rows of this plugin what they do for NetBox's own.

Each test uses one field of one form as a user does and then looks at what came of it: the change
record, the tags, the job, the list or the row itself.
"""

import json
import re
from collections.abc import Iterable
from datetime import timedelta
from html import unescape
from typing import TYPE_CHECKING, Any, ClassVar
from unittest import mock

from core.choices import JobStatusChoices, ObjectChangeActionChoices
from core.models import Job, ObjectChange, ObjectType
from dcim.models import Manufacturer
from django.forms import BaseForm
from django.urls import reverse
from extras.models import SavedFilter, Tag
from rq.serializers import DefaultSerializer
from tenancy.models import Tenant, TenantGroup
from users.models import Owner, OwnerGroup
from utilities.testing import post_data

from netbox_timing.choices import RoleChoices
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.tests.base import TimingObjectsMixin
from netbox_timing.tests.csv_files import write_csv
from netbox_timing.tests.pages import PageTestCase

MESSAGE = "Agreed with the night shift"


# --- The rows of each model ---


class StandardRows(TimingObjectsMixin):
    """Three stored rows of a model, a fourth that is not stored yet, and a field that every row can change."""

    model: ClassVar[Any]
    # A field that no rule looks at, and a value that no row has at first.
    changed: ClassVar[tuple[str, Any]]
    rows: list[Any]
    new: Any
    domain: TimingDomain
    gm: ClockNode
    bc: ClockNode

    @staticmethod
    def line(row: Any) -> dict[str, Any]:
        """Return a row, stored or not, as a line of an import file."""
        raise NotImplementedError

    @classmethod
    def make_clocks(cls) -> None:
        """Create a domain with a grandmaster and a boundary clock."""
        cls.domain = cls.make_domain("Metro")
        cls.gm = cls.make_clock(cls.domain, "GM", RoleChoices.T_GM)
        cls.bc = cls.make_clock(cls.domain, "BC", RoleChoices.T_BC)


class DomainRows(StandardRows):
    """Timing domains."""

    model = TimingDomain
    changed = ("description", "Changed")

    @classmethod
    def setUpTestData(cls) -> None:
        """Create the domains."""
        cls.rows = [cls.make_domain(name) for name in ("One", "Two", "Three")]
        cls.new = TimingDomain(name="Four", **cls.domain_fields())

    @staticmethod
    def line(row: Any) -> dict[str, Any]:
        """Return a domain as a line of an import file."""
        names = ("name", "profile", "domain_number", "transport", "delay_mechanism", "description")
        return {name: getattr(row, name) for name in names}


class ClockRows(StandardRows):
    """Clocks."""

    model = ClockNode
    changed = ("description", "Changed")

    @classmethod
    def setUpTestData(cls) -> None:
        """Create the clocks."""
        cls.make_clocks()
        cls.rows = [cls.gm, cls.bc, cls.make_clock(cls.domain, "TSC", RoleChoices.T_TSC)]
        cls.new = ClockNode(domain=cls.domain, device=cls.make_device("Spare"), role=RoleChoices.T_BC)

    @staticmethod
    def line(row: Any) -> dict[str, Any]:
        """Return a clock as a line of an import file."""
        return {
            "domain": row.domain.name,
            "device": row.device.name,
            "role": row.role,
            "description": row.description,
        }


class PortRows(StandardRows):
    """Timing ports."""

    model = TimingPort
    changed = ("delay_asymmetry_ns", 17)

    @classmethod
    def setUpTestData(cls) -> None:
        """Create the ports."""
        cls.make_clocks()
        cls.rows = [cls.make_port(cls.bc, name) for name in ("eth1", "eth2", "eth3")]
        cls.new = TimingPort(clock=cls.bc, interface=cls.make_interface(cls.bc.device, "eth4"), master_only=False)

    @staticmethod
    def line(row: Any) -> dict[str, Any]:
        """Return a port as a line of an import file."""
        return {
            "domain": row.clock.domain.name,
            "device": row.clock.device.name,
            "interface": row.interface.name,
            "master_only": row.master_only,
            "delay_asymmetry_ns": row.delay_asymmetry_ns,
        }


class SourceRows(StandardRows):
    """Timing sources."""

    model = TimingSource
    changed = ("link_time_error_ns", 17)

    @classmethod
    def setUpTestData(cls) -> None:
        """Create the sources."""
        cls.make_clocks()
        *stored, last = [
            (cls.make_port(cls.bc, f"up{rank}"), cls.make_port(cls.gm, f"down{rank}"), rank) for rank in (1, 2, 3, 4)
        ]
        cls.rows = [cls.make_source(port, upstream, rank) for port, upstream, rank in stored]
        cls.new = TimingSource(clock=cls.bc, port=last[0], upstream=last[1], rank=last[2])

    @staticmethod
    def line(row: Any) -> dict[str, Any]:
        """Return a source as a line of an import file."""
        return {
            "domain": row.clock.domain.name,
            "device": row.clock.device.name,
            "rank": row.rank,
            "interface": row.port.interface.name,
            "upstream_device": row.upstream.clock.device.name,
            "upstream_interface": row.upstream.interface.name,
            "link_time_error_ns": row.link_time_error_ns,
        }


# --- Using the pages ---

if TYPE_CHECKING:

    class _Case(StandardRows, PageTestCase):
        """What the classes below are combined with."""

else:
    _Case = object


class StandardPages(_Case):
    """Open and send the pages of a model as a browser does."""

    def setUp(self) -> None:
        """Let the user do everything."""
        super().setUp()
        self.allow_all()

    def url(self, page: str, row: Any = None) -> str:
        """Return the path of a page of the model."""
        return reverse(f"plugins:netbox_timing:{self.model._meta.model_name}_{page}", args=[row.pk] if row else [])

    @staticmethod
    def filled_in(form: BaseForm) -> dict[str, Any]:
        """Return what a browser sends for a form in which nothing was changed."""
        # A box that is not ticked is not sent at all.
        sent = {field.html_name: field.value() for field in form if field.widget_type != "checkbox" or field.value()}
        return post_data({name: value for name, value in sent.items() if value is not None})

    def add(self, **values: Any) -> Any:
        """Fill in the add form for the new row and return the stored row."""
        given = {field.name: getattr(self.new, field.name) for field in self.model._meta.concrete_fields}
        form = self.page(self.url("add")).context["form"]
        chosen = {name: value for name, value in given.items() if name in form.fields and value not in (None, "")}
        self.send(self.url("add"), {**self.filled_in(form), **post_data({**chosen, **values})}, 302)
        return self.model.objects.exclude(pk__in=[row.pk for row in self.rows]).get()

    def edit(self, row: Any, **values: Any) -> None:
        """Open the edit form of a row, change some values and save it."""
        form = self.page(self.url("edit", row)).context["form"]
        self.send(self.url("edit", row), {**self.filled_in(form), **post_data(values)}, 302)

    def bulk_edit(self, rows: Iterable[Any], **values: Any) -> None:
        """Apply the bulk edit form to some rows."""
        sent = {"pk": [row.pk for row in rows], "_apply": "1", **post_data(values)}
        self.send(self.url("bulk_edit"), sent, 302)

    def import_lines(self, *lines: dict[str, Any], status: int = 302, model: Any = None, **values: Any) -> Any:
        """Import lines on the import page, of this model or of another one."""
        url = reverse(f"{model._meta.app_label}:{model._meta.model_name}_bulk_import") if model else None
        sent = {"data": write_csv(list(lines)), "format": "csv", "csv_delimiter": ",", **values}
        return self.send(url or self.url("bulk_import"), sent, status)

    def value(self, row: Any) -> Any:
        """Return what is stored in the field that the tests change."""
        return self.model.objects.values_list(self.changed[0], flat=True).get(pk=row.pk)

    def messages_of(self, row: Any, action: str) -> list[str]:
        """Return the messages in the change records of a row for an action, the oldest first."""
        records = ObjectChange.objects.filter(
            changed_object_type=ObjectType.objects.get_for_model(row), changed_object_id=row.pk, action=action
        )
        return list(records.order_by("pk").values_list("message", flat=True))

    def selection(self, response: Any, name: str) -> dict[str, Any]:
        """Return the attributes of a selection on a page."""
        tag = re.search(rf'<select\b[^>]*\sname="{name}"[^>]*>', response.content.decode())
        self.assertIsNotNone(tag, f"The page has no selection named {name}.")
        assert tag is not None
        return {key: unescape(value) for key, value in re.findall(r'([\w-]+)="([^"]*)"', tag[0])}

    @staticmethod
    def chosen(response: Any, name: str) -> set[int]:
        """Return the IDs that are chosen when a page opens, in all selections with this name."""
        selections = re.findall(rf'<select\b[^>]*\sname="{name}".*?</select>', response.content.decode(), re.S)
        return {int(pk) for one in selections for pk in re.findall(r'<option value="(\d+)"\s+selected', one)}

    def offered(self, response: Any, name: str, **chosen: Any) -> set[int]:
        """Return the IDs a selection offers when other selections of the page have the given values.

        The page names the address the browser reads the choices from, and the selections it depends on.
        """
        attributes = self.selection(response, name)
        query: dict[str, Any] = {
            given["queryParam"]: given["queryValue"] for given in json.loads(attributes.get("data-static-params", "[]"))
        }
        for given in json.loads(attributes.get("data-dynamic-params", "[]")):
            self.selection(response, given["fieldName"])
            if given["fieldName"] in chosen:
                query[given["queryParam"]] = chosen[given["fieldName"]]
        answer = self.client.get(attributes["data-url"], query)
        self.assertHttpStatus(answer, 200)
        return {row["id"] for row in answer.json()["results"]}


# --- The fields of every model ---


class StandardFieldTests(StandardPages):
    """One test for each field that the forms of every model have."""

    # The add and edit form.

    def test_form_changelog_message(self) -> None:
        """A message given when a row is added and one given when it is changed are in the two change records."""
        row = self.add(changelog_message="Planned today")
        self.edit(row, **dict([self.changed]), changelog_message=MESSAGE)
        self.assertEqual(self.messages_of(row, ObjectChangeActionChoices.ACTION_CREATE), ["Planned today"])
        self.assertEqual(self.messages_of(row, ObjectChangeActionChoices.ACTION_UPDATE), [MESSAGE])

    def test_form_tags(self) -> None:
        """The tags chosen when a row is added are stored, and the edit form replaces them."""
        blue, red = self.make_tags()
        row = self.add(tags=[blue])
        self.assertEqual(set(row.tags.all()), {blue})
        self.edit(row, tags=[red])
        self.assertEqual(set(row.tags.all()), {red})

    def test_form_init_time(self) -> None:
        """A form that was opened before somebody else saved the row is refused, and one opened after it is not."""
        name, value = self.changed
        row = self.rows[0]
        opened = self.page(self.url("edit", row))
        self.assertRegex(opened.content.decode(), r'<input type="hidden" name="_init_time" value="[0-9.]+"')
        sent = {**self.filled_in(opened.context["form"]), name: value}

        # Somebody else saves the row, with another value.
        other = self.model.objects.get(pk=row.pk)
        setattr(other, name, type(value)(23))
        self.store(other)

        refused = self.send(self.url("edit", row), sent)
        self.assertEqual(set(refused.context["form"].errors), {"__all__"})
        self.assertEqual(self.value(row), type(value)(23))
        self.edit(row, **{name: value})
        self.assertEqual(self.value(row), value)

    # The import form.

    def test_import_changelog_message(self) -> None:
        """A message given with an import is in the change records of the rows it creates and of those it changes."""
        old = self.rows[0]
        setattr(old, *self.changed)
        lines = [{"id": old.pk, **self.line(old)}, {"id": "", **self.line(self.new)}]
        self.import_lines(*lines, changelog_message=MESSAGE)
        new = self.model.objects.exclude(pk__in=[row.pk for row in self.rows]).get()
        self.assertEqual(self.messages_of(new, ObjectChangeActionChoices.ACTION_CREATE), [MESSAGE])
        self.assertEqual(self.messages_of(old, ObjectChangeActionChoices.ACTION_UPDATE), [MESSAGE])

    def test_import_changelog_message_column(self) -> None:
        """The import also reads a column for the message, and records the same as for a model of NetBox."""
        column = {"changelog_message": "From the file"}
        self.import_lines({**self.line(self.new), **column}, changelog_message=MESSAGE)
        row = self.model.objects.exclude(pk__in=[row.pk for row in self.rows]).get()
        self.import_lines({"name": "Maker", "slug": "maker", **column}, model=Manufacturer, changelog_message=MESSAGE)
        maker = Manufacturer.objects.get(slug="maker")
        create = ObjectChangeActionChoices.ACTION_CREATE
        self.assertEqual(len(self.messages_of(row, create)), 1)
        self.assertEqual(self.messages_of(row, create), self.messages_of(maker, create))
        # The column has the length of the field in the change record.
        self.import_lines({"id": row.pk, "changelog_message": "x" * 200})
        self.import_lines({"id": row.pk, "changelog_message": "x" * 201}, status=200)

    def test_import_init_time(self) -> None:
        """A line that says it was written before the row was last saved is refused, and a later one is stored."""
        row = self.rows[0]
        saved = self.model.objects.get(pk=row.pk).last_updated
        name, value = self.changed
        before, after = ((saved + timedelta(minutes=minutes)).timestamp() for minutes in (-1, 1))
        self.import_lines({"id": row.pk, name: value, "_init_time": before}, status=200)
        self.assertNotEqual(self.value(row), value)
        self.import_lines({"id": row.pk, name: value, "_init_time": after})
        self.assertEqual(self.value(row), value)

    # The bulk edit form.

    def test_bulk_edit_changelog_message(self) -> None:
        """A message given with a bulk edit is in the change record of every chosen row."""
        first, second, third = self.rows
        self.bulk_edit([first, second], **dict([self.changed]), changelog_message=MESSAGE)
        found = [self.messages_of(row, ObjectChangeActionChoices.ACTION_UPDATE) for row in (first, second, third)]
        self.assertEqual(found, [[MESSAGE], [MESSAGE], []])

    def test_bulk_edit_add_tags(self) -> None:
        """The chosen rows get the tag and keep those they have; the other row does not get it."""
        blue, red = self.make_tags()
        first, second, third = self.rows
        first.tags.add(blue)
        self.bulk_edit([first, second], add_tags=[red])
        self.assertEqual([set(row.tags.all()) for row in (first, second, third)], [{blue, red}, {red}, set()])

    def test_bulk_edit_remove_tags(self) -> None:
        """The chosen rows lose the tag and keep their others; the other row keeps it."""
        blue, red = self.make_tags()
        for row in self.rows:
            row.tags.set([blue, red])
        self.bulk_edit(self.rows[:2], remove_tags=[red])
        self.assertEqual([set(row.tags.all()) for row in self.rows], [{blue}, {blue}, {blue, red}])

    def test_bulk_edit_background_job(self) -> None:
        """The edit is left to a job, which changes the chosen rows when a worker runs it."""
        name, value = self.changed
        old = self.value(self.rows[0])
        # The queue is replaced, so that no worker of the site can take the job.
        with mock.patch("core.models.jobs.django_rq.get_queue") as get_queue, self.indexed():
            self.bulk_edit(self.rows[:2], background_job=True, changelog_message=MESSAGE, **{name: value})
        self.assertEqual([self.value(row) for row in self.rows], [old] * 3)
        job = Job.objects.get()
        self.assertEqual((job.status, job.user), (JobStatusChoices.STATUS_PENDING, self.user))

        # A worker reads the job from the queue, where it is kept as bytes.
        ((run,), given) = get_queue.return_value.enqueue.call_args
        given = DefaultSerializer.loads(DefaultSerializer.dumps(given))
        self.assertEqual(given.pop("job_id"), str(job.job_id))
        with self.indexed():
            run(**given)
        job.refresh_from_db()
        self.assertEqual(job.status, JobStatusChoices.STATUS_COMPLETED, job.log_entries)
        self.assertEqual([self.value(row) for row in self.rows], [value, value, old])
        found = [self.messages_of(row, ObjectChangeActionChoices.ACTION_UPDATE) for row in self.rows]
        self.assertEqual(found, [[MESSAGE], [MESSAGE], []])

    # The filter form.

    def test_filter_form_filter_id(self) -> None:
        """The filter form offers the saved filters of the model, and a chosen one filters the list."""
        blue, _red = self.make_tags()
        self.rows[0].tags.add(blue)
        saved, foreign = (
            SavedFilter.objects.create(name=name, slug=name.lower(), parameters={"tag": [blue.slug]})
            for name in ("Own", "Foreign")
        )
        saved.object_types.set([ObjectType.objects.get_for_model(self.model)])
        foreign.object_types.set([ObjectType.objects.get_for_model(Manufacturer)])
        page = self.page(self.url("list"))
        self.assertEqual(len(page.context["table"].rows), 3)
        self.assertEqual(self.offered(page, "filter_id"), {saved.pk})
        page = self.page(f"{self.url('list')}?filter_id={saved.pk}")
        self.assertEqual([row.record for row in page.context["table"].rows], [self.rows[0]])
        self.assertEqual(self.chosen(page, "filter_id"), {saved.pk})

    @staticmethod
    def make_tags() -> list[Tag]:
        """Create two tags."""
        return [Tag.objects.create(name=name, slug=name.lower()) for name in ("Blue", "Red")]


class OwnerGroupTests(StandardPages):
    """The owner group narrows the choice of the owner; it is not stored itself."""

    def make_owners(self) -> list[Owner]:
        """Create two owners in two groups."""
        return [
            Owner.objects.create(name=f"Team {number}", group=OwnerGroup.objects.create(name=f"Department {number}"))
            for number in (1, 2)
        ]

    def test_form_owner_group(self) -> None:
        """The form offers the owners of the chosen group, stores the owner and shows its group again."""
        one, two = self.make_owners()
        row = self.rows[0]
        page = self.page(self.url("edit", row))
        self.assertEqual(self.offered(page, "owner"), {one.pk, two.pk})
        self.assertEqual(self.offered(page, "owner", owner_group=two.group.pk), {two.pk})
        self.assertEqual(self.chosen(page, "owner_group"), set())
        self.edit(row, owner_group=two.group, owner=two)
        self.assertEqual(self.model.objects.get(pk=row.pk).owner, two)
        page = self.page(self.url("edit", row))
        self.assertEqual(self.chosen(page, "owner_group"), {two.group.pk})

    def test_bulk_edit_owner_group(self) -> None:
        """The form offers the owners of the chosen group; the group alone leaves the owner of a row as it is."""
        one, two = self.make_owners()
        page = self.send(self.url("bulk_edit"), {"pk": [row.pk for row in self.rows]})
        self.assertEqual(self.offered(page, "owner"), {one.pk, two.pk})
        self.assertEqual(self.offered(page, "owner", owner_group=two.group.pk), {two.pk})
        self.bulk_edit(self.rows[:2], owner_group=two.group, owner=two)
        owners = self.model.objects.order_by("pk").values_list("owner", flat=True)
        self.assertEqual(list(owners), [two.pk, two.pk, None])
        self.bulk_edit(self.rows, owner_group=one.group)
        self.assertEqual(list(owners.all()), [two.pk, two.pk, None])


# --- The models ---


class TimingDomainStandardFieldTest(StandardFieldTests, OwnerGroupTests, DomainRows, PageTestCase):
    """The standard fields of the forms of a domain."""

    def test_form_tenant_group(self) -> None:
        """The form offers the tenants of the chosen group, stores the tenant and shows its group again."""
        one, two = (
            Tenant.objects.create(name=name, slug=name, group=TenantGroup.objects.create(name=name, slug=name))
            for name in ("north", "south")
        )
        row = self.rows[0]
        page = self.page(self.url("edit", row))
        self.assertEqual(self.chosen(page, "tenant_group"), set())
        self.assertEqual(self.offered(page, "tenant"), {one.pk, two.pk})
        self.assertEqual(self.offered(page, "tenant", tenant_group=two.group.pk), {two.pk})
        self.edit(row, tenant_group=two.group, tenant=two)
        self.assertEqual(self.model.objects.get(pk=row.pk).tenant, two)
        page = self.page(self.url("edit", row))
        self.assertEqual(self.chosen(page, "tenant_group"), {two.group.pk})


class ClockNodeStandardFieldTest(StandardFieldTests, OwnerGroupTests, ClockRows, PageTestCase):
    """The standard fields of the forms of a clock."""


class TimingPortStandardFieldTest(StandardFieldTests, PortRows, PageTestCase):
    """The standard fields of the forms of a port."""


class TimingSourceStandardFieldTest(StandardFieldTests, SourceRows, PageTestCase):
    """The standard fields of the forms of a source."""
