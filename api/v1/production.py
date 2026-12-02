from django.db import DatabaseError
from django.db.models import Prefetch
from django.views.decorators.cache import never_cache
from rest_framework import serializers, status
from rest_framework.decorators import api_view
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.response import Response

from apps.accounts.authentication import PI4TokenAuthentication
from apps.orders.models import Work, WorkStage

from .admin_users import _admin
from .auth import COOKIE_NAME
from .mobile_auth import bearer_token


PRODUCTION_UNAVAILABLE = "PRODUCTION_NOT_CONFIGURED"


class StageSnapshotSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    position = serializers.IntegerField()
    name = serializers.CharField(source="name_snapshot")


class WorkSnapshotSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    orderId = serializers.UUIDField(source="order_id")
    position = serializers.IntegerField()
    workTypeId = serializers.UUIDField(source="work_type_id")
    typeName = serializers.CharField(source="type_name_snapshot")
    stages = StageSnapshotSerializer(many=True)


def _error(code, http_status):
    return Response({"error": {"code": code}}, status=http_status)


@never_cache
@api_view(["GET"])
def production_capabilities(request):
    if COOKIE_NAME in request.COOKIES:
        return _error("FORBIDDEN", status.HTTP_403_FORBIDDEN)
    if bearer_token(request) is None:
        return _error("UNAUTHENTICATED", status.HTTP_401_UNAUTHORIZED)
    try:
        authenticated = PI4TokenAuthentication().authenticate(request)
    except AuthenticationFailed:
        return _error("UNAUTHENTICATED", status.HTTP_401_UNAUTHORIZED)
    except DatabaseError:
        return _error("DATABASE_UNAVAILABLE", status.HTTP_503_SERVICE_UNAVAILABLE)
    if authenticated is None:
        return _error("UNAUTHENTICATED", status.HTTP_401_UNAUTHORIZED)
    actor, _ = authenticated
    if actor.role != "COLLABORATOR":
        return _error("FORBIDDEN", status.HTTP_403_FORBIDDEN)

    # A presença de tabelas ou as permissões de criação não autorizam produção.
    # Este estado só muda com as regras de acesso e a ativação do fluxo aprovadas.
    return Response({
        "data": {"available": False, "reasonCode": PRODUCTION_UNAVAILABLE},
    })


def _snapshot_response(request, work_id, *, stages_only=False):
    if "Authorization" in request.headers and COOKIE_NAME in request.COOKIES:
        return _error("FORBIDDEN", status.HTTP_403_FORBIDDEN)
    try:
        _, denied = _admin(request)
        if denied is not None:
            return denied
        ordered_stages = WorkStage.objects.order_by("position", "id")
        work = Work.objects.prefetch_related(
            Prefetch("stages", queryset=ordered_stages),
        ).get(pk=work_id)
        if stages_only:
            data = StageSnapshotSerializer(work.stages.all(), many=True).data
        else:
            data = WorkSnapshotSerializer(work).data
    except Work.DoesNotExist:
        return _error("NOT_FOUND", status.HTTP_404_NOT_FOUND)
    except DatabaseError:
        return _error("DATABASE_UNAVAILABLE", status.HTTP_503_SERVICE_UNAVAILABLE)
    return Response({"data": data})


@never_cache
@api_view(["GET"])
def work_snapshot(request, work_id):
    return _snapshot_response(request, work_id)


@never_cache
@api_view(["GET"])
def work_stage_snapshots(request, work_id):
    return _snapshot_response(request, work_id, stages_only=True)
