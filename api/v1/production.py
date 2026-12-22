import uuid

from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.db.models import Prefetch
from django.views.decorators.cache import never_cache
from rest_framework import serializers, status
from rest_framework.authentication import SessionAuthentication
from rest_framework.decorators import api_view, parser_classes
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.parsers import JSONParser
from rest_framework.response import Response

from apps.accounts.authentication import PI4TokenAuthentication
from apps.orders.models import Work, WorkStage

from .admin_users import _admin
from .auth import COOKIE_NAME
from .mobile_auth import bearer_token


PRODUCTION_UNAVAILABLE = "PRODUCTION_NOT_CONFIGURED"
ACTIVE_EXECUTION_STATES = ("AVAILABLE", "IN_PROGRESS", "PAUSED")


class WorkflowError(Exception):
    def __init__(self, code, http_status):
        self.code = code
        self.http_status = http_status


def _collaborator(request):
    if COOKIE_NAME in request.COOKIES:
        return None, _error("FORBIDDEN", status.HTTP_403_FORBIDDEN)
    if bearer_token(request) is None:
        return None, _error("UNAUTHENTICATED", status.HTTP_401_UNAUTHORIZED)
    try:
        authenticated = PI4TokenAuthentication().authenticate(request)
    except AuthenticationFailed:
        return None, _error("UNAUTHENTICATED", status.HTTP_401_UNAUTHORIZED)
    except DatabaseError:
        return None, _error("DATABASE_UNAVAILABLE", status.HTTP_503_SERVICE_UNAVAILABLE)
    if authenticated is None:
        return None, _error("UNAUTHENTICATED", status.HTTP_401_UNAUTHORIZED)
    actor, _ = authenticated
    if actor.role != "COLLABORATOR":
        return None, _error("FORBIDDEN", status.HTTP_403_FORBIDDEN)
    return actor, None


def _internal_actor(request):
    """Web administration with CSRF or a mobile collaborator, never both."""
    if COOKIE_NAME not in request.COOKIES or "Authorization" in request.headers:
        return _collaborator(request)
    try:
        actor, denied = _admin(request)
        if denied is None and request.method != "GET":
            SessionAuthentication().enforce_csrf(request)
        return actor, denied
    except DatabaseError:
        return None, _error("DATABASE_UNAVAILABLE", 503)


def _can_read(cursor, work_id, actor):
    if actor.role == "ADMIN":
        cursor.execute(f"SELECT 1 FROM {_table_name('production_workflows')} WHERE work_id=%s", [work_id])
        return cursor.fetchone() is not None
    return _is_eligible(cursor, actor.id) and _has_work_access(cursor, work_id, actor.id)


def _table_name(name):
    return f'"{settings.DB_SCHEMA}"."{name}"'


def _workflow_tables_ready():
    if (
        not settings.PI4_OPERATIONAL_WORKFLOW_ENABLED
        or connection.vendor != "postgresql"
    ):
        return False
    names = (
        "production_workflows",
        "stage_executions",
        "stage_pauses",
        "production_events",
        "production_eligibilities",
        "production_event_reasons",
        "production_notes",
        "production_documents",
        "production_notifications",
    )
    with connection.cursor() as cursor:
        # Recheck the effective execution grant on every connection, including pooled sessions.
        # The procedure may be absent on DB-05. A NULL result keeps the module disabled.
        cursor.execute(
            "SELECT has_function_privilege(to_regprocedure('pi4.submit_order(uuid,uuid,text)'), 'EXECUTE'), "
            + ", ".join(
                f"coalesce(has_table_privilege(to_regclass(%s),'SELECT'),false) AS ready_{index}"
                for index in range(len(names))
            ),
            [f"{settings.DB_SCHEMA}.{name}" for name in names],
        )
        return all(cursor.fetchone())


def _is_eligible(cursor, actor_id):
    cursor.execute(
        f"""
        SELECT e.active
        FROM {_table_name('production_eligibilities')} e
        JOIN {_table_name('users')} u ON u.id = e.user_id
        JOIN {_table_name('user_roles')} r ON r.user_id = u.id
        WHERE e.user_id = %s AND u.active AND r.role_code = 'COLLABORATOR'
        """,
        [actor_id],
    )
    row = cursor.fetchone()
    return row is not None and row[0]


def _has_work_access(cursor, work_id, actor_id):
    cursor.execute(
        f"""
        SELECT EXISTS (
          SELECT 1
          FROM {_table_name('stage_executions')} e
          WHERE e.work_id = %s
            AND e.status IN ('AVAILABLE', 'IN_PROGRESS', 'PAUSED')
            AND (e.assigned_user_id IS NULL OR e.assigned_user_id = %s)
        ) OR (
          NOT EXISTS (
            SELECT 1 FROM {_table_name('stage_executions')} e
            WHERE e.work_id = %s AND e.status IN ('AVAILABLE', 'IN_PROGRESS', 'PAUSED')
          )
          AND EXISTS (
            SELECT 1 FROM {_table_name('stage_executions')} e
            WHERE e.work_id = %s AND e.status = 'COMPLETED'
              AND e.assigned_user_id = %s
          )
        )
        """,
        [work_id, actor_id, work_id, work_id, actor_id],
    )
    return cursor.fetchone()[0]


def _workflow_unavailable():
    return _error(PRODUCTION_UNAVAILABLE, status.HTTP_503_SERVICE_UNAVAILABLE)


def _cursor_offset(request):
    if any(len(values) != 1 or "\x00" in values[0] for _, values in request.GET.lists()):
        raise WorkflowError("VALIDATION_ERROR", 400)
    limit_value = request.GET.get("limit", "20")
    cursor_value = request.GET.get("cursor")
    try:
        limit = int(limit_value)
        offset = int(cursor_value) if cursor_value is not None else 0
    except (TypeError, ValueError):
        raise WorkflowError("VALIDATION_ERROR", status.HTTP_400_BAD_REQUEST) from None
    if not 1 <= limit <= 100 or not 0 <= offset <= 999999999:
        raise WorkflowError("VALIDATION_ERROR", status.HTTP_400_BAD_REQUEST)
    return limit, offset


def _queue_row(row):
    return {
        "id": str(row[0]),
        "orderId": str(row[1]),
        "position": row[2],
        "workTypeId": str(row[3]),
        "typeName": row[4],
        "executionId": str(row[5]),
        "stageId": str(row[6]),
        "stageName": row[7],
        "status": row[8],
        "revision": row[9],
        "assigneeId": str(row[10]) if row[10] else None,
        "updatedAt": row[11].isoformat() if row[11] else None,
    }


def _active_work_select():
    return f"""
      SELECT w.id, w.order_id, w.position, w.work_type_id, w.type_name_snapshot,
             e.id, s.id, s.name_snapshot, e.status, e.revision, e.assigned_user_id,
             (SELECT max(ev.occurred_at)
              FROM {_table_name('production_events')} ev
              WHERE ev.work_id = w.id) AS last_updated_at
      FROM {_table_name('production_workflows')} f
      JOIN {_table_name('works')} w ON w.id = f.work_id
      JOIN {_table_name('stage_executions')} e ON e.work_id = w.id
        AND (
          e.status IN ('AVAILABLE', 'IN_PROGRESS', 'PAUSED')
          OR (
            e.status = 'COMPLETED'
            AND NOT EXISTS (
              SELECT 1 FROM {_table_name('stage_executions')} current
              WHERE current.work_id = e.work_id
                AND current.status IN ('AVAILABLE', 'IN_PROGRESS', 'PAUSED')
            )
          )
        )
      JOIN {_table_name('work_stages')} s ON s.id = e.work_stage_id
      WHERE 1 = 1
        AND (
          e.status <> 'COMPLETED'
          OR s.position = (
            SELECT max(last_stage.position)
            FROM {_table_name('work_stages')} last_stage
            WHERE last_stage.work_id = e.work_id
          )
        )
    """


def _serialize_event(row):
    result = {
        "id": str(row[0]),
        "executionId": str(row[1]),
        "actorId": str(row[2]),
        "operation": row[3],
        "assigneeId": str(row[4]) if row[4] else None,
        "occurredAt": row[5].isoformat(),
        "revision": row[6],
    }
    if row[7] is not None:
        result["reason"] = row[7]
    return result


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
    try:
        actor, denied = _collaborator(request)
        if denied is not None:
            return denied
        if not _workflow_tables_ready():
            return Response({
                "data": {"available": False, "reasonCode": PRODUCTION_UNAVAILABLE},
            })
        with connection.cursor() as cursor:
            eligible = _is_eligible(cursor, actor.id)
        return Response({
            "data": {
                "available": eligible,
                "reasonCode": None if eligible else "NOT_ELIGIBLE",
            },
        })
    except DatabaseError:
        return _error("DATABASE_UNAVAILABLE", status.HTTP_503_SERVICE_UNAVAILABLE)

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


def _operational_work_response(request, work_id, *, stages_only=False, executions=False):
    actor, denied = _internal_actor(request)
    if denied is not None:
        return denied
    try:
        if not _workflow_tables_ready():
            return _workflow_unavailable()
        with connection.cursor() as cursor:
            if not _can_read(cursor, work_id, actor):
                return _error("NOT_FOUND", status.HTTP_404_NOT_FOUND)
            cursor.execute(
                f"""
                SELECT w.id, w.order_id, w.position, w.work_type_id,
                       w.type_name_snapshot, f.revision
                FROM {_table_name('production_workflows')} f
                JOIN {_table_name('works')} w ON w.id = f.work_id
                WHERE w.id = %s
                """,
                [work_id],
            )
            work_row = cursor.fetchone()
            if work_row is None:
                return _error("NOT_FOUND", status.HTTP_404_NOT_FOUND)
            work = {
                "id": str(work_row[0]),
                "orderId": str(work_row[1]),
                "position": work_row[2],
                "workTypeId": str(work_row[3]),
                "typeName": work_row[4],
                "revision": work_row[5],
            }
            if not stages_only and not executions and actor.role == "COLLABORATOR":
                cursor.execute(
                    """SELECT u.id, u.display_name FROM pi4.production_eligibilities p
                       JOIN pi4.users u ON u.id=p.user_id AND u.active
                       JOIN pi4.user_roles r ON r.user_id=u.id AND r.role_code='COLLABORATOR'
                       WHERE p.active AND u.id<>%s AND EXISTS (
                         SELECT 1 FROM pi4.stage_executions e WHERE e.work_id=%s
                         AND e.assigned_user_id=%s AND e.status='AVAILABLE'
                       ) ORDER BY u.display_name,u.id""", [actor.id, work_id, actor.id],
                )
                work["recipients"] = [{"id": str(pk), "name": name} for pk, name in cursor.fetchall()]
            if stages_only:
                cursor.execute(
                    f"""
                    SELECT s.id, s.position, s.name_snapshot
                    FROM {_table_name('work_stages')} s
                    WHERE s.work_id = %s
                    ORDER BY s.position, s.id
                    """,
                    [work_id],
                )
                work["stages"] = [
                    {
                        "id": str(row[0]),
                        "position": row[1],
                        "name": row[2],
                    }
                    for row in cursor.fetchall()
                ]
            if executions:
                cursor.execute(
                    f"""
                    SELECT e.id, e.work_stage_id, e.status, e.assigned_user_id,
                           e.revision, e.assigned_at, e.started_at, e.completed_at,
                           p.reason, p.paused_at,
                           CASE WHEN e.started_at IS NOT NULL THEN
                             greatest(0, floor(extract(epoch FROM
                             (coalesce(e.completed_at, statement_timestamp()) - e.started_at -
                              coalesce((SELECT sum(coalesce(t.resumed_at, statement_timestamp()) - t.paused_at)
                                        FROM pi4.stage_pauses t WHERE t.execution_id=e.id), interval '0')))))::bigint
                           END
                    FROM {_table_name('stage_executions')} e
                    JOIN {_table_name('work_stages')} s ON s.id = e.work_stage_id
                    LEFT JOIN {_table_name('stage_pauses')} p
                      ON p.execution_id = e.id AND p.resumed_at IS NULL
                    WHERE e.work_id = %s
                    ORDER BY s.position, s.id
                    """,
                    [work_id],
                )
                work["executions"] = [
                    {
                        "id": str(row[0]),
                        "stageId": str(row[1]),
                        "status": row[2],
                        "assigneeId": str(row[3]) if row[3] else None,
                        "revision": row[4],
                        "assignedAt": row[5].isoformat() if row[5] else None,
                        "startedAt": row[6].isoformat() if row[6] else None,
                        "completedAt": row[7].isoformat() if row[7] else None,
                        "activeSeconds": row[10],
                        "pauseReason": row[8],
                        "pausedAt": row[9].isoformat() if row[9] else None,
                    }
                    for row in cursor.fetchall()
                ]
            if stages_only:
                return Response({"data": work["stages"]})
            if executions:
                return Response({"data": work["executions"]})
            return Response({"data": work})
    except DatabaseError:
        return _error("DATABASE_UNAVAILABLE", status.HTTP_503_SERVICE_UNAVAILABLE)


@never_cache
@api_view(["GET"])
def production_works(request):
    actor, denied = _collaborator(request)
    if denied is not None:
        return denied
    assignee = request.GET.get("assignee")
    if assignee not in {"me", "unassigned"}:
        return _error("VALIDATION_ERROR", status.HTTP_400_BAD_REQUEST)
    selected_status = request.GET.get("status")
    if selected_status is not None and selected_status not in {
        "AVAILABLE", "IN_PROGRESS", "PAUSED", "COMPLETED",
    }:
        return _error("VALIDATION_ERROR", status.HTTP_400_BAD_REQUEST)
    if assignee == "unassigned" and selected_status not in {None, "AVAILABLE"}:
        return _error("VALIDATION_ERROR", status.HTTP_400_BAD_REQUEST)
    search = request.GET.get("q", "").strip().lower()
    type_filter = request.GET.get("type", "").strip()
    stage_filter = request.GET.get("stage", "").strip()
    sort = request.GET.get("sort", "id")
    if (
        len(search) > 100
        or len(type_filter) > 100
        or len(stage_filter) > 100
        or sort not in {"id", "updated"}
    ):
        return _error("VALIDATION_ERROR", status.HTTP_400_BAD_REQUEST)

    def prefix(value):
        return value.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"

    try:
        if not _workflow_tables_ready():
            return _workflow_unavailable()
        limit, offset = _cursor_offset(request)
        with connection.cursor() as cursor:
            if not _is_eligible(cursor, actor.id):
                return _error("FORBIDDEN", status.HTTP_403_FORBIDDEN)
            query = _active_work_select()
            if assignee == "me":
                query += " AND e.assigned_user_id = %s"
                params = [actor.id]
                if selected_status is not None:
                    query += " AND e.status = %s"
                    params.append(selected_status)
            else:
                query += " AND e.status = 'AVAILABLE' AND e.assigned_user_id IS NULL"
                params = []
            if search:
                pattern = prefix(search)
                query += f"""
                  AND (
                    w.id::text LIKE %s ESCAPE '!'
                    OR lower(w.type_name_snapshot) LIKE lower(%s) ESCAPE '!'
                    OR EXISTS (
                      SELECT 1 FROM {_table_name('work_stages')} matching_stage
                      WHERE matching_stage.work_id = w.id
                        AND lower(matching_stage.name_snapshot) LIKE lower(%s) ESCAPE '!'
                    )
                  )
                """
                params.extend((pattern, pattern, pattern))
            if type_filter:
                query += " AND lower(w.type_name_snapshot) LIKE lower(%s) ESCAPE '!'"
                params.append(prefix(type_filter))
            if stage_filter:
                query += f"""
                  AND EXISTS (
                    SELECT 1 FROM {_table_name('work_stages')} matching_stage
                    WHERE matching_stage.work_id = w.id
                      AND lower(matching_stage.name_snapshot) LIKE lower(%s) ESCAPE '!'
                  )
                """
                params.append(prefix(stage_filter))
            ordering = (
                "last_updated_at DESC NULLS LAST, w.id, s.position"
                if sort == "updated"
                else "w.id, s.position"
            )
            cursor.execute(
                query + f" ORDER BY {ordering} LIMIT %s OFFSET %s",
                [*params, limit + 1, offset],
            )
            rows = cursor.fetchall()
        has_more = len(rows) > limit
        rows = rows[:limit]
        next_cursor = str(offset + limit) if has_more else None
        return Response({
            "data": [_queue_row(row) for row in rows],
            "page": {
                "limit": limit,
                "nextCursor": next_cursor,
                "hasMore": has_more,
            },
        })
    except WorkflowError as error:
        return _error(error.code, error.http_status)
    except DatabaseError:
        return _error("DATABASE_UNAVAILABLE", status.HTTP_503_SERVICE_UNAVAILABLE)


@never_cache
@api_view(["GET"])
def work_snapshot(request, work_id):
    if "Authorization" in request.headers:
        return _operational_work_response(request, work_id)
    return _snapshot_response(request, work_id)


@never_cache
@api_view(["GET"])
def work_stage_snapshots(request, work_id):
    if "Authorization" in request.headers:
        return _operational_work_response(request, work_id, stages_only=True)
    return _snapshot_response(request, work_id, stages_only=True)


@never_cache
@api_view(["GET"])
def work_executions(request, work_id):
    return _operational_work_response(request, work_id, executions=True)


@never_cache
@api_view(["GET"])
def work_events(request, work_id):
    actor, denied = _internal_actor(request)
    if denied is not None:
        return denied
    try:
        if not _workflow_tables_ready():
            return _workflow_unavailable()
        limit, offset = _cursor_offset(request)
        with connection.cursor() as cursor:
            if not _can_read(cursor, work_id, actor):
                return _error("NOT_FOUND", status.HTTP_404_NOT_FOUND)
            cursor.execute(
                f"""
                SELECT ev.id, ev.execution_id, ev.actor_user_id, ev.operation,
                       ev.assignee_user_id, ev.occurred_at, ev.work_revision,
                       CASE WHEN ev.operation = 'PAUSE' THEN (
                         SELECT p.reason FROM {_table_name('stage_pauses')} p
                         WHERE p.execution_id = ev.execution_id
                           AND p.paused_at <= ev.occurred_at
                         ORDER BY p.paused_at DESC LIMIT 1
                       ) WHEN ev.operation = 'FORWARD' THEN (
                         SELECT r.reason FROM {_table_name('production_event_reasons')} r
                         WHERE r.event_id = ev.id
                       ) ELSE NULL END
                FROM {_table_name('production_events')} ev
                WHERE ev.work_id = %s
                ORDER BY ev.work_revision DESC, ev.event_sequence DESC
                LIMIT %s OFFSET %s
                """,
                [work_id, limit + 1, offset],
            )
            rows = cursor.fetchall()
        has_more = len(rows) > limit
        rows = rows[:limit]
        return Response({
            "data": [_serialize_event(row) for row in rows],
            "page": {
                "limit": limit,
                "nextCursor": str(offset + limit) if has_more else None,
                "hasMore": has_more,
            },
        })
    except WorkflowError as error:
        return _error(error.code, error.http_status)
    except DatabaseError:
        return _error("DATABASE_UNAVAILABLE", status.HTTP_503_SERVICE_UNAVAILABLE)


def operation_id(request, actor):
    """Reuse an immutable domain row as a receipt. Do not retain request payloads."""
    key = request.headers.get("Idempotency-Key")
    if not key:
        return uuid.uuid4()
    try:
        return uuid.uuid5(uuid.UUID(str(actor.id)), str(uuid.UUID(key)))
    except ValueError:
        raise WorkflowError("INVALID_KEY", 422) from None


def reserve_operation(cursor, request, pk):
    if not request.headers.get("Idempotency-Key"):
        return
    cursor.execute("SELECT pg_advisory_xact_lock(%s)", [int.from_bytes(pk.bytes[:8], signed=True)])
    cursor.execute("""SELECT 1 FROM pi4.production_events WHERE id=%s
                      UNION ALL SELECT 1 FROM pi4.production_notes WHERE id=%s
                      UNION ALL SELECT 1 FROM pi4.production_documents WHERE id=%s""", [pk] * 3)
    if cursor.fetchone():
        raise WorkflowError("OPERATION_RECORDED", 409)


def _command_body(request):
    body = request.data
    if not isinstance(body, dict):
        raise WorkflowError("VALIDATION_ERROR", status.HTTP_422_UNPROCESSABLE_ENTITY)
    action = body.get("action")
    execution_id = body.get("executionId")
    revision = body.get("expectedRevision")
    try:
        execution_id = uuid.UUID(str(execution_id))
    except (ValueError, TypeError, AttributeError):
        raise WorkflowError("VALIDATION_ERROR", status.HTTP_422_UNPROCESSABLE_ENTITY) from None
    if (
        not isinstance(action, str)
        or action not in {"CLAIM", "START", "PAUSE", "RESUME", "COMPLETE", "FORWARD"}
        or not isinstance(revision, int)
        or isinstance(revision, bool)
        or revision < 1
    ):
        raise WorkflowError("VALIDATION_ERROR", status.HTTP_422_UNPROCESSABLE_ENTITY)
    action_fields = {"PAUSE": {"reason"}, "FORWARD": {"reason", "assigneeId"}, "COMPLETE": {"nextStageId"}}
    if set(body) != {"action", "executionId", "expectedRevision"} | action_fields.get(action, set()):
        raise WorkflowError("VALIDATION_ERROR", status.HTTP_422_UNPROCESSABLE_ENTITY)
    return body, action, execution_id, revision


@never_cache
@api_view(["POST"])
@parser_classes([JSONParser])
def execution_command(request, work_id):
    actor, denied = _collaborator(request)
    if denied is not None:
        return denied
    try:
        if not _workflow_tables_ready():
            return _workflow_unavailable()
        body, action, execution_id, expected_revision = _command_body(request)
        reason = body.get("reason", "")
        if action in {"PAUSE", "FORWARD"} and (
            not isinstance(reason, str) or not reason.strip() or len(reason) > 1000 or "\x00" in reason
        ):
            raise WorkflowError("VALIDATION_ERROR", status.HTTP_422_UNPROCESSABLE_ENTITY)
        recipient = None
        if action == "FORWARD":
            try:
                recipient = uuid.UUID(str(body.get("assigneeId")))
            except (ValueError, TypeError, AttributeError):
                raise WorkflowError("VALIDATION_ERROR", status.HTTP_422_UNPROCESSABLE_ENTITY) from None

        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                f"""SELECT o.id FROM {_table_name('orders')} o
                    JOIN {_table_name('works')} w ON w.order_id=o.id
                    WHERE w.id=%s FOR UPDATE OF o""",
                [work_id],
            )
            if cursor.fetchone() is None:
                raise WorkflowError("NOT_FOUND", status.HTTP_404_NOT_FOUND)
            cursor.execute(
                f"""
                SELECT revision FROM {_table_name('production_workflows')}
                WHERE work_id = %s FOR UPDATE
                """,
                [work_id],
            )
            workflow = cursor.fetchone()
            if workflow is None:
                raise WorkflowError("NOT_FOUND", status.HTTP_404_NOT_FOUND)
            cursor.execute(
                f"""
                SELECT e.id, e.work_stage_id, e.status, e.assigned_user_id,
                       e.revision, s.position
                FROM {_table_name('stage_executions')} e
                JOIN {_table_name('work_stages')} s ON s.id = e.work_stage_id
                WHERE e.work_id = %s
                ORDER BY s.position, s.id
                FOR UPDATE OF e
                """,
                [work_id],
            )
            executions = cursor.fetchall()
            selected = next((row for row in executions if row[0] == execution_id), None)
            # Serialise with changes of eligibility, including cross-forwards.
            cursor.execute(
                f"""SELECT user_id FROM {_table_name('production_eligibilities')}
                    WHERE user_id IN (%s,%s) ORDER BY user_id FOR SHARE""",
                [actor.id, recipient],
            )
            if not _is_eligible(cursor, actor.id):
                raise WorkflowError("NOT_FOUND", status.HTTP_404_NOT_FOUND)
            if selected is None:
                raise WorkflowError("NOT_FOUND", status.HTTP_404_NOT_FOUND)
            if not _has_work_access(cursor, work_id, actor.id):
                if (
                    action == "CLAIM"
                    and selected[2] == "AVAILABLE"
                    and selected[3] is not None
                ):
                    raise WorkflowError("INVALID_TRANSITION", status.HTTP_409_CONFLICT)
                raise WorkflowError("NOT_FOUND", status.HTTP_404_NOT_FOUND)
            event_id = operation_id(request, actor)
            reserve_operation(cursor, request, event_id)
            if selected[4] != expected_revision:
                raise WorkflowError("STALE_REVISION", status.HTTP_409_CONFLICT)
            _, stage_id, current_status, current_assignee, _, position = selected
            next_execution = next(
                (row for row in executions if row[5] == position + 1), None
            )
            assignee_id = current_assignee
            now_fields = ""
            if action == "CLAIM":
                valid = current_status == "AVAILABLE" and current_assignee is None
                if valid:
                    assignee_id = actor.id
                    now_fields = ", assigned_at = clock_timestamp()"
            elif action == "START":
                valid = current_status == "AVAILABLE" and current_assignee == actor.id
                now_fields = ", started_at = clock_timestamp()"
                current_status = "IN_PROGRESS"
            elif action == "PAUSE":
                valid = current_status == "IN_PROGRESS" and current_assignee == actor.id
                current_status = "PAUSED"
            elif action == "RESUME":
                valid = current_status == "PAUSED" and current_assignee == actor.id
                current_status = "IN_PROGRESS"
            elif action == "COMPLETE":
                valid = current_status == "IN_PROGRESS" and current_assignee == actor.id
                requested_next = body.get("nextStageId")
                expected_next = str(next_execution[1]) if next_execution else None
                if requested_next != expected_next:
                    raise WorkflowError("INVALID_TRANSITION", status.HTTP_409_CONFLICT)
                current_status = "COMPLETED"
                now_fields = ", completed_at = clock_timestamp()"
            else:
                valid = (
                    current_status == "AVAILABLE"
                    and current_assignee == actor.id
                    and recipient is not None
                )
                assignee_id = recipient
                now_fields = ", assigned_at = clock_timestamp()"
                current_status = "AVAILABLE"
            if not valid:
                raise WorkflowError("INVALID_TRANSITION", status.HTTP_409_CONFLICT)
            if action == "FORWARD" and (recipient == actor.id or not _is_eligible(cursor, recipient)):
                raise WorkflowError("INVALID_RECIPIENT", status.HTTP_422_UNPROCESSABLE_ENTITY)
            if action == "PAUSE":
                cursor.execute(
                    f"""
                    INSERT INTO {_table_name('stage_pauses')}
                      (id, execution_id, paused_by_user_id, reason)
                    VALUES (%s, %s, %s, %s)
                    """,
                    [uuid.uuid4(), execution_id, actor.id, reason.strip()],
                )
            elif action == "RESUME":
                cursor.execute(
                    f"""
                    UPDATE {_table_name('stage_pauses')}
                    SET resumed_by_user_id = %s, resumed_at = clock_timestamp()
                    WHERE execution_id = %s AND resumed_at IS NULL
                    """,
                    [actor.id, execution_id],
                )
                if cursor.rowcount != 1:
                    raise WorkflowError("INVALID_TRANSITION", status.HTTP_409_CONFLICT)
            cursor.execute(
                f"""
                UPDATE {_table_name('stage_executions')}
                SET status = %s, assigned_user_id = %s, revision = revision + 1
                    {now_fields}
                WHERE id = %s
                RETURNING revision
                """,
                [current_status, assignee_id, execution_id],
            )
            execution_revision = cursor.fetchone()[0]
            cursor.execute(
                f"""
                UPDATE {_table_name('production_workflows')}
                SET revision = revision + 1
                WHERE work_id = %s
                RETURNING revision
                """,
                [work_id],
            )
            work_revision = cursor.fetchone()[0]
            event_ids = [event_id]
            cursor.execute(
                f"""
                INSERT INTO {_table_name('production_events')}
                  (id, work_id, execution_id, actor_user_id, operation,
                   assignee_user_id, work_revision, event_sequence)
                VALUES (%s, %s, %s, %s, %s, %s, %s, 1)
                """,
                [
                    event_ids[0], work_id, execution_id, actor.id, action,
                    assignee_id, work_revision,
                ],
            )
            if action == "FORWARD":
                cursor.execute(
                    f"""
                    INSERT INTO {_table_name('production_event_reasons')}
                      (event_id, reason)
                    VALUES (%s, %s)
                    """,
                    [event_ids[0], reason.strip()],
                )
            successor = None
            if action == "COMPLETE" and next_execution:
                cursor.execute(
                    f"""
                    UPDATE {_table_name('stage_executions')}
                    SET status = 'AVAILABLE', revision = revision + 1
                    WHERE id = %s AND status = 'BLOCKED'
                    RETURNING id, work_stage_id, revision
                    """,
                    [next_execution[0]],
                )
                next_row = cursor.fetchone()
                if next_row is None:
                    raise WorkflowError("INVALID_TRANSITION", status.HTTP_409_CONFLICT)
                successor = {
                    "executionId": str(next_row[0]),
                    "stageId": str(next_row[1]),
                    "revision": next_row[2],
                    "status": "AVAILABLE",
                }
                event_ids.append(uuid.uuid4())
                cursor.execute(
                    f"""
                    INSERT INTO {_table_name('production_events')}
                      (id, work_id, execution_id, actor_user_id, operation,
                       assignee_user_id, work_revision, event_sequence)
                    VALUES (%s, %s, %s, %s, 'NEXT_AVAILABLE', NULL, %s, 2)
                    """,
                    [event_ids[1], work_id, next_execution[0], actor.id, work_revision],
                )
        return Response({
            "data": {
                "workId": str(work_id),
                "executionId": str(execution_id),
                "status": current_status,
                "revision": execution_revision,
                "workRevision": work_revision,
                "eventIds": [str(event_id) for event_id in event_ids],
                "successor": successor,
            },
        })
    except WorkflowError as error:
        return _error(error.code, error.http_status)
    except DatabaseError:
        return _error("DATABASE_UNAVAILABLE", status.HTTP_503_SERVICE_UNAVAILABLE)
