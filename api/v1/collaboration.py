import hashlib
import os
import struct
import uuid
from pathlib import Path

from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.http import FileResponse
from django.views.decorators.cache import never_cache
from rest_framework import status
from rest_framework.decorators import api_view, parser_classes
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.response import Response

from .production import (
    operation_id, reserve_operation,
    WorkflowError,
    _collaborator,
    _cursor_offset,
    _error,
    _can_read,
    _internal_actor,
    _is_eligible,
    _table_name,
    _workflow_tables_ready,
)


MAX_DOCUMENT_BYTES = 50 * 1024 * 1024
DOCUMENT_TYPES = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".stl": "model/stl",
}


def _tables_unavailable():
    return _error("PRODUCTION_NOT_CONFIGURED", status.HTTP_503_SERVICE_UNAVAILABLE)


def _require_work_access(cursor, work_id, actor, *, lock=False):
    if lock:
        cursor.execute(
            f"SELECT work_id FROM {_table_name('production_workflows')} WHERE work_id=%s FOR UPDATE",
            [work_id],
        )
        if cursor.fetchone() is None:
            raise WorkflowError("NOT_FOUND", 404)
    if not _can_read(cursor, work_id, actor):
        raise WorkflowError("NOT_FOUND", status.HTTP_404_NOT_FOUND)


def _validate_stage(cursor, work_id, stage_id):
    if stage_id is None:
        return
    cursor.execute(
        f"""
        SELECT EXISTS (
          SELECT 1 FROM {_table_name('work_stages')}
          WHERE work_id = %s AND id = %s
        )
        """,
        [work_id, stage_id],
    )
    if not cursor.fetchone()[0]:
        raise WorkflowError("VALIDATION_ERROR", status.HTTP_422_UNPROCESSABLE_ENTITY)


def _page(limit, offset, rows):
    has_more = len(rows) > limit
    rows = rows[:limit]
    return {
        "data": rows,
        "page": {
            "limit": limit,
            "nextCursor": str(offset + limit) if has_more else None,
            "hasMore": has_more,
        },
    }


def _note(row):
    return {
        "id": str(row[0]),
        "workId": str(row[1]),
        "stageId": str(row[2]) if row[2] else None,
        "authorId": str(row[3]),
        "authorName": row[4],
        "content": row[5],
        "createdAt": row[6].isoformat(),
    }


def _document(row):
    return {
        "id": str(row[0]),
        "workId": str(row[1]),
        "stageId": str(row[2]) if row[2] else None,
        "authorId": str(row[3]),
        "authorName": row[4],
        "name": row[5],
        "mediaType": row[6],
        "sizeBytes": row[7],
        "createdAt": row[8].isoformat(),
        "downloadUrl": f"/api/v1/works/{row[1]}/documents/{row[0]}",
    }


def _upload_error():
    return _error("VALIDATION_ERROR", status.HTTP_422_UNPROCESSABLE_ENTITY)


def _filename(value):
    if not isinstance(value, str) or not value or len(value) > 255:
        return None
    if "/" in value or "\\" in value or value in {".", ".."}:
        return None
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        return None
    return value


def _validate_document(upload, extension):
    media_type = DOCUMENT_TYPES[extension]
    size = 0
    digest = hashlib.sha256()
    prefix = bytearray()
    tail = bytearray()
    root = Path(settings.PI4_PRIVATE_DOCUMENT_ROOT)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    document_id = uuid.uuid4()
    storage_key = document_id.hex
    temporary_path = root / f".{storage_key}.upload"
    final_path = root / storage_key

    validated = False
    try:
        with temporary_path.open("xb") as target:
            for chunk in upload.chunks():
                size += len(chunk)
                if size > MAX_DOCUMENT_BYTES:
                    raise WorkflowError(
                        "DOCUMENT_TOO_LARGE", status.HTTP_413_REQUEST_ENTITY_TOO_LARGE
                    )
                digest.update(chunk)
                if len(prefix) < 512:
                    prefix.extend(chunk[: 512 - len(prefix)])
                tail.extend(chunk)
                if len(tail) > 512:
                    del tail[:-512]
                target.write(chunk)
        if size == 0:
            raise WorkflowError("VALIDATION_ERROR", status.HTTP_422_UNPROCESSABLE_ENTITY)

        valid = False
        if extension == ".pdf":
            valid = bytes(prefix).startswith(b"%PDF-") and bytes(tail).rstrip().endswith(
                b"%%EOF"
            )
        elif extension in {".jpg", ".jpeg"}:
            valid = bytes(prefix).startswith(b"\xff\xd8\xff") and bytes(tail).endswith(
                b"\xff\xd9"
            )
        elif extension == ".png":
            valid = bytes(prefix).startswith(b"\x89PNG\r\n\x1a\n") and b"IEND" in tail
        elif extension == ".stl":
            header = bytes(prefix)
            if len(header) >= 84:
                triangles = struct.unpack_from("<I", header, 80)[0]
                valid = triangles > 0 and size == 84 + 50 * triangles
            if not valid:
                valid = (
                    bytes(prefix).lstrip().lower().startswith(b"solid")
                    and b"endsolid" in bytes(tail).lower()
                )
        if not valid:
            raise WorkflowError(
                "DOCUMENT_CONTENT_MISMATCH", status.HTTP_422_UNPROCESSABLE_ENTITY
            )
        validated = True
        return (
            document_id,
            uuid.UUID(storage_key),
            size,
            digest.hexdigest(),
            media_type,
            temporary_path,
            final_path,
        )
    finally:
        if not validated:
            temporary_path.unlink(missing_ok=True)


@never_cache
@api_view(["GET", "POST"])
@parser_classes([JSONParser, MultiPartParser])
def work_notes(request, work_id):
    actor, denied = _internal_actor(request)
    if denied is not None:
        return denied
    try:
        if not _workflow_tables_ready():
            return _tables_unavailable()
        if request.method == "GET":
            limit, offset = _cursor_offset(request)
            with connection.cursor() as cursor:
                _require_work_access(cursor, work_id, actor)
                cursor.execute(
                    f"""
                    SELECT n.id, n.work_id, n.work_stage_id, n.author_user_id,
                           u.display_name, n.content, n.created_at
                    FROM {_table_name('production_notes')} n
                    JOIN {_table_name('users')} u ON u.id = n.author_user_id
                    WHERE n.work_id = %s
                    ORDER BY n.created_at, n.id
                    LIMIT %s OFFSET %s
                    """,
                    [work_id, limit + 1, offset],
                )
                rows = [_note(row) for row in cursor.fetchall()]
            return Response(_page(limit, offset, rows))

        body = request.data
        content = body.get("content") if isinstance(body, dict) else None
        stage_id = body.get("stageId") if isinstance(body, dict) else None
        if (
            not isinstance(content, str)
            or "\x00" in content
            or not content.strip()
            or len(content.strip()) > 4000
        ):
            return _upload_error()
        if stage_id is not None:
            try:
                stage_id = uuid.UUID(str(stage_id))
            except (TypeError, ValueError, AttributeError):
                return _upload_error()
        note_id = operation_id(request, actor)
        with transaction.atomic(), connection.cursor() as cursor:
            _require_work_access(cursor, work_id, actor, lock=True)
            _validate_stage(cursor, work_id, stage_id)
            reserve_operation(cursor, request, note_id)
            cursor.execute(
                f"""
                INSERT INTO {_table_name('production_notes')}
                  (id, work_id, work_stage_id, author_user_id, content)
                VALUES (%s, %s, %s, %s, %s)
                RETURNING created_at
                """,
                [note_id, work_id, stage_id, actor.id, content.strip()],
            )
            created_at = cursor.fetchone()[0]
            cursor.execute(
                f"SELECT display_name FROM {_table_name('users')} WHERE id = %s",
                [actor.id],
            )
            author_name = cursor.fetchone()[0]
        return Response(
            {"data": _note((note_id, work_id, stage_id, actor.id, author_name, content.strip(), created_at))},
            status=status.HTTP_201_CREATED,
        )
    except WorkflowError as error:
        return _error(error.code, error.http_status)
    except DatabaseError:
        return _error("DATABASE_UNAVAILABLE", status.HTTP_503_SERVICE_UNAVAILABLE)


@never_cache
@api_view(["GET", "POST"])
@parser_classes([JSONParser, MultiPartParser])
def work_documents(request, work_id):
    actor, denied = _internal_actor(request)
    if denied is not None:
        return denied
    try:
        if not _workflow_tables_ready():
            return _tables_unavailable()
        if request.method == "GET":
            limit, offset = _cursor_offset(request)
            with connection.cursor() as cursor:
                _require_work_access(cursor, work_id, actor)
                cursor.execute(
                    f"""
                    SELECT d.id, d.work_id, d.work_stage_id, d.uploaded_by_user_id,
                           u.display_name, d.original_name, d.media_type,
                           d.size_bytes, d.created_at
                    FROM {_table_name('production_documents')} d
                    JOIN {_table_name('users')} u ON u.id = d.uploaded_by_user_id
                    WHERE d.work_id = %s
                    ORDER BY d.created_at DESC, d.id DESC
                    LIMIT %s OFFSET %s
                    """,
                    [work_id, limit + 1, offset],
                )
                rows = [_document(row) for row in cursor.fetchall()]
            return Response(_page(limit, offset, rows))

        with connection.cursor() as cursor:
            _require_work_access(cursor, work_id, actor)
        body = request.data
        if set(body) - {"file", "stageId"} or len(request.FILES.getlist("file")) != 1:
            return _upload_error()
        upload = request.FILES.get("file")
        filename = _filename(getattr(upload, "name", None))
        if upload is None or filename is None:
            return _upload_error()
        extension = Path(filename).suffix.lower()
        if extension not in DOCUMENT_TYPES:
            return _upload_error()
        stage_id = body.get("stageId") if isinstance(body, dict) else None
        if stage_id is not None:
            try:
                stage_id = uuid.UUID(str(stage_id))
            except (TypeError, ValueError, AttributeError):
                return _upload_error()

        receipt_id = operation_id(request, actor) if request.headers.get("Idempotency-Key") else None
        validated = _validate_document(upload, extension)
        (
            document_id,
            storage_key,
            size,
            sha256,
            media_type,
            temporary_path,
            final_path,
        ) = validated
        persisted = False
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                _require_work_access(cursor, work_id, actor, lock=True)
                _validate_stage(cursor, work_id, stage_id)
                if receipt_id is not None:
                    # File storage keeps its own fresh random key, even for retries.
                    document_id = receipt_id
                    reserve_operation(cursor, request, document_id)
                os.replace(temporary_path, final_path)
                cursor.execute(
                    f"""
                    INSERT INTO {_table_name('production_documents')}
                      (id, work_id, work_stage_id, uploaded_by_user_id,
                       original_name, media_type, size_bytes, storage_key, sha256)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING created_at
                    """,
                    [
                        document_id, work_id, stage_id, actor.id, filename,
                        media_type, size, storage_key, sha256,
                    ],
                )
                created_at = cursor.fetchone()[0]
                cursor.execute(
                    f"SELECT display_name FROM {_table_name('users')} WHERE id = %s",
                    [actor.id],
                )
                author_name = cursor.fetchone()[0]
            persisted = True
        finally:
            if not persisted:
                temporary_path.unlink(missing_ok=True)
                final_path.unlink(missing_ok=True)
        return Response(
            {
                "data": _document(
                    (
                        document_id, work_id, stage_id, actor.id, author_name,
                        filename, media_type, size, created_at,
                    )
                )
            },
            status=status.HTTP_201_CREATED,
        )
    except WorkflowError as error:
        return _error(error.code, error.http_status)
    except OSError:
        return _error("PRIVATE_STORAGE_UNAVAILABLE", status.HTTP_503_SERVICE_UNAVAILABLE)
    except DatabaseError:
        return _error("DATABASE_UNAVAILABLE", status.HTTP_503_SERVICE_UNAVAILABLE)


@never_cache
@api_view(["GET"])
def download_work_document(request, work_id, document_id):
    actor, denied = _internal_actor(request)
    if denied is not None:
        return denied
    try:
        if not _workflow_tables_ready():
            return _tables_unavailable()
        with connection.cursor() as cursor:
            _require_work_access(cursor, work_id, actor)
            cursor.execute(
                f"""
                SELECT original_name, media_type, storage_key, size_bytes, sha256
                FROM {_table_name('production_documents')}
                WHERE id = %s AND work_id = %s
                """,
                [document_id, work_id],
            )
            row = cursor.fetchone()
        if row is None:
            return _error("NOT_FOUND", status.HTTP_404_NOT_FOUND)

        root = Path(settings.PI4_PRIVATE_DOCUMENT_ROOT).resolve()
        path = (root / row[2].hex).resolve(strict=True)
        if root not in path.parents or not path.is_file():
            return _error("PRIVATE_STORAGE_UNAVAILABLE", status.HTTP_503_SERVICE_UNAVAILABLE)
        stream = path.open("rb")
        try:
            if os.fstat(stream.fileno()).st_size != row[3] or hashlib.file_digest(stream, "sha256").hexdigest() != row[4]:
                stream.close()
                return _error("PRIVATE_STORAGE_UNAVAILABLE", 503)
            stream.seek(0)
        except OSError:
            stream.close()
            raise
        response = FileResponse(
            stream,
            as_attachment=True,
            filename=row[0],
            content_type=row[1],
        )
        response["Cache-Control"] = "no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response
    except WorkflowError as error:
        return _error(error.code, error.http_status)
    except FileNotFoundError:
        return _error("PRIVATE_STORAGE_UNAVAILABLE", status.HTTP_503_SERVICE_UNAVAILABLE)
    except OSError:
        return _error("PRIVATE_STORAGE_UNAVAILABLE", status.HTTP_503_SERVICE_UNAVAILABLE)
    except DatabaseError:
        return _error("DATABASE_UNAVAILABLE", status.HTTP_503_SERVICE_UNAVAILABLE)


NOTIFICATION_ACCESS = f"""
(
  EXISTS (
    SELECT 1 FROM {_table_name('stage_executions')} e
    WHERE e.work_id = n.work_id
      AND e.status IN ('AVAILABLE', 'IN_PROGRESS', 'PAUSED')
      AND (e.assigned_user_id IS NULL OR e.assigned_user_id = %s)
  )
  OR (
    NOT EXISTS (
      SELECT 1 FROM {_table_name('stage_executions')} e
      WHERE e.work_id = n.work_id
        AND e.status IN ('AVAILABLE', 'IN_PROGRESS', 'PAUSED')
    )
    AND EXISTS (
      SELECT 1 FROM {_table_name('stage_executions')} e
      WHERE e.work_id = n.work_id
        AND e.status = 'COMPLETED'
        AND e.assigned_user_id = %s
    )
  )
)
"""


def _notification(row):
    labels = {
        "WORK_ASSIGNED": "Trabalho atribuído",
        "STAGE_AVAILABLE": "Etapa disponível",
        "STATE_CHANGED": "Estado do trabalho atualizado",
        "NOTE_ADDED": "Nova nota no trabalho",
        "DOCUMENT_ADDED": "Novo documento no trabalho",
    }
    return {
        "id": str(row[0]),
        "type": row[1],
        "title": labels[row[1]],
        "workId": str(row[2]),
        "stageId": str(row[3]) if row[3] else None,
        "createdAt": row[4].isoformat(),
        "readAt": row[5].isoformat() if row[5] else None,
    }


@never_cache
@api_view(["GET"])
def notifications(request):
    actor, denied = _collaborator(request)
    if denied is not None:
        return denied
    try:
        if not _workflow_tables_ready():
            return _tables_unavailable()
        limit, offset = _cursor_offset(request)
        with connection.cursor() as cursor:
            if not _is_eligible(cursor, actor.id):
                return _error("FORBIDDEN", status.HTTP_403_FORBIDDEN)
            cursor.execute(
                f"""
                SELECT n.id, n.notification_type, n.work_id, n.work_stage_id,
                       n.created_at, n.read_at
                FROM {_table_name('production_notifications')} n
                WHERE n.recipient_user_id = %s AND {NOTIFICATION_ACCESS}
                ORDER BY n.created_at DESC, n.id DESC
                LIMIT %s OFFSET %s
                """,
                [actor.id, actor.id, actor.id, limit + 1, offset],
            )
            page = _page(limit, offset, [_notification(row) for row in cursor.fetchall()])
            cursor.execute(
                f"""
                SELECT count(*)
                FROM {_table_name('production_notifications')} n
                WHERE n.recipient_user_id = %s AND n.read_at IS NULL
                  AND {NOTIFICATION_ACCESS}
                """,
                [actor.id, actor.id, actor.id],
            )
            page["unreadCount"] = cursor.fetchone()[0]
        return Response(page)
    except WorkflowError as error:
        return _error(error.code, error.http_status)
    except DatabaseError:
        return _error("DATABASE_UNAVAILABLE", status.HTTP_503_SERVICE_UNAVAILABLE)


@never_cache
@api_view(["POST"])
def mark_notification_read(request, notification_id):
    actor, denied = _collaborator(request)
    if denied is not None:
        return denied
    try:
        if not _workflow_tables_ready():
            return _tables_unavailable()
        with transaction.atomic(), connection.cursor() as cursor:
            if not _is_eligible(cursor, actor.id):
                return _error("FORBIDDEN", status.HTTP_403_FORBIDDEN)
            cursor.execute(
                f"""
                UPDATE {_table_name('production_notifications')} n
                SET read_at = COALESCE(read_at, clock_timestamp())
                WHERE n.id = %s AND n.recipient_user_id = %s
                  AND {NOTIFICATION_ACCESS}
                RETURNING n.id
                """,
                [notification_id, actor.id, actor.id, actor.id],
            )
            if cursor.fetchone() is None:
                return _error("NOT_FOUND", status.HTTP_404_NOT_FOUND)
        return Response({"data": {"id": str(notification_id), "read": True}})
    except DatabaseError:
        return _error("DATABASE_UNAVAILABLE", status.HTTP_503_SERVICE_UNAVAILABLE)


@never_cache
@api_view(["POST"])
def mark_all_notifications_read(request):
    actor, denied = _collaborator(request)
    if denied is not None:
        return denied
    try:
        if not _workflow_tables_ready():
            return _tables_unavailable()
        with transaction.atomic(), connection.cursor() as cursor:
            if not _is_eligible(cursor, actor.id):
                return _error("FORBIDDEN", status.HTTP_403_FORBIDDEN)
            cursor.execute(
                f"""
                UPDATE {_table_name('production_notifications')} n
                SET read_at = clock_timestamp()
                WHERE n.recipient_user_id = %s AND n.read_at IS NULL
                  AND {NOTIFICATION_ACCESS}
                """,
                [actor.id, actor.id, actor.id],
            )
            updated = cursor.rowcount
        return Response({"data": {"updatedCount": updated}})
    except DatabaseError:
        return _error("DATABASE_UNAVAILABLE", status.HTTP_503_SERVICE_UNAVAILABLE)
