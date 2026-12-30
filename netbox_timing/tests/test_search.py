"""The global search finds the rows of the plugin by their texts."""

from typing import Any

from django.test import TestCase
from django.urls import reverse

from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.tests.base import TimingObjectsMixin


class SearchCases(TimingObjectsMixin, TestCase):
    """Search on NetBox's search page, as a user who may view the rows of the plugin."""

    VIEW = tuple(
        f"netbox_timing.view_{model._meta.model_name}" for model in (TimingDomain, ClockNode, TimingPort, TimingSource)
    )

    def setUp(self) -> None:
        """Log in the user."""
        super().setUp()
        self.client.force_login(self.make_user("reader", *self.VIEW))

    def found(self, text: str, model: Any) -> list[Any]:
        """Return the rows of a model the search page lists for a text."""
        response = self.client.get(reverse("search"), {"q": text, "obj_types": model._meta.label_lower})
        self.assertEqual(response.status_code, 200)
        return sorted((row.record.object for row in response.context["table"].rows), key=lambda row: row.pk)

    def fields(self, text: str, model: Any) -> set[str]:
        """Return the names the search page shows for the fields that hold the text."""
        response = self.client.get(reverse("search"), {"q": text, "obj_types": model._meta.label_lower})
        return {str(row.get_cell("field")) for row in response.context["table"].rows}


class TimingDomainSearchTest(SearchCases):
    """The global search for domains."""

    def test_found_by_text(self) -> None:
        """A domain is found by its name, description and comments, and not by a text it had before."""
        with self.indexed():
            metro = self.make_domain("Metro", description="Core ring", comments="Built in spring")
            self.make_domain("Studio", description="Cameras", comments="Built in autumn")
        for text, field in (("metr", "Name"), ("CORE", "Description"), ("spring", "Comments")):
            with self.subTest(text=text):
                self.assertEqual(self.found(text, TimingDomain), [metro])
                self.assertEqual(self.fields(text, TimingDomain), {field})
        self.assertEqual(self.found("g8275", TimingDomain), [])
        with self.indexed():
            metro.name = "Region"
            self.store(metro)
        self.assertEqual(self.found("metro", TimingDomain), [])
        self.assertEqual(self.found("region", TimingDomain), [metro])

    def test_only_viewable_rows(self) -> None:
        """A user finds only the domains they may view."""
        with self.indexed():
            seen = self.make_domain("Metro seen")
            self.make_domain("Metro hidden")
        user = self.make_user("limited")
        self.grant(user, "netbox_timing.view_timingdomain", {"name": "Metro seen"})
        self.client.force_login(user)
        self.assertEqual(self.found("metro", TimingDomain), [seen])


class ClockNodeSearchTest(SearchCases):
    """The global search for clocks."""

    def test_found_by_text(self) -> None:
        """A clock is found by its device name, holdover specification, description and comments."""
        with self.indexed():
            domain = self.make_domain("Metro")
            roof = self.make_clock(
                domain, "Roof", "t-gm", holdover_spec="1.5 µs for 4 h", description="Antenna", comments="Yearly check"
            )
            self.make_clock(domain, "Cellar", "t-bc", holdover_spec="None stated")
        for text, field in (
            ("roof", "Device"),
            ("µs for", "Holdover Specification"),
            ("ANTENNA", "Description"),
            ("yearly", "Comments"),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.found(text, ClockNode), [roof])
                self.assertEqual(self.fields(text, ClockNode), {field})
        self.assertEqual(self.found("metro", ClockNode), [])

    def test_renamed_device(self) -> None:
        """After its device got a new name, a clock is found by the new name only."""
        with self.indexed():
            roof = self.make_clock(self.make_domain(), "Roof", "t-gm")
        with self.indexed():
            roof.device.name = "Tower"
            roof.device.save()
        self.assertEqual(self.found("tower", ClockNode), [roof])
        self.assertEqual(self.found("roof", ClockNode), [])

    def test_device_without_a_name(self) -> None:
        """A clock on a device without a name is not found by the text NetBox shows for the device."""
        with self.indexed():
            device = self.make_device(None)
            clock = self.make_clock(self.make_domain(), device, "t-gm", description="Antenna")
        self.assertEqual(self.found(str(device), ClockNode), [])
        self.assertEqual(self.found("antenna", ClockNode), [clock])


class TimingPortSearchTest(SearchCases):
    """The global search for ports."""

    def test_found_by_text(self) -> None:
        """A port is found by the name of its interface, also after a change of that name."""
        with self.indexed():
            clock = self.make_clock(self.make_domain("Metro"), "Roof", "t-gm")
            port = self.make_port(clock, "xe-0/0/1")
            other = self.make_port(clock, "ge-0/0/1")
        self.assertEqual(self.found("XE-0", TimingPort), [port])
        self.assertEqual(self.fields("XE-0", TimingPort), {"Interface"})
        self.assertEqual(self.found("0/0/1", TimingPort), [port, other])
        self.assertEqual(self.found("roof", TimingPort), [])
        with self.indexed():
            port.interface.name = "et-5"
            port.interface.save()
        self.assertEqual(self.found("xe-0", TimingPort), [])
        self.assertEqual(self.found("et-5", TimingPort), [port])


class TimingSourceSearchTest(SearchCases):
    """The global search for sources."""

    def test_found_by_text(self) -> None:
        """A source is found by the device name of its clock, also after a change of that name."""
        with self.indexed():
            chain = self.make_chain(self.make_domain("Metro"), ("Roof", "Cellar", "Attic"), ("t-gm", "t-bc", "t-bc"))
        source = chain.sources[2, 1]
        self.assertEqual(self.found("cellar", TimingSource), [source])
        self.assertEqual(self.fields("cellar", TimingSource), {"Clock"})
        self.assertEqual(self.found("roof", TimingSource), [])
        self.assertEqual(self.found("metro", TimingSource), [])
        with self.indexed():
            device = source.clock.device
            device.name = "Vault"
            device.save()
        self.assertEqual(self.found("cellar", TimingSource), [])
        self.assertEqual(self.found("vault", TimingSource), [source])
        self.assertEqual(self.found("attic", TimingSource), [chain.sources[3, 1]])
