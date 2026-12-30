"""What the tests of the REST API, its actions and the permissions share."""

from typing import Any

from core.models import ObjectChange
from django.db.models import Model
from django.test import TestCase
from django.urls import reverse
from users.models import User

from netbox_timing.choices import RoleChoices
from netbox_timing.models import ClockNode, TimingDomain, TimingPort, TimingSource
from netbox_timing.tests.base import TimingObjectsMixin

MODELS = (TimingDomain, ClockNode, TimingPort, TimingSource)


class RestCase(TimingObjectsMixin, TestCase):
    """What the tests of the REST API share: a superuser, a user without permissions and the requests."""

    maxDiff = None

    @classmethod
    def setUpTestData(cls) -> None:
        """Create the two users."""
        cls.admin = User.objects.create_superuser(username="admin")
        cls.limited = cls.make_user("limited")

    def setUp(self) -> None:
        """Log the superuser in."""
        self.client.force_login(self.admin)

    def call(self, method: str, url: str, data: Any = None) -> Any:
        """Send a request, with data as JSON."""
        if data is None:
            return getattr(self.client, method)(url)
        return getattr(self.client, method)(url, data, content_type="application/json")

    def ok(self, method: str, url: str, data: Any = None, status: int = 200) -> Any:
        """Send a request, assert its status and return the answer."""
        response = self.call(method, url, data)
        self.assertEqual(response.status_code, status, response.content)
        return response.json() if response.content else None

    @staticmethod
    def page_url(row: Model, page: str) -> str:
        """Return the path of a page below a row."""
        return reverse(f"plugins:netbox_timing:{row._meta.model_name}_{page}", args=[row.pk])

    @staticmethod
    def list_url(model: type[Model]) -> str:
        """Return the path of the list of a model."""
        return reverse(f"plugins-api:netbox_timing-api:{model._meta.model_name}-list")

    @staticmethod
    def detail_url(row: Model, action: str = "detail") -> str:
        """Return the path of a row, or of an action below it."""
        return reverse(f"plugins-api:netbox_timing-api:{row._meta.model_name}-{action}", args=[row.pk])

    @staticmethod
    def rows() -> list[Any]:
        """Return the values of every row of the plugin and the number of change log entries."""
        return [list(model.objects.order_by("pk").values()) for model in MODELS] + [ObjectChange.objects.count()]


class ActionCase(RestCase):
    """An active chain GM, BC1, BC2, TSC with a budget and an exceeded limit, and the requests of the actions."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create the chain; BC2 has a fallback from GM."""
        super().setUpTestData()
        cls.domain = cls.make_domain("Core", network_limit_ns=300, dynamic_allowance_ns=140)
        cls.plan = cls.make_chain(cls.domain, active=True)
        cls.gm, cls.one, cls.two, cls.last = cls.plan.clocks
        cls.fallback = cls.make_source(cls.make_port(cls.two, "alt"), cls.make_port(cls.gm, "alt"), rank=2)
        cls.free = cls.make_clock(cls.domain, "Free", RoleChoices.T_BC)

    def start(self, action: str, data: Any = None, row: Model | None = None) -> Any:
        """Start an action, by default on the domain, and return the response."""
        return self.call("post", self.detail_url(row or self.domain, action), data)

    def entry(self, lower: ClockNode, upper: TimingPort, port: str = "up", **changes: Any) -> dict[str, Any]:
        """Return the entry of a port of a clock that follows an upstream port."""
        return {
            "device": lower.device.name,
            "interface": port,
            "domain_number": 24,
            "state": "slave",
            "parent_device": upper.interface.device.name,
            "parent_interface": upper.interface.name,
            **changes,
        }

    @staticmethod
    def row(row: Any, **fields: Any) -> dict[str, Any]:
        """Return the form in which the actions name a row, with further keys."""
        return {"id": row.pk, "display": str(row), **fields}
