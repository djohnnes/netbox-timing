"""The four models can be stored, the packages load, and rows are found by name."""

from core.models import ObjectType
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from netbox_timing import filtersets, forms, lookup, tables
from netbox_timing.analysis.tree import domain_tree
from netbox_timing.api import serializers
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.profiles import ATTRIBUTE_VALUES, CLOCK_ATTRIBUTES, PROFILES
from netbox_timing.tests.base import TimingObjectsMixin
from netbox_timing.utils import format_hex

MODELS = (TimingDomain, ClockNode, TimingPort, TimingSource)


class ProfileTablesTest(SimpleTestCase):
    """The tables of ``profiles`` are complete."""

    def test_attributes_of_every_profile_and_role(self) -> None:
        """Every role of every profile has its allowed values, for known attributes only."""
        pairs = {(profile, role) for profile, rules in PROFILES.items() for role in rules.roles}
        self.assertEqual(set(ATTRIBUTE_VALUES), pairs)
        for values in ATTRIBUTE_VALUES.values():
            self.assertLessEqual(set(values), set(CLOCK_ATTRIBUTES))

    def test_format_hex(self) -> None:
        """Numbers are padded to the given digits; None gives an empty text."""
        self.assertEqual([format_hex(value, 2) for value in (0, 0x21, 0xFE)], ["0x00", "0x21", "0xFE"])
        self.assertEqual(format_hex(0x4E5D, 4), "0x4E5D")
        self.assertEqual(format_hex(None, 2), "")


class ModelSmokeTest(TimingObjectsMixin, TestCase):
    """Rows of all models are stored, shown and registered."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create the rows the tests read."""
        cls.domain = cls.make_domain("Metro")
        cls.chain = cls.make_chain(cls.domain, active=True)

    def test_rows_are_stored(self) -> None:
        """A chain of four active clocks with its ports and sources is stored."""
        self.assertEqual([model.objects.count() for model in MODELS], [1, 4, 6, 3])
        self.assertEqual(ClockNode.objects.filter(status="active").count(), 4)

    def test_display(self) -> None:
        """A clock is shown with its domain, a port with its interface as well, and a source with its rank."""
        source = self.chain.sources[2, 1]
        self.assertEqual(str(self.domain), "Metro")
        self.assertEqual(str(self.chain.gm), "GM (Metro)")
        self.assertEqual(str(source.upstream), "GM (Metro) down")
        self.assertEqual(str(source), "BC1 (Metro) rank 1")

    def test_a_domain_of_every_profile(self) -> None:
        """The shared objects have valid values for all ten profiles."""
        self.assertEqual(set(self.make_domain_per_profile()), set(PROFILES))

    def test_ring(self) -> None:
        """The fallbacks of the shared ring lead the other way round."""
        ring = self.make_ring(self.make_domain("Ring"), names=("R0", "R1", "R2", "R3"), active=True)
        fallbacks = [ring.sources[number, 2].upstream.clock for number in (2, 3, 4)]
        self.assertEqual(fallbacks, [ring.clocks[2], ring.clocks[3], ring.gm])

    def test_incomplete_rows_are_refused_by_their_fields(self) -> None:
        """A row without required values is refused, not judged by the rules."""
        for model in MODELS:
            with self.subTest(model=model), self.assertRaises(ValidationError):
                model().full_clean()

    def test_missing_related_row_is_refused(self) -> None:
        """A foreign key to a row that does not exist is refused, not an error."""
        with self.assertRaises(ValidationError):
            ClockNode(domain=self.domain, device_id=0, role="t-bc").full_clean()

    def test_ranks_are_unique_at_the_end_of_the_transaction(self) -> None:
        """The database accepts an equal rank until the constraint is checked."""
        clock = self.chain.clocks[1]
        first = self.chain.sources[2, 1]
        with self.assertRaises(IntegrityError), transaction.atomic():
            TimingSource(clock=clock, rank=1, port=first.port, upstream=first.upstream).save()
            with transaction.get_connection().cursor() as cursor:
                cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")

    def test_classes_of_every_model(self) -> None:
        """Forms, table, filter set and serializer of each model can be used."""
        for model in MODELS:
            name = model.__name__
            with self.subTest(model=name):
                for suffix in ("Form", "ImportForm", "BulkEditForm", "FilterForm"):
                    getattr(forms, name + suffix)()
                getattr(tables, name + "Table")(model.objects.all())
                self.assertTrue(getattr(filtersets, name + "FilterSet")({}, model.objects.all()).is_valid())
                serializer = getattr(serializers, name + "Serializer")
                self.assertIn("display", serializer(model.objects.first(), context={"request": None}).data)
                self.assertTrue(ObjectType.objects.get_for_model(model).public)

    def test_urls(self) -> None:
        """The names and paths of all pages are the agreed ones."""
        paths = {"timingdomain": "domains", "clocknode": "clocks", "timingport": "ports", "timingsource": "sources"}
        for model, path in paths.items():
            base = f"/plugins/timing/{path}/"
            for name, end in {
                "list": "",
                "add": "add/",
                "bulk_import": "import/",
                "bulk_edit": "edit/",
                "bulk_delete": "delete/",
            }.items():
                self.assertEqual(reverse(f"plugins:netbox_timing:{model}_{name}"), base + end)
            for name, end in {
                "": "",
                "_edit": "edit/",
                "_delete": "delete/",
                "_changelog": "changelog/",
                "_journal": "journal/",
            }.items():
                self.assertEqual(reverse(f"plugins:netbox_timing:{model}{name}", args=[1]), f"{base}1/{end}")
            self.assertEqual(reverse(f"plugins-api:netbox_timing-api:{model}-list"), f"/api{base}")
        for name in ("tree", "activate", "failure", "drift"):
            url = reverse(f"plugins:netbox_timing:timingdomain_{name}", args=[1])
            self.assertEqual(url, f"/plugins/timing/domains/1/{name}/")
        url = reverse("plugins:netbox_timing:timingsource_make_primary", args=[1])
        self.assertEqual(url, "/plugins/timing/sources/1/make-primary/")
        self.assertEqual(reverse("dcim:device_timing", args=[1]), "/dcim/devices/1/timing/")

    def test_pages_answer(self) -> None:
        """Every page answers a superuser."""
        user = self.make_user("admin")
        user.is_superuser = True
        user.save()
        self.client.force_login(user)
        for model in MODELS:
            row = model.objects.first()
            prefix = f"plugins:netbox_timing:{model._meta.model_name}"
            urls = [reverse(f"{prefix}_{name}") for name in ("list", "add", "bulk_import")]
            urls += [reverse(prefix + name, args=[row.pk]) for name in ("", "_edit", "_changelog")]
            if model is TimingSource:
                # NetBox leads back from the delete page of a row that a protected key keeps.
                urls.append(reverse(f"{prefix}_delete", args=[row.pk]))
            urls.append(reverse(f"plugins-api:netbox_timing-api:{model._meta.model_name}-list"))
            for url in urls:
                with self.subTest(url=url):
                    self.assertEqual(self.client.get(url).status_code, 200)
        for name in ("tree", "activate", "failure", "drift"):
            url = reverse(f"plugins:netbox_timing:timingdomain_{name}", args=[self.domain.pk])
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)
        url = reverse("plugins:netbox_timing:timingsource_make_primary", args=[self.chain.sources[2, 1].pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        url = reverse("dcim:device_timing", args=[self.chain.gm.device.pk])
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_tree_of_a_chain(self) -> None:
        """The tree of a chain has one clock per level, in the order of the chain."""
        tree = domain_tree(self.domain, None)
        nodes = []
        level = tree.tree
        while level:
            self.assertEqual(len(level), 1)
            nodes.append(level[0].clock)
            level = level[0].children
        self.assertEqual(nodes, self.chain.clocks)
        self.assertFalse(tree.hidden_rows)


class LookupTest(TimingObjectsMixin, TestCase):
    """Devices, interfaces, clocks and ports are found by name, or the name is refused."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create the rows the tests read."""
        cls.domain = cls.make_domain()
        cls.one, cls.two, cls.three = (cls.make_device(name) for name in ("One", "Two", "Three"))
        cls.make_chassis("Chassis", cls.one, cls.two, cls.three)
        cls.clock = cls.make_clock(cls.domain, cls.one, "t-bc")

    def test_device(self) -> None:
        """A device name is compared exactly."""
        self.assertEqual(lookup.find_device("One"), self.one)
        for name in ("one", "None", ""):
            with self.subTest(name=name), self.assertRaises(lookup.NameNotFound):
                lookup.find_device(name)

    def test_chassis(self) -> None:
        """A device belongs together with the members of its chassis, and alone with itself."""
        alone = self.make_device("Alone")
        self.assertCountEqual(lookup.chassis_devices(self.two), [self.one, self.two, self.three])
        self.assertCountEqual(lookup.chassis_devices(alone), [alone])
        self.assertTrue(lookup.on_same_chassis(self.one, self.three))
        self.assertTrue(lookup.on_same_chassis(alone, alone))
        self.assertFalse(lookup.on_same_chassis(alone, self.make_device("Alone too")))

    def test_own_interface_before_other_members(self) -> None:
        """The device's own interface wins over those of other members."""
        own = self.make_interface(self.one, "eth1")
        self.make_interface(self.two, "eth1")
        self.make_interface(self.three, "eth1")
        self.assertEqual(lookup.find_interface(self.one, "eth1"), own)

    def test_interface_of_another_member(self) -> None:
        """An interface of one other member is found, one of several is refused."""
        other = self.make_interface(self.two, "eth2")
        self.assertEqual(lookup.find_interface(self.one, "eth2"), other)
        self.make_interface(self.three, "eth2")
        with self.assertRaises(lookup.NameAmbiguous):
            lookup.find_interface(self.one, "eth2")
        with self.assertRaises(lookup.NameNotFound):
            lookup.find_interface(self.one, "eth9")

    def test_clock_and_port(self) -> None:
        """A clock is found by its device, a port by its interface, and a missing one is refused."""
        port = self.make_port(self.clock, self.make_interface(self.two, "eth3"))
        self.make_interface(self.one, "eth4")
        self.assertEqual(lookup.find_clock(self.domain, "One"), self.clock)
        self.assertEqual(lookup.find_port(self.clock, "eth3"), port)
        with self.assertRaises(lookup.NameNotFound):
            lookup.find_clock(self.domain, "Two")
        with self.assertRaises(lookup.NameNotFound):
            lookup.find_port(self.clock, "eth4")

    def test_several_devices_with_one_name(self) -> None:
        """A shared device name is refused only where it fits several rows."""
        site = self.one.site.__class__.objects.create(name="Site 2", slug="site-2")
        twin = self.make_device("One", site=site)
        with self.assertRaises(lookup.NameAmbiguous):
            lookup.find_device("One")
        self.assertEqual(lookup.find_clock(self.domain, "One"), self.clock)
        self.make_clock(self.domain, twin, "t-bc")
        with self.assertRaises(lookup.NameAmbiguous):
            lookup.find_clock(self.domain, "One")
