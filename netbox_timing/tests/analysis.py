"""What the tests of the budget, the warnings, the failure question and the drift check share."""

from typing import TYPE_CHECKING, Any

from django.db.models import Model
from django.test import Client
from users.models import User

from netbox_timing.models import ClockNode, TimingPort, TimingSource
from netbox_timing.tests.base import TimingObjectsMixin

VIEW_ALL = ("netbox_timing.view_clocknode", "netbox_timing.view_timingport", "netbox_timing.view_timingsource")

# The type checker sees the assertions of a test case; at run time only the test classes are test cases.
if TYPE_CHECKING:
    from django.test import TestCase as _CheckedBase
else:
    _CheckedBase = object


class AnalysisMixin(TimingObjectsMixin, _CheckedBase):
    """Changes to stored rows, users who may not view a row, and a client of an administrator."""

    @classmethod
    def change(cls, row: Any, **values: Any) -> None:
        """Set values of a stored row and save it through its validation."""
        for field, value in values.items():
            setattr(row, field, value)
        cls.store(row)

    @classmethod
    def make_viewer_without(cls, row: Model) -> User:
        """Return a user who may view every clock, port and source but this one."""
        user = cls.make_user(f"viewer without {row._meta.model_name} {row.pk}")
        for model in (ClockNode, TimingPort, TimingSource):
            constraints = [{"id__lt": row.pk}, {"id__gt": row.pk}] if isinstance(row, model) else None
            cls.grant(user, f"netbox_timing.view_{model._meta.model_name}", constraints)
        return user

    @staticmethod
    def make_admin_client() -> Client:
        """Return a client that is logged in as a user with every permission."""
        client = Client()
        client.force_login(User.objects.create_user(username="admin", is_superuser=True))
        return client
