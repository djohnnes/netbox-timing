"""REST API view sets of netbox-timing."""

from collections.abc import Iterable, Mapping
from typing import Any, ClassVar

from django.core.exceptions import ValidationError
from django.db.models import QuerySet
from django.utils.translation import gettext as _
from drf_spectacular.utils import OpenApiResponse, extend_schema
from netbox.api.authentication import TokenPermissions
from netbox.api.viewsets import NetBoxModelViewSet
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import ParseError
from rest_framework.generics import get_object_or_404
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.response import Response

from .. import actions
from ..analysis import drift, failure, tree
from ..collisions import RefuseCollisionViewSetMixin
from ..deletion_order import sort_clocks, sort_ports
from ..filtersets import ClockNodeFilterSet, TimingDomainFilterSet, TimingPortFilterSet, TimingSourceFilterSet
from ..locking import LockPlanFirstMixin
from ..models import ClockNode, TimingDomain, TimingPort, TimingSource
from . import serializers
from .bulk import SaveOrderViewSetMixin

REFUSED = OpenApiResponse(serializers.TimingRefusalSerializer, description="The action is refused; nothing changed.")

# What the display text of a device without a name reads.
DEVICE_TEXT = "device__device_type__manufacturer"


class PostNeedsView(TokenPermissions):
    """Ask for the view permission on a POST that adds no row; a token still needs write access."""

    perms_map: ClassVar[dict[str, list[str]]] = {
        **TokenPermissions.perms_map,
        "POST": ["%(app_label)s.view_%(model_name)s"],
    }


class PostNeedsViewAndChange(TokenPermissions):
    """Ask for the view and the change permission on a POST that changes rows; a token still needs write access."""

    perms_map: ClassVar[dict[str, list[str]]] = {
        **TokenPermissions.perms_map,
        "POST": ["%(app_label)s.view_%(model_name)s", "%(app_label)s.change_%(model_name)s"],
    }


class ActionMixin:
    """What the view sets with actions share.

    NetBox takes every POST as the creation of a row: it asks for the permission to add and narrows
    ``queryset`` to the rows the user may add. An action therefore names its permission class in
    ``action_permissions`` and finds its row with ``viewed_object``.
    """

    action_permissions: ClassVar[dict[str, type[BasePermission]]] = {}

    def get_permissions(self) -> list[BasePermission]:
        """Return the permission class of an action, and NetBox's own for everything else."""
        if permission := self.action_permissions.get(self.action):  # type: ignore[attr-defined]
            return [permission()]
        return super().get_permissions()  # type: ignore[misc]

    def handle_exception(self, exc: Exception) -> Response:
        """Answer a refused action with status 400, a sentence and the rows that stand in the way."""
        if isinstance(exc, actions.ActionRefused):
            return Response(exc.as_dict(), status=status.HTTP_400_BAD_REQUEST)
        return super().handle_exception(exc)  # type: ignore[misc]

    def viewed_object(self, pk: Any) -> Any:
        """Return the row an action is started on.

        One the user may not view and a text that is no ID are answered with 404.
        """
        rows: QuerySet = self.queryset.model.objects.all()  # type: ignore[attr-defined]
        return get_object_or_404(rows.restrict(self.request.user, "view"), pk=pk)  # type: ignore[attr-defined]

    @staticmethod
    def body(request: Request) -> Any:
        """Return the data of a request; data that cannot be read refuses the action."""
        try:
            return request.data
        except ParseError as error:
            raise actions.ActionRefused(str(error.detail)) from error


class TimingDomainViewSet(
    ActionMixin, RefuseCollisionViewSetMixin, LockPlanFirstMixin, SaveOrderViewSetMixin, NetBoxModelViewSet
):
    """Read and write timing domains, read their timing tree and start their actions."""

    queryset = TimingDomain.objects.all()
    serializer_class = serializers.TimingDomainSerializer
    filterset_class = TimingDomainFilterSet
    action_permissions = {
        "activate": PostNeedsView,
        "failure": PostNeedsView,
        "drift": PostNeedsView,
    }

    @extend_schema(responses=serializers.TimingTreeSerializer)
    @action(detail=True, methods=["get"])
    def tree(self, request: Request, pk: Any) -> Response:
        """Return the clocks of the domain under their rank 1 upstream clocks, with budget results and warnings."""
        result = tree.domain_tree(self.viewed_object(pk), request.user)
        return Response(serializers.TimingTreeSerializer(result).data)

    @extend_schema(
        request=serializers.TimingActivationSerializer,
        responses={200: serializers.TimingActivatedSerializer, 400: REFUSED},
    )
    @action(detail=True, methods=["post"])
    def activate(self, request: Request, pk: Any) -> Response:
        """Set the chosen planned clocks of the domain to active, or change nothing.

        Without ``clocks`` all planned clocks of the domain are chosen.
        """
        domain = self.viewed_object(pk)
        activated = actions.activate(domain, request.user, self._chosen_clocks(self.body(request)))
        return Response(serializers.TimingActivatedSerializer({"activated": activated}).data)

    @extend_schema(
        request=serializers.TimingFailureQuestionSerializer,
        responses={200: serializers.TimingFailureSerializer, 400: REFUSED},
    )
    @action(detail=True, methods=["post"])
    def failure(self, request: Request, pk: Any) -> Response:
        """Answer what the other active clocks of the domain do when the given clock fails; nothing is changed."""
        domain = self.viewed_object(pk)
        body = self.body(request)
        try:
            value = body.get("clock") if isinstance(body, Mapping) else None
            failed = failure.find_failed_clock(domain, request.user, value)
        except ValidationError as error:
            raise actions.ActionRefused(" ".join(error.messages)) from error
        return Response(serializers.TimingFailureSerializer(failure.answer_failure(failed, request.user)).data)

    @extend_schema(
        request=serializers.TimingPortStateSerializer(many=True),
        responses={200: serializers.TimingDriftSerializer, 400: REFUSED},
    )
    @action(detail=True, methods=["post"])
    def drift(self, request: Request, pk: Any) -> Response:
        """Compare a list of observed port states with the plan of the domain; nothing is stored."""
        domain = self.viewed_object(pk)
        try:
            result = drift.compare(domain, self.body(request), request.user)
        except ValidationError as error:
            raise actions.ActionRefused(" ".join(error.messages)) from error
        return Response(serializers.TimingDriftSerializer(result).data)

    @staticmethod
    def _chosen_clocks(body: Any) -> list[int] | None:
        """Return the clock IDs of a request, or None when it makes no choice.

        A misspelt or malformed choice is refused, because it would otherwise activate all planned clocks.
        """
        choice = serializers.TimingActivationSerializer(data=body)
        if not isinstance(body, Mapping) or set(body) - {"clocks"} or not choice.is_valid():
            raise actions.ActionRefused(_('The request can only have the key "clocks" with a list of clock IDs.'))
        return choice.validated_data.get("clocks")


class ClockNodeViewSet(RefuseCollisionViewSetMixin, LockPlanFirstMixin, SaveOrderViewSetMixin, NetBoxModelViewSet):
    """Read and write clocks."""

    queryset = ClockNode.objects.all()
    serializer_class = serializers.ClockNodeSerializer
    filterset_class = ClockNodeFilterSet
    field_prefetches: ClassVar[dict[tuple[str, ...], tuple[str, ...]]] = {("display", "device"): (DEVICE_TEXT,)}

    def perform_bulk_destroy(self, objects: Iterable[ClockNode], changelog_messages: Any = None) -> Any:
        """Delete the clocks downstream first, because an upstream port is protected while a source uses it."""
        return super().perform_bulk_destroy(sort_clocks(objects), changelog_messages)


class TimingPortViewSet(RefuseCollisionViewSetMixin, LockPlanFirstMixin, SaveOrderViewSetMixin, NetBoxModelViewSet):
    """Read and write timing ports."""

    queryset = TimingPort.objects.all()
    serializer_class = serializers.TimingPortSerializer
    filterset_class = TimingPortFilterSet
    field_prefetches: ClassVar[dict[tuple[str, ...], tuple[str, ...]]] = {
        ("display", "clock"): (f"clock__{DEVICE_TEXT}",),
        ("interface",): (f"interface__{DEVICE_TEXT}",),
    }

    def perform_bulk_destroy(self, objects: Iterable[TimingPort], changelog_messages: Any = None) -> Any:
        """Delete the ports downstream first, because an upstream port is protected while a source uses it."""
        return super().perform_bulk_destroy(sort_ports(objects), changelog_messages)


class TimingSourceViewSet(
    ActionMixin, RefuseCollisionViewSetMixin, LockPlanFirstMixin, SaveOrderViewSetMixin, NetBoxModelViewSet
):
    """Read and write timing sources, and make one the primary source of its clock."""

    queryset = TimingSource.objects.all()
    serializer_class = serializers.TimingSourceSerializer
    filterset_class = TimingSourceFilterSet
    field_prefetches: ClassVar[dict[tuple[str, ...], tuple[str, ...]]] = {
        ("display", "clock"): (f"clock__{DEVICE_TEXT}",),
        ("port",): (f"port__clock__{DEVICE_TEXT}", f"port__interface__{DEVICE_TEXT}"),
        ("upstream",): (f"upstream__clock__{DEVICE_TEXT}", f"upstream__interface__{DEVICE_TEXT}"),
    }
    action_permissions = {"make_primary": PostNeedsViewAndChange}

    @extend_schema(request=None, responses={200: serializers.TimingChangedRanksSerializer, 400: REFUSED})
    @action(detail=True, methods=["post"], url_path="make-primary")
    def make_primary(self, request: Request, pk: Any) -> Response:
        """Move the source to rank 1 and add one to every lower rank of its clock, or change nothing."""
        changed = actions.viewable(actions.make_primary(self.viewed_object(pk), request.user), request.user)
        return Response(serializers.TimingChangedRanksSerializer({"changed": changed}).data)
