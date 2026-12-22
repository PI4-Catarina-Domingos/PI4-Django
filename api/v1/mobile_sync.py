"""Versioned, minimal mobile projections. No clinical text enters the offline cache."""
import hashlib
import json
from uuid import UUID, uuid5

from apps.core.access import record_read
from django.db import connection
from django.utils import timezone

from .core_http import Problem, allow, endpoint, ok, require
from .production import _active_work_select, _is_eligible, _workflow_tables_ready

PAGE = 80


def _version(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _rows(actor, cursor):
    if actor.clinic:
        cursor.execute("""
            SELECT o.id, o.status, o.created_at, count(w.id)
            FROM pi4.orders o LEFT JOIN pi4.works w ON w.order_id=o.id
            WHERE o.clinic_id=%s GROUP BY o.id ORDER BY o.created_at DESC,o.id
        """, [actor.clinic])
        return [{"id": str(pk), "status": state, "createdAt": created.isoformat(),
                 "workCount": count} for pk, state, created, count in cursor.fetchall()]
    if not _workflow_tables_ready() or not _is_eligible(cursor, actor.id):
        return []
    cursor.execute(_active_work_select() + """
        AND (e.assigned_user_id=%s OR
             (e.status='AVAILABLE' AND e.assigned_user_id IS NULL))
        ORDER BY w.id
    """, [actor.id])
    return [{"id": str(r[0]), "status": r[8], "revision": r[9], "mine": r[10] is not None,
             "executionId": str(r[5])} for r in cursor.fetchall()]


@endpoint("POST")
def synchronize(request, actor, body):
    allow("Authorization" in request.headers and actor.role in ("COLLABORATOR", "CLINIC"))
    require(body.keys() <= {"offset", "snapshot", "since", "known"})
    offset, known = body.get("offset", 0), body.get("known", {})
    require(type(offset) is int and offset >= 0 and offset % PAGE == 0)
    require(isinstance(known, dict) and len(known) <= PAGE and
            all(isinstance(s, str) and len(s) == 64 for s in known.values()))
    with connection.cursor() as cursor:
        rows = _rows(actor, cursor)
    version = _version([str(actor.id), str(actor.clinic), actor.role, rows])
    meta = {"cursor": version, "serverAt": timezone.now().isoformat()}
    if not offset and body.get("since") == version:
        return ok({**meta, "unchanged": True})
    if offset and (body.get("snapshot") != version or offset >= len(rows)):
        raise Problem(409, "STALE_SNAPSHOT", "Reinicie a sincronização.")
    record_read(actor, "mobile_sync")
    page = rows[offset:offset + PAGE]
    # The complete manifest is authoritative, including removals and reassignment.
    versions = {row["id"]: _version(row) for row in page}
    return ok({**meta, "ids": list(versions), "versions": versions,
               "changes": [r for r in page if versions[r["id"]] != known.get(r["id"])],
               "next": offset + PAGE if offset + PAGE < len(rows) else None})


@endpoint("GET")
def receipt(request, actor, body, key):
    allow("Authorization" in request.headers and actor.role == "COLLABORATOR")
    if not _workflow_tables_ready():
        raise Problem(503, "NOT_CONFIGURED", "Produção indisponível.")
    with connection.cursor() as cursor:
        allow(_is_eligible(cursor, actor.id))
        pk = uuid5(UUID(str(actor.id)), str(key))
        cursor.execute("""
            SELECT work_id, operation FROM pi4.production_events WHERE id=%s AND actor_user_id=%s
            UNION ALL SELECT work_id, 'NOTE' FROM pi4.production_notes WHERE id=%s AND author_user_id=%s
            UNION ALL SELECT work_id, 'DOCUMENT' FROM pi4.production_documents WHERE id=%s AND uploaded_by_user_id=%s
        """, [pk, actor.id] * 3)
        row = cursor.fetchone()
    return ok({"workId": str(row[0]), "action": row[1]} if row else None)
