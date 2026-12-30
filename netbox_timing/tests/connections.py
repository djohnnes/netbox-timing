"""Writing on two database connections at the same time, for tests of the domain lock.

The tests that use it have to extend ``TransactionTestCase``, because another connection sees only
rows that are committed.
"""

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from queue import Queue
from threading import Barrier, Thread
from time import monotonic, sleep
from typing import Any, ClassVar
from unittest.mock import patch

from django.db import connection, transaction
from django.db.models import Model
from django.test import Client
from django.urls import reverse
from netbox.api.viewsets import NetBoxModelViewSet
from netbox.jobs import AsyncAPIJob
from users.models import User
from utilities.exceptions import AbortRequest

from netbox_timing import forms

# Seconds after which a test gives up; no test waits for a time to pass.
LIMIT = 60


class OtherConnection:
    """An action that runs in a thread, on a database connection of its own."""

    def __init__(self, action: Callable[[], object]) -> None:
        """Start the action."""
        self._backend: Queue = Queue()
        self._outcome: Queue = Queue()
        self._thread = Thread(target=self._run, args=(action,), daemon=True)
        self._thread.start()
        self.backend = self._backend.get(timeout=LIMIT)

    def _run(self, action: Callable[[], object]) -> None:
        """Report the ID of the connection, act, and keep None or the exception."""
        outcome = None
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                self._backend.put(cursor.fetchone()[0])
            action()
        except Exception as error:
            outcome = error
        finally:
            connection.close()
            self._outcome.put(outcome)

    def is_held_up(self) -> bool:
        """Wait until the action waits for a lock of the calling connection (True) or has ended (False)."""
        deadline = monotonic() + LIMIT
        while monotonic() < deadline:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [self.backend])
                if cursor.fetchone()[0]:
                    return True
            if not self._thread.is_alive():
                return False
            sleep(0.01)
        raise AssertionError("The other connection neither ended nor waited for this one.")

    def outcome(self) -> Exception | None:
        """Wait for the end of the action and return the exception it raised, or None."""
        result = self._outcome.get(timeout=LIMIT)
        self._thread.join(LIMIT)
        return result


class Request:
    """A request that a test sends to a page or the REST API, on whichever connection calls it.

    The user is logged in before, because a login writes the row of the user, for which a second
    login would wait.
    """

    def __init__(self, user: User, method: str, url: str, data: Any = None, page: bool = False, **extra: str) -> None:
        """Prepare the request; the data are sent as JSON, or as a form to a page, and extra values as headers."""
        self._client = Client(raise_request_exception=False)
        self._client.force_login(user)
        self._method, self.url, self._data = method, url, {} if data is None else data
        self._format = extra if page else {"content_type": "application/json", **extra}
        self.status = 0
        self.body = ""

    def __call__(self) -> None:
        """Send the request and keep the status and the text of the answer."""
        response = getattr(self._client, self._method)(self.url, self._data, **self._format)
        self.status, self.body = response.status_code, response.content.decode()

    def json(self) -> Any:
        """Return the answer of the REST API."""
        return json.loads(self.body)


@contextmanager
def jobs_at_once() -> Iterator[None]:
    """Run the jobs of REST requests with ``background=true`` at once, as NetBox's own tests do without a worker."""
    enqueue = AsyncAPIJob.enqueue.__func__

    def immediately(cls: type[AsyncAPIJob], *args: Any, **kwargs: Any) -> Any:
        """Run the job instead of putting it into the queue."""
        return enqueue(cls, *args, **{**kwargs, "immediate": True})

    with (
        patch.object(AsyncAPIJob, "enqueue", classmethod(immediately)),
        patch("netbox.api.viewsets.mixins.any_workers_for_queue", return_value=True),
    ):
        yield


def request_for(
    user: User, way: str, row: Model, values: dict[str, Any], line: dict[str, Any] | None = None
) -> Request:
    """Return a request that creates, changes or deletes a row in one of the ways NetBox has.

    The row need not be stored; the values, whose keys are fields, are set on it. ``line`` holds the
    columns of a CSV file, where they differ from the values.
    """
    for name, value in values.items():
        setattr(row, name, value)
    api, page = (
        f"{prefix}:{row._meta.model_name}" for prefix in ("plugins-api:netbox_timing-api", "plugins:netbox_timing")
    )
    sent = {name: value.pk if isinstance(value, Model) else value for name, value in values.items()}
    if row.pk is not None:
        line = {"id": row.pk, **(line or values)}
    detail = {"args": [row.pk]}
    if way == "delete a version":
        version = NetBoxModelViewSet._get_etag(type(row)._base_manager.get(pk=row.pk))
        return Request(user, "delete", reverse(f"{api}-detail", **detail), HTTP_IF_MATCH=version)
    if way in ("add page", "edit page"):
        url = reverse(f"{page}_add") if way == "add page" else reverse(f"{page}_edit", **detail)
        return Request(user, "post", url, {**_form_data(row), **sent}, page=True)
    method, url, data = {
        "post": lambda: ("post", reverse(f"{api}-list"), sent),
        "bulk post": lambda: ("post", reverse(f"{api}-list"), [sent]),
        "patch": lambda: ("patch", reverse(f"{api}-detail", **detail), sent),
        "bulk patch": lambda: ("patch", reverse(f"{api}-list"), [{"id": row.pk, **sent}]),
        "delete": lambda: ("delete", reverse(f"{api}-detail", **detail), None),
        "bulk delete": lambda: ("delete", reverse(f"{api}-list"), [{"id": row.pk}]),
        "bulk edit page": lambda: ("post", reverse(f"{page}_bulk_edit"), {"pk": [row.pk], "_apply": "1", **sent}),
        "import page": lambda: (
            "post",
            reverse(f"{page}_bulk_import"),
            {
                "data": ",".join(line or ()) + "\n" + ",".join(str(value) for value in (line or {}).values()),
                "format": "csv",
                "csv_delimiter": ",",
            },
        ),
        "delete page": lambda: ("post", reverse(f"{page}_delete", **detail), {"confirm": "1"}),
        "bulk delete page": lambda: (
            "post",
            reverse(f"{page}_bulk_delete"),
            {"pk": [row.pk], "confirm": "1", "_confirm": "1"},
        ),
    }[way]()
    return Request(user, method, url, data, page=way.endswith("page"))


def _form_data(row: Model) -> dict[str, Any]:
    """Return what the browser sends when a page shows this row and is submitted without a choice."""
    form_class: Any = {
        "timingdomain": forms.TimingDomainForm,
        "clocknode": forms.ClockNodeForm,
        "timingport": forms.TimingPortForm,
        "timingsource": forms.TimingSourceForm,
    }[row._meta.model_name or ""]
    form = form_class(instance=row)
    shown = {name: form[name].value() for name in form.fields}
    return {name: value for name, value in shown.items() if value not in (None, "", [])}


class CommittedRowsMixin:
    """Take the rows of a ``TransactionTestCase`` away without emptying the whole database.

    Django empties all tables after such a test and fills in again what ``migrate`` had filled in,
    which takes longer than most of these tests.
    """

    # What ``migrate`` fills in.
    _KEPT: ClassVar[set[str]] = {"auth_permission", "core_objecttype", "django_content_type", "django_migrations"}
    _kept_rows: ClassVar[list[int]]

    @classmethod
    def _fixture_setup(cls) -> None:
        """Count the rows that have to be there after the test too."""
        super()._fixture_setup()  # type: ignore[misc]
        cls._kept_rows = cls._count_kept()

    def _fixture_teardown(self) -> None:
        """Delete all other rows; if the number of the kept ones has changed, let Django empty everything."""
        if self._count_kept() != self._kept_rows:
            super()._fixture_teardown()  # type: ignore[misc]
            return
        # Foreign keys are checked when the transaction ends, so the order of the tables does not matter.
        with transaction.atomic(), connection.cursor() as cursor:
            names = set(connection.introspection.table_names(cursor)) - self._KEPT
            cursor.execute(
                " UNION ALL ".join(f"SELECT '{name}' WHERE EXISTS (SELECT FROM \"{name}\")" for name in names)
            )
            for (name,) in cursor.fetchall():
                cursor.execute(f"DELETE FROM {connection.ops.quote_name(name)}")

    @classmethod
    def _count_kept(cls) -> list[int]:
        """Return the number of rows of each table that is kept."""
        with connection.cursor() as cursor:
            cursor.execute(" UNION ALL ".join(f"SELECT count(*) FROM {name}" for name in sorted(cls._KEPT)))
            return [count for (count,) in cursor.fetchall()]


def notice_deadlocks_at_once() -> None:
    """Let the current transaction look for a deadlock after 20 ms of waiting instead of a second.

    Whoever looks first is the one the database ends. Only a superuser of the database may shorten
    the time. For any other user the usual time passes here, in which another connection that waits
    already has looked in vain.
    """
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_setting('is_superuser')")
        if cursor.fetchone()[0] == "on":
            cursor.execute("SET LOCAL deadlock_timeout = '20ms'")
        else:
            cursor.execute("SELECT pg_sleep(extract(epoch FROM current_setting('deadlock_timeout')::interval) * 1.5)")


class TwoConnectionsMixin(CommittedRowsMixin):
    """Methods that run two writes against each other and judge how they ended."""

    def run_behind(self, first: Callable[[], object], second: Callable[[], object]) -> Exception | None:
        """Run the second action while the first is not committed yet, and return how the second ended.

        The second has to wait for the first.
        """
        with transaction.atomic():
            first()
            other = OtherConnection(second)
            self.assertTrue(other.is_held_up(), "The second action did not wait.")  # type: ignore[attr-defined]
        return other.outcome()

    def run_together(self, *actions: Callable[[], object]) -> list[Exception | None]:
        """Start all actions at the same moment and return how each of them ended."""
        barrier = Barrier(len(actions), timeout=LIMIT)

        def together(action: Callable[[], object]) -> Callable[[], object]:
            """Return the action, preceded by waiting for the others."""

            def run() -> None:
                """Wait until every connection is ready, then act."""
                barrier.wait()
                action()

            return run

        others = [OtherConnection(together(action)) for action in actions]
        return [other.outcome() for other in others]

    def assert_aborted(self: Any, outcome: Exception | None, message: str) -> None:
        """Assert that an action was refused with exactly this message."""
        self.assertIsInstance(outcome, AbortRequest)
        self.assertEqual(outcome.message, message)  # type: ignore[union-attr]

    def assert_one_aborted(self: Any, outcomes: list[Exception | None], message: str) -> None:
        """Assert that one of two actions was refused with this message and the other one succeeded."""
        self.assertEqual(outcomes.count(None), 1, outcomes)
        self.assert_aborted(next(outcome for outcome in outcomes if outcome is not None), message)
