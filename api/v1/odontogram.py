"""Patient and work FDI odontogram endpoints backed by migration 014."""
from django.conf import settings
from django.db import connection

from .auth import COOKIE_NAME
from .core_http import (
    Problem, allow, audit, endpoint, fields, found, label, ok, require,
)
from .operations import patient_details_ready, registry_ready
from .production import _has_work_access, _is_eligible, _workflow_tables_ready

ODONTOGRAM_STATUSES = ("INTERVENED", "PLANNED", "MISSING", "COMPLETED")


def odontogram_ready():
    if connection.vendor != "postgresql":
        return False
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT coalesce(has_table_privilege(to_regclass('pi4.tooth_definitions'), 'SELECT'), false)
               AND coalesce(has_table_privilege(to_regclass('pi4.patient_odontogram'), 'SELECT'), false)
               AND coalesce(has_table_privilege(to_regclass('pi4.work_teeth'), 'SELECT'), false)
        """)
        return cursor.fetchone()[0]


def odontogram_writes_enabled():
    return bool(getattr(settings, "PI4_ODONTOGRAM_WRITES_ENABLED", False))


def _configured_odontogram():
    if not odontogram_ready():
        raise Problem(503, "NOT_CONFIGURED", "O odontograma ainda não está ativado na base de dados.")


def _require_odontogram_writes_enabled():
    if not odontogram_writes_enabled():
        raise Problem(
            403,
            "ODONTOGRAM_WRITES_DISABLED",
            "A gravação clínica do odontograma está desativada enquanto os requisitos e permissões não forem confirmados.",
        )


def _valid_fdi_codes():
    with connection.cursor() as cursor:
        cursor.execute("SELECT fdi_code FROM pi4.tooth_definitions")
        return {row[0] for row in cursor.fetchall()}


def _parse_teeth_payload(body, *, allow_status):
    allowed_fields = {"teeth"}
    fields(body, allowed_fields, {"teeth"})
    raw = body["teeth"]
    require(isinstance(raw, list) and len(raw) <= 52)
    valid_codes = _valid_fdi_codes()
    seen = set()
    parsed = []
    for item in raw:
        if type(item) is int:
            code, status_value, notes_value = item, "INTERVENED", None
        elif isinstance(item, dict):
            item_allowed = {"fdiCode", "notes"} | ({"status"} if allow_status else set())
            fields(item, item_allowed, {"fdiCode"})
            code = item["fdiCode"]
            require(type(code) is int)
            status_value = item.get("status", "INTERVENED")
            if allow_status:
                require(isinstance(status_value, str) and status_value in ODONTOGRAM_STATUSES)
            raw_notes = item.get("notes")
            if raw_notes is None or (isinstance(raw_notes, str) and not raw_notes.strip()):
                notes_value = None
            else:
                notes_value = label(raw_notes, 500)
        else:
            raise Problem()
        require(code in valid_codes and code not in seen)
        seen.add(code)
        parsed.append({"fdiCode": code, "status": status_value, "notes": notes_value})
    return parsed


def _patient_odontogram_payload(patient_id, clinic_scope=None):
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT po.fdi_code, po.status, po.notes, td.dentition, td.arch, po.updated_at
            FROM pi4.patient_odontogram po
            JOIN pi4.tooth_definitions td ON td.fdi_code = po.fdi_code
            WHERE po.patient_id = %s
            ORDER BY td.quadrant, td.position
        """, [patient_id])
        teeth = [
            {
                "fdiCode": row[0],
                "status": row[1],
                "notes": row[2],
                "dentition": row[3],
                "arch": row[4],
                "updatedAt": row[5].isoformat() if row[5] else None,
            }
            for row in cursor.fetchall()
        ]
        if clinic_scope:
            cursor.execute("""
                SELECT wt.work_id, w.type_name_snapshot, o.id, wt.fdi_code, wt.notes
                FROM pi4.work_teeth wt
                JOIN pi4.works w ON w.id = wt.work_id
                JOIN pi4.orders o ON o.id = w.order_id
                WHERE o.patient_id = %s AND o.clinic_id = %s
                ORDER BY o.created_at DESC, w.position, wt.fdi_code
            """, [patient_id, clinic_scope])
        else:
            cursor.execute("""
                SELECT wt.work_id, w.type_name_snapshot, o.id, wt.fdi_code, wt.notes
                FROM pi4.work_teeth wt
                JOIN pi4.works w ON w.id = wt.work_id
                JOIN pi4.orders o ON o.id = w.order_id
                WHERE o.patient_id = %s
                ORDER BY o.created_at DESC, w.position, wt.fdi_code
            """, [patient_id])
        work_teeth = [
            {
                "workId": str(row[0]),
                "typeName": row[1],
                "orderId": str(row[2]),
                "fdiCode": row[3],
                "notes": row[4],
            }
            for row in cursor.fetchall()
        ]
    return {"patientId": str(patient_id), "teeth": teeth, "workTeeth": work_teeth}


def _work_odontogram_payload(work_id):
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT wt.fdi_code, wt.notes, td.dentition, td.arch
            FROM pi4.work_teeth wt
            JOIN pi4.tooth_definitions td ON td.fdi_code = wt.fdi_code
            WHERE wt.work_id = %s
            ORDER BY td.quadrant, td.position
        """, [work_id])
        teeth = [
            {
                "fdiCode": row[0],
                "notes": row[1],
                "dentition": row[2],
                "arch": row[3],
            }
            for row in cursor.fetchall()
        ]
    return {"workId": str(work_id), "teeth": teeth}


@endpoint("GET")
def capabilities(request, actor, body):
    allow(actor.admin or actor.clinic or actor.role == "COLLABORATOR")
    return ok({
        "patientRecords": registry_ready(),
        "patientDetails": patient_details_ready(),
        "odontogram": odontogram_ready(),
        "odontogramWritesEnabled": odontogram_writes_enabled(),
    })


@endpoint("GET")
def tooth_definitions(request, actor, body):
    allow(actor.admin or actor.clinic or actor.role == "COLLABORATOR")
    _configured_odontogram()
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT fdi_code, dentition, arch, quadrant, position
            FROM pi4.tooth_definitions
            ORDER BY quadrant, position
        """)
        rows = [
            {
                "fdiCode": row[0],
                "dentition": row[1],
                "arch": row[2],
                "quadrant": row[3],
                "position": row[4],
            }
            for row in cursor.fetchall()
        ]
    return ok(rows)


@endpoint("GET", "PUT", read_resource="patient")
def patient_odontogram(request, actor, body, pk):
    allow(actor.admin or (actor.clinic and request.method == "GET"))
    if request.method == "PUT":
        _require_odontogram_writes_enabled()
    _configured_odontogram()
    with connection.cursor() as cursor:
        lock = " FOR UPDATE" if request.method == "PUT" else ""
        if actor.clinic:
            cursor.execute(
                f"SELECT id FROM pi4.patients WHERE id = %s AND clinic_id = %s{lock}",
                [pk, actor.clinic],
            )
        else:
            cursor.execute(f"SELECT id FROM pi4.patients WHERE id = %s{lock}", [pk])
        found(cursor.fetchone())
        if request.method == "PUT":
            items = _parse_teeth_payload(body, allow_status=True)
            codes = [item["fdiCode"] for item in items]
            if codes:
                cursor.execute(
                    "DELETE FROM pi4.patient_odontogram WHERE patient_id = %s AND NOT (fdi_code = ANY(%s))",
                    [pk, codes],
                )
            else:
                cursor.execute("DELETE FROM pi4.patient_odontogram WHERE patient_id = %s", [pk])
            for item in items:
                cursor.execute("""
                    INSERT INTO pi4.patient_odontogram (patient_id, fdi_code, status, notes, updated_by_user_id)
                    VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT (patient_id, fdi_code) DO UPDATE SET
                      status = EXCLUDED.status,
                      notes = EXCLUDED.notes,
                      updated_by_user_id = EXCLUDED.updated_by_user_id
                """, [pk, item["fdiCode"], item["status"], item["notes"], actor.id])
            audit(actor, "PATIENT_ODONTOGRAM", pk, "UPDATE", ["teeth"])
    return ok(_patient_odontogram_payload(pk, clinic_scope=actor.clinic))


@endpoint("GET", "PUT")
def work_odontogram(request, actor, body, work_id):
    if actor.role == "COLLABORATOR":
        allow(request.method == "GET" and "Authorization" in request.headers and COOKIE_NAME not in request.COOKIES)
        if not _workflow_tables_ready():
            raise Problem(503, "NOT_CONFIGURED", "A fila de produção ainda não está configurada.")
    else:
        allow(actor.admin or actor.clinic)
    if request.method == "PUT":
        _require_odontogram_writes_enabled()
    _configured_odontogram()
    with connection.cursor() as cursor:
        lock = " FOR SHARE OF o" if request.method == "PUT" else ""
        cursor.execute(f"""
            SELECT w.id, o.clinic_id, o.status
            FROM pi4.works w
            JOIN pi4.orders o ON o.id = w.order_id
            WHERE w.id = %s
            {lock}
        """, [work_id])
        row = found(cursor.fetchone())
        _, work_clinic_id, order_status = row
        if actor.role == "COLLABORATOR":
            allow(_is_eligible(cursor, actor.id))
            found(True if _has_work_access(cursor, work_id, actor.id) else None)
        elif actor.clinic:
            if work_clinic_id != actor.clinic:
                found(None)
            if request.method == "PUT" and order_status not in ("Novo", "Por aceitar"):
                raise Problem(409, "CONFLICT", "A encomenda já foi aceite e o odontograma não pode ser alterado pela clínica.")
        if request.method == "PUT":
            items = _parse_teeth_payload(body, allow_status=False)
            codes = [item["fdiCode"] for item in items]
            if codes:
                cursor.execute(
                    "DELETE FROM pi4.work_teeth WHERE work_id = %s AND NOT (fdi_code = ANY(%s))",
                    [work_id, codes],
                )
            else:
                cursor.execute("DELETE FROM pi4.work_teeth WHERE work_id = %s", [work_id])
            for item in items:
                cursor.execute("""
                    INSERT INTO pi4.work_teeth (work_id, fdi_code, notes)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (work_id, fdi_code) DO UPDATE SET
                      notes = EXCLUDED.notes
                """, [work_id, item["fdiCode"], item["notes"]])
            audit(actor, "WORK_TOOTH", work_id, "UPDATE", ["teeth"])
    return ok(_work_odontogram_payload(work_id))
