"""The add, edit and bulk edit forms: what they offer, when they load again and what they accept."""

import json
import re
from typing import Any

from django.db.models.fields import BLANK_CHOICE_LABEL
from django.forms import TextInput
from django.test import TestCase
from netbox.object_actions import CloneObject
from users.models import User

from netbox_timing.choices import (
    DelayMechanismChoices,
    ProfileChoices,
    QualityLevelChoices,
    RoleChoices,
    SynceOptionChoices,
    TransportChoices,
)
from netbox_timing.forms import (
    ClockNodeBulkEditForm,
    ClockNodeFilterForm,
    ClockNodeForm,
    TimingDomainBulkEditForm,
    TimingDomainFilterForm,
    TimingDomainForm,
    TimingPortBulkEditForm,
    TimingPortFilterForm,
    TimingPortForm,
    TimingSourceBulkEditForm,
    TimingSourceFilterForm,
    TimingSourceForm,
)
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.profiles import QUALITY_LEVELS
from netbox_timing.tests.csv_files import UNREADABLE_NUMBERS, CsvFilesMixin
from netbox_timing.views.question_forms import FailureForm

RELOAD = ('hx-get="."', 'hx-include="#form_fields"', 'hx-target="#form_fields"')


class FormCases(CsvFilesMixin, TestCase):
    """Open, reload and send the forms of the pages as a browser does."""

    def setUp(self) -> None:
        """Log in as a user who may do everything."""
        self.client.force_login(self.admin)

    def path(self, model: Any, instance: Any = None) -> str:
        """Return the path of the add page of a model, or of the edit page of a row."""
        return f"{instance.get_absolute_url()}edit/" if instance else self.page(model, "add")

    def opened(self, model: Any, instance: Any = None, **values: Any) -> Any:
        """Return the form of the opened add or edit page."""
        response = self.client.get(self.path(model, instance), values)
        self.assertEqual(response.status_code, 200)
        return response.context["form"]

    def reloaded(self, model: Any, instance: Any = None, opened_with: str = "", **values: Any) -> Any:
        """Return the form after a reload, which sends all values of the form and names the address of the page."""
        path = self.path(model, instance)
        address = f"http://testserver{path}{opened_with}"
        response = self.client.get(path, values, headers={"HX-Request": "true", "HX-Current-URL": address})
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "htmx/form.html")
        return response.context["form"]

    def sent(self, model: Any, instance: Any = None, **values: Any) -> dict[str, list[str]]:
        """Send the form and return its errors; an empty result means that it was saved."""
        response = self.client.post(self.path(model, instance), values)
        if response.status_code == 302:
            return {}
        self.assertEqual(response.status_code, 200)
        errors = response.context["form"].errors
        self.assertTrue(errors)
        return {name: list(messages) for name, messages in errors.items()}

    @staticmethod
    def shown(form: Any, *names: str) -> list[str]:
        """Return the texts that inputs show in the browser."""
        return [found.group(1) if (found := re.search(r' value="([^"]*)"', str(form[name]))) else "" for name in names]

    @staticmethod
    def selected(form: Any, name: str) -> list[str]:
        """Return the values of the selected options of a selection, without the empty one."""
        return re.findall(r'<option value="([^"]+)"[^>]* selected', str(form[name]))

    def assert_reloads(self, form: Any, name: str) -> None:
        """Assert that a change of a field loads the whole form again."""
        for attribute in RELOAD:
            self.assertIn(attribute, str(form[name]))


class DomainFormTest(FormCases):
    """The add and edit forms of a domain."""

    LIMITS = ("network_limit_ns", "dynamic_allowance_ns")

    def values(self, profile: str = ProfileChoices.G8275_1, **values: Any) -> dict[str, Any]:
        """Return what a browser sends for a complete form."""
        return {
            "name": "Metro",
            **self.domain_fields(profile),
            "network_limit_ns": "",
            "dynamic_allowance_ns": "",
            **values,
        }

    def test_default_domain_number_per_profile(self) -> None:
        """The add form offers 24, 44 and 4 for the three G profiles and no number for any other profile."""
        offered = {ProfileChoices.G8275_1: "24", ProfileChoices.G8275_2: "44", ProfileChoices.G8265_1: "4"}
        for profile in ProfileChoices.values():
            with self.subTest(profile=profile):
                form = self.reloaded(TimingDomain, profile=profile, domain_number="")
                self.assertEqual(self.shown(form, "domain_number"), [offered.get(profile, "")])
        self.assertEqual(self.shown(self.opened(TimingDomain), "domain_number"), [""])

    def test_csv_requires_number(self) -> None:
        """A CSV row without a domain number is refused, whether the cell is empty or the column is missing."""
        row = {"name": "Metro", **self.domain_fields()}
        self.assert_import_refused(
            TimingDomain, {**row, "domain_number": ""}, errors=["Record 1 domain_number: This field is required."]
        )
        del row["domain_number"]
        errors = self.import_rows(TimingDomain, row)
        self.assertEqual(len(errors), 1)
        self.assertIn("domain_number", errors[0])
        self.assertFalse(TimingDomain.objects.exists())

    def test_profile_change_reloads_form(self) -> None:
        """A reload keeps what the user has entered and answers with the fields of the form only."""
        form = self.reloaded(
            TimingDomain,
            name="Metro",
            profile=ProfileChoices.G8275_2,
            transport=TransportChoices.UDP_IPV6,
            delay_mechanism=DelayMechanismChoices.E2E,
            synce_option=SynceOptionChoices.OPTION_2,
            description="North",
        )
        self.assertFalse(form.is_bound)
        self.assertEqual(self.shown(form, "name", "description"), ["Metro", "North"])
        for name, value in (
            ("profile", "g8275-2"),
            ("transport", "udp-ipv6"),
            ("delay_mechanism", "e2e"),
            ("synce_option", "option-2"),
        ):
            self.assertEqual(self.selected(form, name), [value])

    def test_typed_number_kept_on_reload(self) -> None:
        """A number that is no default of a profile stays, also zero; a default of another profile is replaced."""
        for typed, expected in (("30", "30"), ("0", "0"), ("240", "240"), ("24", "44"), ("4", "44"), ("44", "44")):
            with self.subTest(typed=typed):
                form = self.reloaded(TimingDomain, profile=ProfileChoices.G8275_2, domain_number=typed)
                self.assertEqual(self.shown(form, "domain_number"), [expected])
        for typed in ("24", "44", "4", "30", ""):
            with self.subTest(typed=typed, profile="without a default"):
                form = self.reloaded(TimingDomain, profile=ProfileChoices.ENTERPRISE, domain_number=typed)
                self.assertEqual(self.shown(form, "domain_number"), [typed])

    def test_domain_form_reload_widget(self) -> None:
        """The profile, and no other field, loads the form again on the add and the edit page."""
        for form in (self.opened(TimingDomain), self.opened(TimingDomain, self.make_domain())):
            self.assert_reloads(form, "profile")
            others = [name for name in form.fields if name != "profile" and RELOAD[2] in str(form[name])]
            self.assertEqual(others, [])

    def test_reload_offers_number_and_limits(self) -> None:
        """A reload with G.8275.1 offers the number and both limits together, and the offer can be saved."""
        sent = self.values(domain_number="")
        form = self.reloaded(TimingDomain, **sent)
        offered = self.shown(form, "domain_number", *self.LIMITS)
        self.assertEqual(offered, ["24", "1100", "200"])
        sent.update(zip(("domain_number", *self.LIMITS), offered, strict=True))
        self.assertEqual(self.sent(TimingDomain, **sent), {})
        stored = TimingDomain.objects.values_list("domain_number", *self.LIMITS)
        self.assertEqual(list(stored), [(24, 1100, 200)])

    def test_edit_form_offers_number_on_profile_change(self) -> None:
        """The edit form offers the number of a new profile, and of the stored profile when the user goes back."""
        domain = self.make_domain()
        for profile, number, expected in (
            (ProfileChoices.G8275_2, "24", "44"),
            (ProfileChoices.G8275_1, "44", "24"),
            (ProfileChoices.G8275_2, "", "44"),
            (ProfileChoices.G8275_2, "30", "30"),
            (ProfileChoices.ENTERPRISE, "24", "24"),
        ):
            with self.subTest(profile=profile, number=number):
                form = self.reloaded(TimingDomain, domain, profile=profile, domain_number=number)
                self.assertEqual(self.shown(form, "domain_number"), [expected])

    def test_edit_form_opened_keeps_stored_number(self) -> None:
        """An edit form that is only opened shows the stored number, also when it is a default of another profile."""
        for name, number in (("One", 24), ("Two", 44), ("Three", 7)):
            domain = self.make_domain(name, ProfileChoices.IEEE1588_E2E, domain_number=number)
            self.assertEqual(self.shown(self.opened(TimingDomain, domain), "domain_number"), [str(number)])
        domain = self.make_domain("Four", domain_number=30)
        self.assertEqual(self.shown(self.opened(TimingDomain, domain), "domain_number"), ["30"])

    def test_offers_1100_200(self) -> None:
        """The add form offers the two limits for G.8275.1 only; another profile is saved with both empty."""
        for profile in ProfileChoices.values():
            with self.subTest(profile=profile):
                form = self.reloaded(TimingDomain, profile=profile, network_limit_ns="", dynamic_allowance_ns="")
                expected = ["1100", "200"] if profile == ProfileChoices.G8275_1 else ["", ""]
                self.assertEqual(self.shown(form, *self.LIMITS), expected)
        self.assertEqual(self.shown(self.opened(TimingDomain), *self.LIMITS), ["", ""])
        self.assertEqual(self.sent(TimingDomain, **self.values(ProfileChoices.G8275_2)), {})
        self.assertEqual(list(TimingDomain.objects.values_list(*self.LIMITS)), [(None, None)])

    def test_hand_entered_limits(self) -> None:
        """Limits of 600 and 100 ns survive a reload and are saved."""
        limits = {"network_limit_ns": "600", "dynamic_allowance_ns": "100"}
        self.assertEqual(self.shown(self.reloaded(TimingDomain, **self.values(**limits)), *self.LIMITS), ["600", "100"])
        self.assertEqual(self.sent(TimingDomain, **self.values(**limits)), {})
        self.assertEqual(list(TimingDomain.objects.values_list(*self.LIMITS)), [(600, 100)])

    def test_edit_form_offers_nothing(self) -> None:
        """The edit form never fills or empties the limits, opened or loaded again."""
        empty = self.make_domain("Empty")
        self.assertEqual(self.shown(self.opened(TimingDomain, empty), *self.LIMITS), ["", ""])
        form = self.reloaded(TimingDomain, empty, **self.values(name="Empty"))
        self.assertEqual(self.shown(form, *self.LIMITS), ["", ""])
        filled = self.make_domain("Filled", network_limit_ns=1100, dynamic_allowance_ns=200)
        limits = {"network_limit_ns": "1100", "dynamic_allowance_ns": "200"}
        form = self.reloaded(TimingDomain, filled, profile=ProfileChoices.G8275_2, **limits)
        self.assertEqual(self.shown(form, *self.LIMITS), ["1100", "200"])

    def test_offer_withdrawn_on_profile_change(self) -> None:
        """A change away from G.8275.1 empties 1100 and 200 together and leaves every other pair."""
        for profile in ProfileChoices.values():
            if profile != ProfileChoices.G8275_1:
                with self.subTest(profile=profile):
                    form = self.reloaded(
                        TimingDomain, profile=profile, network_limit_ns="1100", dynamic_allowance_ns="200"
                    )
                    self.assertEqual(self.shown(form, *self.LIMITS), ["", ""])
        for pair in (["600", "100"], ["1100", "100"], ["600", "200"], ["1100", ""], ["", "200"]):
            with self.subTest(pair=pair):
                limits = dict(zip(self.LIMITS, pair, strict=True))
                form = self.reloaded(TimingDomain, profile=ProfileChoices.G8275_2, **limits)
                self.assertEqual(self.shown(form, *self.LIMITS), pair)

    def test_no_offer_when_one_limit_is_filled(self) -> None:
        """One filled limit is the choice of the user, so the other one is not offered."""
        for pair in (["600", ""], ["", "100"], ["1100", ""], ["", "200"]):
            with self.subTest(pair=pair):
                form = self.reloaded(TimingDomain, **self.values(**dict(zip(self.LIMITS, pair, strict=True))))
                self.assertEqual(self.shown(form, *self.LIMITS), pair)

    def test_copied_domain_hands_over_its_limits(self) -> None:
        """Clone and Create & Add Another open the add form with the limits of the domain, empty or not."""
        for number, limits in enumerate((["", ""], ["1100", "200"], ["600", "100"])):
            name = f"Metro {number}"
            sent = self.values(name=name, **dict(zip(self.LIMITS, limits, strict=True)))
            answer = self.client.post(self.path(TimingDomain), {**sent, "_addanother": ""}, follow=True)
            domain = TimingDomain.objects.get(name=name)
            for way, response in (("add another", answer), ("clone", self.client.get(CloneObject.get_url(domain)))):
                with self.subTest(limits=limits, way=way):
                    form = response.context["form"]
                    self.assertFalse(form.is_bound)
                    self.assertEqual(self.selected(form, "profile"), [ProfileChoices.G8275_1])
                    self.assertEqual(self.shown(form, "domain_number", *self.LIMITS), ["24", *limits])

    def test_copied_values_belong_to_their_profile(self) -> None:
        """The copied number and limits hold for the profile they came with; another profile offers its defaults."""
        first, second, third = ProfileChoices.G8275_1, ProfileChoices.G8275_2, ProfileChoices.ENTERPRISE
        empty, offer = ["", ""], ["1100", "200"]
        for case, came_with, copied, profile, before, after in (
            ("back at the profile", first, ["30", *empty], first, ["44", *empty], ["30", *empty]),
            ("back, with limits", first, ["24", "600", "100"], first, ["44", *empty], ["24", "600", "100"]),
            ("back, without a default", third, ["24", *empty], third, ["44", *empty], ["24", *empty]),
            ("back, offer withdrawn", second, ["44", *empty], second, ["24", *offer], ["44", *empty]),
            ("back, typed values", first, ["30", *empty], first, ["31", "600", "100"], ["31", "600", "100"]),
            ("other profile", first, ["24", *empty], second, ["24", *empty], ["44", *empty]),
            ("other profile, with limits", first, ["24", *offer], second, ["24", *offer], ["44", *empty]),
            ("other profile, number fits", third, ["24", *empty], first, ["24", *empty], ["24", *offer]),
            ("first profile with a budget", second, ["44", *empty], first, ["44", *empty], ["24", *offer]),
        ):
            with self.subTest(case=case):
                names = ("domain_number", *self.LIMITS)
                address = "&".join(f"{name}={value}" for name, value in zip(names, copied, strict=True))
                form = self.reloaded(
                    TimingDomain,
                    opened_with=f"?profile={came_with}&{address}",
                    profile=profile,
                    **dict(zip(names, before, strict=True)),
                )
                self.assertEqual(self.shown(form, *names), after)

    def test_edit_form_ignores_the_address_of_the_page(self) -> None:
        """The edit form offers the default number of the profile, whatever the address of the page names."""
        domain = self.make_domain()
        form = self.reloaded(
            TimingDomain,
            domain,
            opened_with="?profile=g8275-1&domain_number=30&network_limit_ns=600&dynamic_allowance_ns=100",
            profile=ProfileChoices.G8275_1,
            domain_number="",
            network_limit_ns="",
            dynamic_allowance_ns="",
        )
        self.assertEqual(self.shown(form, "domain_number", *self.LIMITS), ["24", "", ""])

    def test_plain_address_with_a_profile_offers_the_limits(self) -> None:
        """An address that names the profile alone still gets the number and both limits."""
        form = self.opened(TimingDomain, profile=ProfileChoices.G8275_1)
        self.assertEqual(self.shown(form, "domain_number", *self.LIMITS), ["24", "1100", "200"])

    def test_sent_form_is_judged_as_it_is(self) -> None:
        """Sending the form offers nothing: an empty number is refused and shown empty."""
        errors = self.sent(TimingDomain, **self.values(domain_number=""))
        self.assertEqual(errors, {"domain_number": ["This field is required."]})
        form = TimingDomainForm(self.values(domain_number=""), initial={"profile": ProfileChoices.G8275_1})
        self.assertEqual(self.shown(form, "domain_number", *self.LIMITS), ["", "", ""])


class ClockFormTest(FormCases):
    """The add and edit forms of a clock."""

    ATTRIBUTES = ("clock_accuracy", "offset_scaled_log_variance")
    INVALID = "Enter a whole number in decimal or with 0x, for example 33 or 0x21."

    def test_hex_and_decimal_accepted(self) -> None:
        """Both notations are stored as the number, shown with 0x, and judged by the bounds of the field."""
        domain = self.make_domain("IEEE", ProfileChoices.IEEE1588_E2E)
        clock = self.make_clock(domain, "Clock", RoleChoices.BOUNDARY)
        sent = {"device": clock.device_id, "domain": domain.pk, "status": "planned", "role": "boundary"}
        for accuracy, variance, stored in (
            ("0x21", "0x4E5D", (33, 20061)),
            ("33", "20061", (33, 20061)),
            ("0Xfe", "0Xffff", (254, 65535)),
            ("0", "0x0", (0, 0)),
            ("255", "65535", (255, 65535)),
            ("", "", (None, None)),
        ):
            with self.subTest(accuracy=accuracy):
                values = dict(zip(self.ATTRIBUTES, (accuracy, variance), strict=True))
                self.assertEqual(self.sent(ClockNode, clock, **sent, **values), {})
                self.assertEqual(ClockNode.objects.values_list(*self.ATTRIBUTES).get(), stored)
        too_high = "Ensure this value is less than or equal to {}."
        too_low = "Ensure this value is greater than or equal to 0."
        for accuracy, variance, messages in (
            ("0x100", "0x10000", (too_high.format(255), too_high.format(65535))),
            ("256", "65536", (too_high.format(255), too_high.format(65535))),
            ("-1", "-1", (too_low, too_low)),
            ("21h", "0x", (self.INVALID, self.INVALID)),
            ("0xZZ", "FE", (self.INVALID, self.INVALID)),
            *((text, text, (self.INVALID, self.INVALID)) for text in UNREADABLE_NUMBERS),
        ):
            with self.subTest(accuracy=accuracy):
                values = dict(zip(self.ATTRIBUTES, (accuracy, variance), strict=True))
                errors = self.sent(ClockNode, clock, **sent, **values)
                self.assertEqual(errors, {name: [text] for name, text in zip(self.ATTRIBUTES, messages, strict=True)})
        clock.clock_accuracy, clock.offset_scaled_log_variance = 5, 0x448D
        self.assertEqual(self.shown(ClockNodeForm(instance=clock), *self.ATTRIBUTES), ["0x05", "0x448D"])

    def test_hex_fields_are_text_inputs(self) -> None:
        """A browser sends what is typed into the two fields, because they are text inputs."""
        clock = self.make_clock(self.make_domain(), "Clock", RoleChoices.T_BC)
        for form in (self.opened(ClockNode), self.opened(ClockNode, clock)):
            for name in self.ATTRIBUTES:
                self.assertIs(type(form.fields[name].widget), TextInput)
                self.assertIn('type="text"', str(form[name]))
            self.assertIn('type="number"', str(form["clock_class"]))

    def test_bulk_edit_hex_fields_are_text_inputs(self) -> None:
        """The bulk edit form has text inputs for the two fields as well."""
        form = ClockNodeBulkEditForm()
        for name in self.ATTRIBUTES:
            self.assertIn('type="text"', str(form[name]))
        self.assertIn('type="number"', str(form["clock_class"]))

    def test_rejected_text_shown_as_typed(self) -> None:
        """A form that is shown again after an error holds what the user has typed."""
        form = ClockNodeForm({"clock_accuracy": "0x1ff", "offset_scaled_log_variance": "33"})
        self.assertEqual(self.shown(form, *self.ATTRIBUTES), ["0x1ff", "33"])


class ClockBulkEditFormTest(FormCases):
    """The bulk edit form of clocks."""

    def test_hex_accepted(self) -> None:
        """A bulk edit takes both notations, empties a value on request and refuses what is out of range."""
        domain = self.make_domain("IEEE", ProfileChoices.IEEE1588_E2E)
        clocks = [self.make_clock(domain, name, RoleChoices.BOUNDARY, clock_accuracy=1) for name in ("A", "B")]
        ids = [clock.pk for clock in clocks]

        def edited(**values: Any) -> list[tuple[Any, Any]]:
            """Send the bulk edit form and return the two attributes of both clocks."""
            self.client.post(self.page(ClockNode, "bulk_edit"), {"pk": ids, "_apply": "1", **values})
            return list(ClockNode.objects.order_by("pk").values_list("clock_accuracy", "offset_scaled_log_variance"))

        self.assertEqual(edited(clock_accuracy="0x21", offset_scaled_log_variance="20061"), [(33, 20061)] * 2)
        self.assertEqual(edited(clock_accuracy="34", offset_scaled_log_variance="0x4932"), [(34, 18738)] * 2)
        for text in ("0x100", *UNREADABLE_NUMBERS):
            self.assertEqual(edited(clock_accuracy=text), [(34, 18738)] * 2, text)
        self.assertEqual(edited(_nullify="clock_accuracy"), [(None, 18738)] * 2)
        form = ClockNodeBulkEditForm({"pk": ids, "clock_accuracy": "0x100"})
        self.assertEqual(form.errors["clock_accuracy"], ["Ensure this value is less than or equal to 255."])

    def test_every_field_can_be_changed(self) -> None:
        """Each bulk edit form changes the stored values of all chosen rows, both values of a boolean included."""
        domain = self.make_domain(
            "IEEE", ProfileChoices.IEEE1588_E2E, transport=TransportChoices.UDP_IPV4, synce_option="option-1"
        )
        upstream = self.make_port(self.make_clock(domain, "A", RoleChoices.BOUNDARY))
        port = self.make_port(self.make_clock(domain, "B", RoleChoices.BOUNDARY))
        source = self.make_source(port, upstream)
        ordinary = self.make_clock(domain, "C", RoleChoices.ORDINARY)
        cases: tuple[tuple[Any, dict[str, Any], dict[str, Any]], ...] = (
            (domain, {"domain_number": 9, "description": "New"}, {"domain_number": 9, "description": "New"}),
            (ordinary, {"slave_only": "true"}, {"slave_only": True}),
            (ordinary, {"slave_only": "false", "status": "decommissioning"}, {"slave_only": False}),
            (upstream, {"master_only": "true"}, {"master_only": True}),
            (upstream, {"master_only": "false"}, {"master_only": False}),
            (
                upstream,
                {"synce_enabled": "true", "synce_ql_out": "prc", "delay_asymmetry_ns": "-15"},
                {"synce_enabled": True, "synce_ql_out": "prc", "delay_asymmetry_ns": -15},
            ),
            (source, {"rank": 3, "link_time_error_ns": 0}, {"rank": 3, "link_time_error_ns": 0}),
            (source, {"_nullify": "link_time_error_ns"}, {"rank": 3, "link_time_error_ns": None}),
        )
        for row, sent, stored in cases:
            with self.subTest(model=type(row).__name__, sent=sent):
                response = self.client.post(self.page(row, "bulk_edit"), {"pk": [row.pk], "_apply": "1", **sent})
                self.assertEqual(response.status_code, 302)
                row.refresh_from_db()
                self.assertEqual({name: getattr(row, name) for name in stored}, stored)


class RuleMessageTest(FormCases):
    """What a rule says is shown by every form, also when the form has no such field."""

    def test_edit_forms_show_message_at_field(self) -> None:
        """An edit form shows the message at the field the rule names, and stores nothing."""
        plan = self.make_ring(self.make_domain("Ring"))
        port, source, clock = plan.sources[2, 1].port, plan.sources[2, 1], plan.clocks[1]
        single = self.make_clock(plan.domain, "Single", RoleChoices.T_TSC)
        self.make_port(single, "eth1")
        free = self.make_port(clock, "free")
        sent_port = {"interface": port.interface_id, "master_only": "False"}
        sent_source = {"clock": clock.pk, "rank": 1, "port": port.pk, "upstream": source.upstream_id}
        sent_clock = {"device": clock.device_id, "domain": plan.domain.pk, "status": "planned", "role": "t-bc"}
        for row, sent, name in (
            (port, {**sent_port, "clock": clock.pk, "master_only": "True"}, "master_only"),
            (port, {**sent_port, "clock": plan.gm.pk}, "clock"),
            (port, {**sent_port, "clock": clock.pk, "interface": free.interface_id}, "interface"),
            (free, {**sent_port, "clock": single.pk, "interface": free.interface_id}, "interface"),
            (source, {**sent_source, "clock": plan.gm.pk}, "clock"),
            (source, {**sent_source, "rank": 2}, "rank"),
            (source, {**sent_source, "port": source.upstream_id}, "port"),
            (source, {**sent_source, "upstream": free.pk}, "upstream"),
            (clock, {**sent_clock, "slave_only": "on"}, "slave_only"),
            (clock, {**sent_clock, "role": "boundary"}, "role"),
            (clock, {**sent_clock, "device": single.device_id}, "device"),
        ):
            with self.subTest(model=type(row).__name__, name=name):
                before = type(row).objects.filter(pk=row.pk).values().get()
                errors = self.sent(type(row), row, **sent)
                self.assertEqual(list(errors), [name])
                self.assertEqual(type(row).objects.filter(pk=row.pk).values().get(), before)

    def test_bulk_edit_shows_message_without_field(self) -> None:
        """A bulk edit that a rule refuses for a field the form lacks shows the message and changes no row."""
        plan = self.make_ring(self.make_domain("Ring"))
        primary, fallback = plan.sources[2, 1], plan.sources[2, 2]
        TimingSource.objects.filter(pk=primary.pk).update(rank=3)
        response = self.client.post(
            self.page(TimingSource, "bulk_edit"), {"pk": [fallback.pk], "_apply": "1", "rank": 1}
        )
        errors = response.context["form"].non_field_errors()
        self.assertEqual(len(errors), 1)
        self.assertIn("would close a loop", errors[0])
        self.assertContains(response, "would close a loop")
        fallback.refresh_from_db()
        self.assertEqual(fallback.rank, 2)


class PortFormTest(FormCases):
    """The add and edit forms of a timing port."""

    def make_clock_per_role(self) -> dict[str, ClockNode]:
        """Create one clock for each role."""
        clocks = {}
        for profile in (
            ProfileChoices.G8275_1,
            ProfileChoices.G8275_2,
            ProfileChoices.G8265_1,
            ProfileChoices.ENTERPRISE,
        ):
            domain = self.make_domain(profile, profile)
            for role in RoleChoices.values():
                if role not in clocks and role in self.roles(profile):
                    clocks[role] = self.make_clock(domain, f"{profile} {role}", role)
        self.assertEqual(set(clocks), set(RoleChoices.values()))
        return clocks

    @staticmethod
    def roles(profile: str) -> tuple[str, ...]:
        """Return the roles of a profile."""
        return {
            ProfileChoices.G8275_1: ("t-gm", "t-bc", "t-tsc", "t-tc"),
            ProfileChoices.G8275_2: ("t-bc-p", "t-bc-a", "t-tsc-p", "t-tsc-a"),
            ProfileChoices.G8265_1: ("packet-master", "packet-slave"),
            ProfileChoices.ENTERPRISE: ("grandmaster", "ordinary", "boundary", "transparent"),
        }[profile]

    def test_add_form_refuses_without_master_only(self) -> None:
        """The add form is not saved without yes or no, and it saves either answer."""
        clock = self.make_clock(self.make_domain(), "Clock", RoleChoices.T_BC)
        for number, (answer, stored) in enumerate((("True", True), ("False", False))):
            interface = self.make_interface(clock.device, f"eth{number}")
            sent = {"clock": clock.pk, "interface": interface.pk}
            for missing in ({}, {"master_only": ""}):
                self.assertEqual(self.sent(TimingPort, **sent, **missing), {"master_only": ["This field is required."]})
            self.assertFalse(TimingPort.objects.filter(interface=interface).exists())
            self.assertEqual(self.sent(TimingPort, **sent, master_only=answer), {})
            self.assertIs(TimingPort.objects.get(interface=interface).master_only, stored)

    def test_master_only_offered_per_role(self) -> None:
        """The add form offers yes for a T-GM and a packet master, no answer for boundary clocks, and else no."""
        yes = {"t-gm", "packet-master"}
        open_question = {"t-bc", "t-bc-p", "t-bc-a", "boundary"}
        for role, clock in self.make_clock_per_role().items():
            with self.subTest(role=role):
                expected = ["True"] if role in yes else [] if role in open_question else ["False"]
                for form in (self.opened(TimingPort, clock=clock.pk), self.reloaded(TimingPort, clock=clock.pk)):
                    self.assertEqual(self.selected(form, "master_only"), expected)
        self.assertEqual(self.selected(self.opened(TimingPort), "master_only"), [])

    def test_clock_change_reloads_and_resets(self) -> None:
        """A change of the clock loads the form again and sets master_only to the offer for the new clock."""
        self.assert_reloads(self.opened(TimingPort), "clock")
        clocks = self.make_clock_per_role()
        for role, before, after in (
            (RoleChoices.T_GM, "False", ["True"]),
            (RoleChoices.T_TSC, "True", ["False"]),
            (RoleChoices.T_BC, "True", []),
            (RoleChoices.T_BC, "False", []),
        ):
            with self.subTest(role=role, before=before):
                form = self.reloaded(TimingPort, clock=clocks[role].pk, master_only=before, delay_asymmetry_ns="12")
                self.assertEqual(self.selected(form, "master_only"), after)
                self.assertEqual(self.shown(form, "delay_asymmetry_ns"), ["12"])
                self.assertEqual(self.selected(form, "clock"), [str(clocks[role].pk)])
        form = self.reloaded(TimingPort, clock="", master_only="True")
        self.assertEqual(self.selected(form, "master_only"), [])

    def test_copied_port_hands_over_master_only(self) -> None:
        """Clone and Create & Add Another open the add form with the value of the port, yes as well as no."""
        clocks = self.make_clock_per_role()
        for role, stored in (
            (RoleChoices.T_GM, True),
            (RoleChoices.T_GM, False),
            (RoleChoices.T_BC, True),
            (RoleChoices.T_BC, False),
        ):
            clock = clocks[role]
            interface = self.make_interface(clock.device, f"new{stored}")
            sent = {"clock": clock.pk, "interface": interface.pk, "master_only": str(stored)}
            answer = self.client.post(self.path(TimingPort), {**sent, "_addanother": ""}, follow=True)
            port = TimingPort.objects.get(interface=interface)
            self.assertIs(port.master_only, stored)
            for way, response in (("add another", answer), ("clone", self.client.get(CloneObject.get_url(port)))):
                with self.subTest(role=role, stored=stored, way=way):
                    form = response.context["form"]
                    self.assertFalse(form.is_bound)
                    self.assertEqual(self.selected(form, "clock"), [str(clock.pk)])
                    self.assertEqual(self.selected(form, "master_only"), [str(stored)])

    def test_only_yes_or_no_is_handed_over(self) -> None:
        """An address or initial data with yes or no wins over the offer; an empty or unknown text does not."""
        clock = self.make_clock_per_role()[RoleChoices.T_GM]
        for given, expected in (("False", "False"), ("True", "True"), ("", "True"), ("None", "True"), ("x", "True")):
            with self.subTest(given=given):
                form = self.opened(TimingPort, clock=clock.pk, master_only=given)
                self.assertEqual(self.selected(form, "master_only"), [expected])
        for answer in (True, False):
            with self.subTest(answer=answer):
                form = TimingPortForm(initial={"clock": clock, "master_only": answer})
                self.assertEqual(self.selected(form, "master_only"), [str(answer)])

    def test_copied_value_belongs_to_its_clock(self) -> None:
        """The copied value holds for the clock it came with; the role of another clock decides again."""
        clocks = self.make_clock_per_role()
        master, boundary, slave = (clocks[role] for role in (RoleChoices.T_GM, RoleChoices.T_BC, RoleChoices.T_TSC))
        other_boundary = self.make_clock(boundary.domain, "Other T-BC", RoleChoices.T_BC)
        for case, opened_with, clock, before, after in (
            ("back at the clock", f"?clock={master.pk}&master_only=False", master, "", ["False"]),
            ("back from an offer", f"?clock={boundary.pk}&master_only=True", boundary, "False", ["True"]),
            ("back, nothing copied", f"?clock={master.pk}&master_only=", master, "False", ["True"]),
            ("other clock, same role", f"?clock={boundary.pk}&master_only=True", other_boundary, "True", []),
            ("other clock, role says yes", f"?clock={boundary.pk}&master_only=False", master, "False", ["True"]),
            ("other clock, role says no", f"?clock={boundary.pk}&master_only=True", slave, "True", ["False"]),
            ("address without a clock", "?master_only=False", master, "False", ["True"]),
        ):
            with self.subTest(case=case):
                form = self.reloaded(TimingPort, opened_with=opened_with, clock=clock.pk, master_only=before)
                self.assertEqual(self.selected(form, "master_only"), after)
        form = self.reloaded(
            TimingPort, opened_with=f"?clock={master.pk}&master_only=False", clock="", master_only="False"
        )
        self.assertEqual(self.selected(form, "master_only"), [])

    def test_edit_form_keeps_stored_value(self) -> None:
        """The edit form shows the stored value, and after a reload what the user has entered."""
        clocks = self.make_clock_per_role()
        for role, stored in ((RoleChoices.T_GM, False), (RoleChoices.T_BC, True), (RoleChoices.T_BC, False)):
            port = self.make_port(clocks[role], f"eth{stored}", master_only=stored)
            with self.subTest(role=role, stored=stored):
                self.assertEqual(self.selected(self.opened(TimingPort, port), "master_only"), [str(stored)])
                for entered in ("True", "False"):
                    form = self.reloaded(TimingPort, port, clock=clocks["grandmaster"].pk, master_only=entered)
                    self.assertEqual(self.selected(form, "master_only"), [entered])

    @staticmethod
    def offered(form: Any, name: str) -> list[str]:
        """Return the values a selection offers, without the empty one."""
        return [value for value, _label in form.fields[name].choices if value]

    def test_quality_levels_of_the_domain_offered(self) -> None:
        """With a clock, the form offers the levels of its domain's option, and none without that option."""
        fields = ("synce_ql_out", "synce_ql_in_expected")
        every = QualityLevelChoices.values()
        for option in (*SynceOptionChoices.values(), None):
            domain = self.make_domain(f"Domain {option}", synce_option=option)
            clock = self.make_clock(domain, f"Clock {option}", RoleChoices.T_BC)
            levels = list(QUALITY_LEVELS[option]) if option else []
            for form in (self.opened(TimingPort, clock=clock.pk), self.reloaded(TimingPort, clock=clock.pk)):
                for name in fields:
                    with self.subTest(option=option, name=name):
                        self.assertCountEqual(self.offered(form, name), levels)
                        self.assertEqual(form.fields[name].choices[0][0], "")
                        reason = "No level can be chosen, because the domain of the clock has no SyncE option."
                        self.assertEqual(str(form.fields[name].help_text) == reason, option is None)
        for name in fields:
            self.assertCountEqual(self.offered(self.opened(TimingPort), name), every)

    def test_stored_quality_level_stays(self) -> None:
        """A stored level of another option can still be selected, and a wrong sent one gets the words of the rule."""
        domain = self.make_domain("Metro", synce_option=SynceOptionChoices.OPTION_1)
        clock = self.make_clock(domain, "Clock", RoleChoices.T_BC)
        port = self.make_port(clock, "eth1", synce_enabled=True, synce_ql_out=QualityLevelChoices.PRC)
        TimingDomain.objects.filter(pk=domain.pk).update(synce_option=SynceOptionChoices.OPTION_2)
        form = self.opened(TimingPort, port)
        self.assertEqual(self.selected(form, "synce_ql_out"), [QualityLevelChoices.PRC])
        self.assertNotIn(QualityLevelChoices.PRC, self.offered(form, "synce_ql_in_expected"))
        self.assertNotIn(QualityLevelChoices.SSU_A, self.offered(form, "synce_ql_out"))
        TimingDomain.objects.filter(pk=domain.pk).update(synce_option=None)
        form = self.opened(TimingPort, port)
        self.assertEqual(self.offered(form, "synce_ql_out"), [QualityLevelChoices.PRC])
        self.assertEqual(self.offered(form, "synce_ql_in_expected"), [])
        TimingDomain.objects.filter(pk=domain.pk).update(synce_option=SynceOptionChoices.OPTION_2)
        errors = self.sent(
            TimingPort,
            clock=clock.pk,
            interface=self.make_interface(clock.device, "eth2").pk,
            master_only="False",
            synce_enabled="on",
            synce_ql_out=QualityLevelChoices.SSU_A,
        )
        self.assertEqual(list(errors), ["synce_ql_out"])
        self.assertNotIn("Select a valid choice", errors["synce_ql_out"][0])

    def test_interfaces_and_addresses_of_the_chassis_listed(self) -> None:
        """The selections list the interfaces and addresses of all members, in the address family of the transport."""
        devices = [self.make_device(name) for name in ("Member 1", "Member 2")]
        self.make_chassis("Stack", *devices)
        clock = self.make_clock(self.make_domain("UDP", ProfileChoices.G8275_2), devices[1], RoleChoices.T_BC_P)
        members = sorted(device.pk for device in devices)
        for form in (TimingPortForm(initial={"clock": str(clock.pk)}), TimingPortForm({"clock": str(clock.pk)})):
            interface = form.fields["interface"].widget.static_params
            address = form.fields["ip_address"].widget.static_params
            self.assertEqual(sorted(interface["device_id"]), members)
            self.assertEqual(sorted(address["device_id"]), members)
            self.assertEqual(address["family"], [4])
        self.assertEqual(TimingPortForm().fields["interface"].widget.static_params, {})


class EmptyChoiceTest(FormCases):
    """What a selection shows as long as nothing is chosen."""

    def test_same_words_in_every_form(self) -> None:
        """The empty choice has the same words in every form, except yes or no in a bulk edit, which is NetBox's."""
        forms = {
            **{form.__name__: form() for form in (TimingDomainForm, ClockNodeForm, TimingPortForm, TimingSourceForm)},
            **{
                form.__name__: form()
                for form in (
                    TimingDomainBulkEditForm,
                    ClockNodeBulkEditForm,
                    TimingPortBulkEditForm,
                    TimingSourceBulkEditForm,
                    TimingDomainFilterForm,
                    ClockNodeFilterForm,
                    TimingPortFilterForm,
                    TimingSourceFilterForm,
                )
            },
            "FailureForm": FailureForm(clocks=[]),
        }
        found = {}
        for form_name, form in forms.items():
            for name in form.fields:
                for value, label in re.findall(r'<option value="([^"]*)"[^>]*>([^<]*)</option>', str(form[name])):
                    if value == "" or not re.search(r"\w", label):
                        found[form_name, name] = label
        unchanged = {
            ("ClockNodeBulkEditForm", "slave_only"),
            ("TimingPortBulkEditForm", "master_only"),
            ("TimingPortBulkEditForm", "synce_enabled"),
        }
        self.assertEqual({place for place, label in found.items() if label != str(BLANK_CHOICE_LABEL)}, unchanged)
        for place in (
            ("TimingPortForm", "master_only"),
            ("TimingPortBulkEditForm", "synce_ql_out"),
            ("ClockNodeFilterForm", "slave_only"),
            ("FailureForm", "clock"),
        ):
            self.assertIn(place, found)

    def test_unchanged_in_bulk_edit(self) -> None:
        """A yes-or-no field in a bulk edit is NetBox's own: dashes stand for no change and are shown at first."""
        port, clock = TimingPortBulkEditForm(), ClockNodeBulkEditForm()
        for form, name in ((port, "master_only"), (port, "synce_enabled"), (clock, "slave_only")):
            with self.subTest(name=name):
                html = str(form[name])
                self.assertEqual(
                    re.findall(r'<option value="([^"]*)"[^>]*>([^<]*)</option>', html),
                    [("1", "---------"), ("2", "Yes"), ("3", "No")],
                )
                self.assertNotIn("selected", html)
                for sent, value in (("1", None), ("2", True), ("3", False)):
                    self.assertIs(form.fields[name].widget.value_from_datadict({"m": sent}, {}, "m"), value)


class SourceFormTest(FormCases):
    """The add and edit forms of a timing source."""

    def test_ports_of_clock_and_domain_listed(self) -> None:
        """After the choice of a clock the form lists its ports and, as upstream, those of the other clocks."""
        clock = self.make_clock(self.make_domain(), "Clock", RoleChoices.T_BC)
        self.assert_reloads(self.opened(TimingSource), "clock")
        form = self.reloaded(TimingSource, clock=clock.pk, rank="2")
        self.assertEqual(form.fields["port"].widget.static_params, {"clock_id": [clock.pk]})
        self.assertEqual(
            form.fields["upstream"].widget.static_params,
            {"domain_id": [clock.domain_id], "clock_id__n": [clock.pk]},
        )
        self.assertEqual(self.shown(form, "rank"), ["2"])
        for name in ("port", "upstream"):
            self.assertEqual(TimingSourceForm().fields[name].widget.static_params, {})

    def offered(self, form: Any, name: str) -> list[str]:
        """Return the texts of the rows that a selection offers, read from REST as the browser does."""
        attributes = form[name].field.widget.attrs
        params = {
            param["queryParam"]: param["queryValue"] for param in json.loads(attributes.get("data-static-params", "[]"))
        }
        response = self.client.get(attributes["data-url"], params)
        self.assertEqual(response.status_code, 200)
        return [row["display"] for row in response.json()["results"]]

    def test_own_ports_are_no_upstream(self) -> None:
        """However the clock comes into the form, the upstream ports are those of the other clocks of its domain."""
        plan = self.make_chain(self.make_domain("Metro"), names=("GM", "BC"), roles=("t-gm", "t-bc"))
        clock, source = plan.clocks[1], plan.sources[2, 1]
        self.make_chain(self.make_domain("Rural"), names=("Far",), roles=("t-gm",))
        self.make_port(self.make_clock(self.make_domain("Third"), "Else", RoleChoices.T_BC))
        forms = {
            "chosen": self.reloaded(TimingSource, clock=clock.pk),
            "preselected": self.opened(TimingSource, clock=clock.pk, port=source.port_id),
            "stored": self.opened(TimingSource, source),
            "refused": self.client.post(self.path(TimingSource), {"clock": clock.pk}).context["form"],
            "quick add": self.opened(TimingSource, _quickadd="True", clock=clock.pk),
            "refused quick add": self.client.post(
                f"{self.path(TimingSource)}?_quickadd=True", {"_quickadd": "", "quickadd-clock": clock.pk}
            ).context["form"],
        }
        for way, form in forms.items():
            with self.subTest(way=way):
                self.assertEqual(self.offered(form, "upstream"), ["GM (Metro) down"])
        self.assertIn("BC (Metro) up", self.offered(self.opened(TimingSource), "upstream"))
        self.assertEqual(self.selected(forms["stored"], "upstream"), [str(source.upstream_id)])

    def test_ports_chosen_before_the_clock_changed(self) -> None:
        """A port that the form no longer offers is emptied when the clock changes; one that still fits stays."""
        plan = self.make_chain(self.make_domain("Metro"), names=("GM", "BC"), roles=("t-gm", "t-bc"))
        far = self.make_port(self.make_clock(self.make_domain("Rural"), "Far", RoleChoices.T_BC))
        source = plan.sources[2, 1]
        up, down = source.port, source.upstream
        cases = {
            "both fit": (plan.clocks[1], up, down, [str(up.pk)], [str(down.pk)]),
            "both are of the other clock": (plan.gm, up, down, [], []),
            "upstream of the clock itself": (plan.clocks[1], up, up, [str(up.pk)], []),
            "upstream of another domain": (plan.clocks[1], up, far, [str(up.pk)], []),
        }
        for case, (clock, port, upstream, kept_port, kept_upstream) in cases.items():
            values = {"clock": clock.pk, "port": port.pk, "upstream": upstream.pk}
            forms = {"reloaded": self.reloaded(TimingSource, **values), "opened": self.opened(TimingSource, **values)}
            for way, form in forms.items():
                with self.subTest(case=case, way=way):
                    self.assertEqual(self.selected(form, "clock"), [str(clock.pk)])
                    self.assertEqual(self.selected(form, "port"), kept_port)
                    self.assertEqual(self.selected(form, "upstream"), kept_upstream)

    def test_interface_chosen_before_the_clock_changed(self) -> None:
        """The add form of a port empties an interface and an address that the new clock does not have."""
        domain = self.make_domain("Metro", profile=ProfileChoices.G8275_2)
        first, second = (self.make_clock(domain, name, RoleChoices.T_BC_P) for name in ("BC1", "BC2"))
        interface = self.make_interface(first.device, "eth9")
        address = self.make_address(interface, "192.0.2.9/24")
        for clock, kept in ((first, [[str(interface.pk)], [str(address.pk)]]), (second, [[], []])):
            values = {"clock": clock.pk, "interface": interface.pk, "ip_address": address.pk}
            forms = {"reloaded": self.reloaded(TimingPort, **values), "opened": self.opened(TimingPort, **values)}
            for way, form in forms.items():
                with self.subTest(clock=clock.device.name, way=way):
                    self.assertEqual([self.selected(form, name) for name in ("interface", "ip_address")], kept)

    def test_stored_row_keeps_what_its_clock_does_not_offer(self) -> None:
        """The edit form keeps the stored choices when the clock changes; saving it then says what is wrong."""
        domain = self.make_domain("Metro", profile=ProfileChoices.G8275_2)
        first, second = (self.make_clock(domain, name, RoleChoices.T_BC_P) for name in ("BC1", "BC2"))
        port = self.make_port(first, "eth9")
        address = self.make_address(port.interface, "192.0.2.9/24")
        values = {"clock": second.pk, "interface": port.interface_id, "ip_address": address.pk}
        form = self.reloaded(TimingPort, port, **values)
        self.assertEqual(self.selected(form, "clock"), [str(second.pk)])
        self.assertEqual(self.selected(form, "interface"), [str(port.interface_id)])
        self.assertEqual(self.selected(form, "ip_address"), [str(address.pk)])
        self.assertIn("interface", self.sent(TimingPort, port, master_only="False", **values))

    def test_edit_form_takes_back_a_port_that_does_not_fit(self) -> None:
        """A port chosen while the clock was empty gives way to the stored one, unless the clock offers it."""
        plan = self.make_chain(self.make_domain("Metro"), names=("GM", "BC"), roles=("t-gm", "t-bc"))
        source = plan.sources[2, 1]
        up, down = source.port, source.upstream
        own = self.make_port(source.clock, "eth9")
        far = self.make_port(self.make_clock(self.make_domain("Rural"), "Far", RoleChoices.T_BC))
        for case, port, upstream, shown_port in (
            ("the stored ones", up, down, up),
            ("another port of the clock", own, down, own),
            ("a port of the other clock", down, down, up),
            ("upstream of the clock itself", up, own, up),
            ("both of another domain", far, far, up),
        ):
            with self.subTest(case=case):
                form = self.reloaded(TimingSource, source, clock=source.clock_id, port=port.pk, upstream=upstream.pk)
                self.assertEqual(self.selected(form, "clock"), [str(source.clock_id)])
                self.assertEqual(self.selected(form, "port"), [str(shown_port.pk)])
                self.assertEqual(self.selected(form, "upstream"), [str(down.pk)])

    def test_stored_address_is_not_lost(self) -> None:
        """An unfit address or interface gives way to the stored one, and saving what is shown keeps that one."""
        domain = self.make_domain("Metro", profile=ProfileChoices.G8275_2)
        first, second = (self.make_clock(domain, name, RoleChoices.T_BC_P) for name in ("BC1", "BC2"))
        interface, foreign = (self.make_interface(clock.device, "eth9") for clock in (first, second))
        stored = self.make_address(interface, "192.0.2.1/24")
        unfit = self.make_address(foreign, "192.0.2.2/24")
        port = self.make_port(first, interface, ip_address=stored)
        chosen = {"interface": foreign.pk, "ip_address": unfit.pk}
        forms = {
            "reloaded": self.reloaded(TimingPort, port, clock=first.pk, **chosen),
            "opened": self.opened(TimingPort, port, **chosen),
        }
        for way, form in forms.items():
            with self.subTest(way=way):
                shown = {name: self.selected(form, name) for name in chosen}
                self.assertEqual(shown, {"interface": [str(interface.pk)], "ip_address": [str(stored.pk)]})
                sent = {name: values[0] for name, values in shown.items()}
                self.assertEqual(self.sent(TimingPort, port, clock=first.pk, master_only="False", **sent), {})
                port.refresh_from_db()
                self.assertEqual((port.interface_id, port.ip_address_id), (interface.pk, stored.pk))

    def test_unfit_choice_gives_way_to_a_stored_one_that_does_not_fit_either(self) -> None:
        """With another clock, an interface and address of a third device give way to the stored ones."""
        domain = self.make_domain("Metro", profile=ProfileChoices.G8275_2)
        first, second, third = (self.make_clock(domain, name, RoleChoices.T_BC_P) for name in ("BC1", "BC2", "BC3"))
        interfaces = [self.make_interface(clock.device, "eth9") for clock in (first, second, third)]
        addresses = [self.make_address(one, f"192.0.2.{number}/24") for number, one in enumerate(interfaces, start=1)]
        port = self.make_port(first, interfaces[0], ip_address=addresses[0])
        for chosen, shown in ((1, 1), (2, 0)):
            values = {"interface": interfaces[chosen].pk, "ip_address": addresses[chosen].pk}
            form = self.reloaded(TimingPort, port, clock=second.pk, **values)
            sent = {name: self.selected(form, name)[0] for name in values}
            with self.subTest(chosen=chosen):
                self.assertEqual(sent, {"interface": str(interfaces[shown].pk), "ip_address": str(addresses[shown].pk)})
        self.assertIn("interface", self.sent(TimingPort, port, clock=second.pk, master_only="False", **sent))
        port.refresh_from_db()
        self.assertEqual((port.clock_id, port.ip_address_id), (first.pk, addresses[0].pk))

    def test_address_of_the_other_ip_version_is_refused_and_not_lost(self) -> None:
        """A clock of a domain with IPv6 empties no IPv4 address of a stored port; saving says what is wrong."""
        profile = ProfileChoices.G8275_2
        first = self.make_clock(self.make_domain("Four", profile=profile), "BC1", RoleChoices.T_BC_P)
        six = self.make_domain("Six", profile=profile, transport=TransportChoices.UDP_IPV6, domain_number=45)
        second = self.make_clock(six, first.device, RoleChoices.T_BC_P)
        interface, other = (self.make_interface(first.device, name) for name in ("eth8", "eth9"))
        stored, sibling = (self.make_address(interface, f"192.0.2.{number}/24") for number in (1, 2))
        elsewhere = self.make_address(other, "192.0.2.3/24")
        port = self.make_port(first, interface, ip_address=stored)
        for case, chosen, shown in (
            ("the stored one", stored, stored),
            ("another one of the stored interface", sibling, sibling),
            ("one of another interface", elsewhere, stored),
        ):
            with self.subTest(case=case):
                form = self.reloaded(TimingPort, port, clock=second.pk, interface=interface.pk, ip_address=chosen.pk)
                self.assertEqual(self.selected(form, "ip_address"), [str(shown.pk)])
                values = {"clock": second.pk, "interface": interface.pk, "ip_address": shown.pk}
                self.assertIn("ip_address", self.sent(TimingPort, port, master_only="False", **values))
                port.refresh_from_db()
                self.assertEqual((port.clock_id, port.ip_address_id), (first.pk, stored.pk))

    def test_unfit_address_of_a_port_without_one_is_emptied(self) -> None:
        """Where no address is stored, one of another device is emptied, because there is nothing to show again."""
        domain = self.make_domain("Metro", profile=ProfileChoices.G8275_2)
        first, second = (self.make_clock(domain, name, RoleChoices.T_BC_P) for name in ("BC1", "BC2"))
        port = self.make_port(first, "eth8")
        foreign = self.make_address(self.make_interface(second.device, "eth9"), "192.0.2.2/24")
        form = self.reloaded(TimingPort, port, clock=first.pk, interface=port.interface_id, ip_address=foreign.pk)
        self.assertEqual(self.selected(form, "ip_address"), [])

    def test_address_of_the_stored_interface_needs_that_interface(self) -> None:
        """Once another interface is shown, a new address of the stored one gives way to the stored address."""
        port = self.make_port(self.make_clock(self.make_domain(), "BC", RoleChoices.T_BC), "eth8")
        other = self.make_interface(port.clock.device, "eth9")
        six = self.make_address(port.interface, "2001:db8::1/64")
        port.ip_address = self.make_address(port.interface, "192.0.2.1/24")
        port.save()
        clock = self.make_clock(self.make_domain("Metro", profile=ProfileChoices.G8275_2), port.clock.device, "t-bc-p")
        for interface, shown in ((port.interface, six), (other, port.ip_address)):
            with self.subTest(interface=interface.name):
                form = self.reloaded(TimingPort, port, clock=clock.pk, interface=interface.pk, ip_address=six.pk)
                self.assertEqual(self.selected(form, "ip_address"), [str(shown.pk)])

    def test_address_of_no_interface_is_emptied(self) -> None:
        """The add form takes back an address that is assigned to nothing, also while no interface is chosen."""
        clock = self.make_clock(self.make_domain(), "BC", RoleChoices.T_BC)
        loose = self.make_address(None, "192.0.2.1/24")
        form = self.reloaded(TimingPort, clock=clock.pk, ip_address=loose.pk)
        self.assertEqual(self.selected(form, "ip_address"), [])

    def test_rows_given_as_objects(self) -> None:
        """A form that is given the chosen rows themselves, not their numbers, empties the same ones."""
        plan = self.make_chain(self.make_domain("Metro"), names=("GM", "BC"), roles=("t-gm", "t-bc"))
        source = plan.sources[2, 1]
        chosen = {"port": source.port, "upstream": source.upstream}
        for clock, kept in ((plan.clocks[1], chosen), (plan.gm, {})):
            with self.subTest(clock=str(clock)):
                form = TimingSourceForm(initial={"clock": clock, **chosen})
                self.assertEqual({name: form.initial[name] for name in chosen if name in form.initial}, kept)

    def test_own_port_is_still_refused(self) -> None:
        """An upstream port of the clock itself that is sent all the same is refused with the reason."""
        clock = self.make_clock(self.make_domain(), "BC", RoleChoices.T_BC)
        port, other = self.make_port(clock, "eth1"), self.make_port(clock, "eth2")
        self.assertEqual(
            self.sent(TimingSource, clock=clock.pk, rank=1, port=port.pk, upstream=other.pk),
            {"upstream": ["The upstream port has to belong to another clock."]},
        )

    def test_stored_clock_is_the_only_one_offered(self) -> None:
        """The edit form offers no other clock and no search window; the add form has both."""
        plan = self.make_chain(self.make_domain("Metro"), names=("GM", "BC"), roles=("t-gm", "t-bc"))
        source = plan.sources[2, 1]
        form = self.opened(TimingSource, source)
        self.assertEqual(self.offered(form, "clock"), ["BC (Metro)"])
        self.assertEqual(self.selected(form, "clock"), [str(source.clock_id)])
        self.assertNotIn("htmx-modal", str(form["clock"]))
        form = self.opened(TimingSource)
        self.assertCountEqual(self.offered(form, "clock"), ["GM (Metro)", "BC (Metro)"])
        self.assertIn("htmx-modal", str(form["clock"]))
        values = {"rank": 1, "port": source.port_id, "upstream": source.upstream_id}
        self.assertEqual(
            self.sent(TimingSource, source, clock=plan.gm.pk, **values),
            {"clock": ["The clock of a source cannot change."]},
        )

    def test_clock_of_a_port_in_use(self) -> None:
        """The form of a port offers other clocks only while no source uses the port, at either end."""
        plan = self.make_chain(self.make_domain("Metro"), names=("GM", "BC"), roles=("t-gm", "t-bc"))
        source, free = plan.sources[2, 1], self.make_port(plan.clocks[1], "free")
        for port, clocks in (
            (source.port, ["BC (Metro)"]),
            (source.upstream, ["GM (Metro)"]),
            (free, ["GM (Metro)", "BC (Metro)"]),
        ):
            with self.subTest(port=str(port)):
                form = self.opened(TimingPort, port)
                self.assertCountEqual(self.offered(form, "clock"), clocks)
                self.assertEqual("htmx-modal" in str(form["clock"]), len(clocks) > 1)
                self.assertEqual(form.fields["clock"].help_text, "It cannot change while a source uses the port")
        self.assertEqual(
            self.opened(TimingPort).fields["clock"].help_text, "The clock that speaks PTP on the interface"
        )

    def test_hidden_clock_is_not_accepted(self) -> None:
        """A clock the user may not view cannot be chosen, and the message does not name it."""
        port = self.make_port(self.make_clock(self.make_domain(), "Secret", RoleChoices.T_BC))
        user = User.objects.create_user(username="planner")
        self.grant(user, "netbox_timing.add_timingsource")
        self.client.force_login(user)
        errors = self.sent(TimingSource, clock=port.clock_id, port=port.pk, upstream=port.pk, rank=1)
        self.assertEqual(set(errors), {"clock", "port", "upstream"})
        self.assertNotIn("Secret", str(errors))
