"""Explicit patient identities and administrative workflow controls."""
from datetime import date
import re
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import connection
from django.db.models import Exists, F, OuterRef

from apps.accounts.models import PI4User
from apps.core.projections import ClinicProfile, Patient, ProductionEligibility
from .core_http import (
    Problem, allow, audit, by_active, endpoint, fields, found, identifier, label,
    listing, ok, page_args, require, scope, search,
)
from .production import _workflow_tables_ready

PATIENT_GENDERS = ("Feminino", "Masculino", "Outro")
PATIENT_DETAIL_FIELDS = {
    "gender": "gender",
    "age": "age",
    "birthDate": "birth_date",
    "phone": "phone",
    "email": "email",
    "nif": "nif",
    "notes": "notes",
}


def registry_ready():
    if connection.vendor != "postgresql":
        return False
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT coalesce(has_table_privilege(to_regclass('pi4.patients'),'SELECT'),false)
        """)
        return cursor.fetchone()[0]


def patient_details_ready():
    if connection.vendor != "postgresql":
        return False
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT EXISTS (
              SELECT 1 FROM information_schema.columns
              WHERE table_schema = 'pi4' AND table_name = 'patients' AND column_name = 'gender'
            ) AND coalesce(has_column_privilege(to_regclass('pi4.patients'), 'gender', 'SELECT'), false)
        """)
        return cursor.fetchone()[0]


def configured(available):
    if not available:
        raise Problem(503, "NOT_CONFIGURED", "Funcionalidade ainda não ativada.")


@endpoint("GET")
def capabilities(request, actor, body):
    allow(actor.admin or actor.clinic)
    return ok({"patientRecords": registry_ready(),
               "workflow": actor.admin and _workflow_tables_ready()})


def record(row):
    return {"id": row.id, "clinicId": row.clinic_id, "name": row.name,
            "active": row.active, "revision": row.revision, "createdAt": row.created_at.isoformat()}


def _clean_patient_details(body):
    cleaned = {}
    if "gender" in body:
        val = body["gender"]
        if val is None or (isinstance(val, str) and not val.strip()):
            cleaned["gender"] = None
        else:
            require(isinstance(val, str) and val.strip() in PATIENT_GENDERS)
            cleaned["gender"] = val.strip()
    if "age" in body:
        val = body["age"]
        if val is None or val == "":
            cleaned["age"] = None
        else:
            require(type(val) is int and 0 <= val <= 130)
            cleaned["age"] = val
    if "birthDate" in body:
        val = body["birthDate"]
        if val is None or (isinstance(val, str) and not val.strip()):
            cleaned["birth_date"] = None
        else:
            require(isinstance(val, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", val.strip()))
            try:
                parsed = date.fromisoformat(val.strip())
            except ValueError:
                raise Problem() from None
            require(parsed <= date.today())
            cleaned["birth_date"] = parsed
    if "phone" in body:
        val = body["phone"]
        if val is None or (isinstance(val, str) and not val.strip()):
            cleaned["phone"] = None
        else:
            cleaned["phone"] = label(val, 30)
    if "email" in body:
        val = body["email"]
        if val is None or (isinstance(val, str) and not val.strip()):
            cleaned["email"] = None
        else:
            normalized = label(val, 254).lower()
            try:
                validate_email(normalized)
            except ValidationError:
                raise Problem() from None
            cleaned["email"] = normalized
    if "nif" in body:
        val = body["nif"]
        if val is None or (isinstance(val, str) and not val.strip()):
            cleaned["nif"] = None
        else:
            require(isinstance(val, str))
            normalized = val.strip()
            require(re.fullmatch(r"[0-9]{9}", normalized))
            cleaned["nif"] = normalized
    if "notes" in body:
        val = body["notes"]
        if val is None or (isinstance(val, str) and not val.strip()):
            cleaned["notes"] = None
        else:
            cleaned["notes"] = label(val, 4000)
    return cleaned


def _serialize_full_patient(row):
    return {
        "id": str(row[0]),
        "clinicId": str(row[1]),
        "name": row[2],
        "active": row[3],
        "revision": row[4],
        "createdAt": row[5].isoformat(),
        "gender": row[6],
        "age": row[7],
        "birthDate": row[8].isoformat() if row[8] else None,
        "phone": row[9],
        "email": row[10],
        "nif": row[11],
        "notes": row[12],
        "updatedAt": row[13].isoformat() if row[13] else None,
    }


def _fetch_full_patient(pk, clinic_scope=None):
    with connection.cursor() as cursor:
        if clinic_scope:
            cursor.execute("""
                SELECT id, clinic_id, name, active, revision, created_at,
                       gender, age, birth_date, phone, email, nif, notes, updated_at
                FROM pi4.patients
                WHERE id = %s AND clinic_id = %s
            """, [pk, clinic_scope])
        else:
            cursor.execute("""
                SELECT id, clinic_id, name, active, revision, created_at,
                       gender, age, birth_date, phone, email, nif, notes, updated_at
                FROM pi4.patients
                WHERE id = %s
            """, [pk])
        row = cursor.fetchone()
    return _serialize_full_patient(found(row))


@endpoint("GET", "POST", read_resource="patient")
def records(request, actor, body):
    allow(actor.admin or (actor.clinic and request.method == "GET"))
    configured(registry_ready())
    details_enabled = patient_details_ready()
    if request.method == "POST":
        allowed = {"name", "clinicId"} | (set(PATIENT_DETAIL_FIELDS) if details_enabled else set())
        fields(body, allowed, {"name", "clinicId"})
        clinic = identifier(body["clinicId"])
        require(ClinicProfile.objects.select_for_update().filter(id=clinic, active=True).first())
        pk = uuid4()
        patient_name = label(body["name"])
        if details_enabled:
            extra = _clean_patient_details(body)
            cols = ["id", "clinic_id", "name", *extra.keys()]
            vals = [pk, clinic, patient_name, *extra.values()]
            placeholders = ", ".join(["%s"] * len(cols))
            with connection.cursor() as cursor:
                cursor.execute(f"INSERT INTO pi4.patients({', '.join(cols)}) VALUES({placeholders})", vals)
            audit(actor, "PATIENT", pk, "CREATE", ["clinic_id", "name", *extra.keys()])
            return ok(_fetch_full_patient(pk), 201)
        with connection.cursor() as cursor:
            cursor.execute("INSERT INTO pi4.patients(id,clinic_id,name) VALUES(%s,%s,%s)",
                           [pk, clinic, patient_name])
        audit(actor, "PATIENT", pk, "CREATE", ["name", "clinic_id"])
        return ok(record(Patient.objects.get(pk=pk)), 201)

    if not details_enabled:
        rows = by_active(request, Patient.objects.filter(name__icontains=search(request)))
        if clinic := scope(request, actor):
            rows = rows.filter(clinic_id=clinic)
        return listing(request, rows, record, {"name": "name", "createdAt": "created_at"},
                       "name", ["active", "clinicId"])

    from django.http import JsonResponse

    query = request.GET
    require(all(len(values) == 1 for _, values in query.lists()))
    require(set(query) <= {"q", "sort", "limit", "cursor", "active", "clinicId", "gender"})
    sorts = {"name": "name", "createdAt": "created_at", "updatedAt": "updated_at"}
    key = query.get("sort", "name")
    field = key.removeprefix("-")
    require(field in sorts)
    direction = "DESC" if key.startswith("-") else "ASC"
    order_col = sorts[field]
    limit, offset = page_args(query)

    clauses = []
    params = []
    if term := search(request):
        like = f"%{term}%"
        clauses.append("(name ILIKE %s OR coalesce(nif, '') ILIKE %s OR coalesce(email, '') ILIKE %s OR coalesce(phone, '') ILIKE %s)")
        params.extend([like, like, like, like])
    if "active" in query:
        require(query["active"] in ("true", "false"))
        clauses.append("active = %s")
        params.append(query["active"] == "true")
    if "gender" in query:
        require(query["gender"] in PATIENT_GENDERS)
        clauses.append("gender = %s")
        params.append(query["gender"])
    if clinic := scope(request, actor):
        clauses.append("clinic_id = %s")
        params.append(clinic)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with connection.cursor() as cursor:
        cursor.execute(f"""
            SELECT id, clinic_id, name, active, revision, created_at,
                   gender, age, birth_date, phone, email, nif, notes, updated_at
            FROM pi4.patients
            {where_sql}
            ORDER BY {order_col} {direction}, id ASC
            LIMIT %s OFFSET %s
        """, [*params, limit + 1, offset])
        batch = cursor.fetchall()
    more = len(batch) > limit
    return JsonResponse({
        "data": [_serialize_full_patient(row) for row in batch[:limit]],
        "page": {"limit": limit, "hasMore": more, "nextCursor": str(offset + limit) if more else None},
    })


@endpoint("GET", "PATCH", read_resource="patient")
def record_detail(request, actor, body, pk):
    allow(actor.admin or (actor.clinic and request.method == "GET"))
    configured(registry_ready())
    details_enabled = patient_details_ready()
    rows = Patient.objects.filter(id=pk)
    if actor.clinic:
        rows = rows.filter(clinic_id=actor.clinic)
    if request.method == "PATCH":
        allowed = {"name", "active", "expectedRevision"} | (set(PATIENT_DETAIL_FIELDS) if details_enabled else set())
        fields(body, allowed, {"expectedRevision"})
        revision = body.pop("expectedRevision")
        require(body and type(revision) is int and revision > 0)
        if not details_enabled:
            if "name" in body:
                body["name"] = label(body["name"])
            if found(rows.select_for_update().first()).revision != revision:
                raise Problem(409, "STALE_REVISION", "Atualize a ficha antes de guardar.")
            rows.update(**body, revision=F("revision") + 1)
            audit(actor, "PATIENT", pk, "UPDATE", body)
        else:
            updates = {}
            if "name" in body:
                updates["name"] = label(body["name"])
            if "active" in body:
                updates["active"] = body["active"]
            updates.update(_clean_patient_details(body))
            require(updates)
            if found(rows.select_for_update().first()).revision != revision:
                raise Problem(409, "STALE_REVISION", "Atualize a ficha antes de guardar.")
            assignments = ", ".join(f"{col} = %s" for col in updates)
            with connection.cursor() as cursor:
                cursor.execute(
                    f"UPDATE pi4.patients SET {assignments}, revision = revision + 1 WHERE id = %s",
                    [*updates.values(), pk],
                )
            audit(actor, "PATIENT", pk, "UPDATE", list(updates.keys()))
    if details_enabled:
        return ok(_fetch_full_patient(pk, clinic_scope=actor.clinic))
    return ok(record(found(rows.first())))


@endpoint("GET")
def eligibilities(request, actor, body):
    allow(actor.admin)
    configured(_workflow_tables_ready())
    eligible = ProductionEligibility.objects.filter(user_id=OuterRef("pk"), active=True)
    rows = PI4User.objects.filter(active=True, role__role_code="COLLABORATOR",
                                 display_name__icontains=search(request)).annotate(eligible=Exists(eligible))
    if "eligible" in request.GET:
        require(request.GET["eligible"] in ("true", "false"))
        rows = rows.filter(eligible=request.GET["eligible"] == "true")
    return listing(request, rows, lambda row: {
        "id": row.id, "name": row.display_name, "eligible": row.eligible,
    }, {"name": "display_name"}, "name", ["eligible"])


@endpoint("PATCH")
def eligibility(request, actor, body, pk):
    allow(actor.admin)
    configured(_workflow_tables_ready())
    fields(body, {"active"}, {"active"})
    with connection.cursor() as cursor:
        cursor.execute("""SELECT u.id FROM pi4.users u JOIN pi4.user_roles r ON r.user_id=u.id
                          WHERE u.id=%s AND u.active AND r.role_code='COLLABORATOR'
                          FOR UPDATE OF u,r""", [pk])
        found(cursor.fetchone())
        cursor.execute("SELECT active FROM pi4.production_eligibilities WHERE user_id=%s FOR UPDATE", [pk])
        if not body["active"]:
            cursor.execute("""SELECT 1 FROM pi4.stage_executions WHERE assigned_user_id=%s
                              AND status IN ('AVAILABLE','IN_PROGRESS','PAUSED') LIMIT 1""", [pk])
            if cursor.fetchone():
                raise Problem(409, "WORK_ASSIGNED", "Existem etapas atribuídas a este colaborador.")
        cursor.execute("""INSERT INTO pi4.production_eligibilities(user_id,active) VALUES(%s,%s)
                          ON CONFLICT(user_id) DO UPDATE SET active=EXCLUDED.active""", [pk, body["active"]])
        audit(actor, "ELIGIBILITY", pk, "UPDATE", ["active"])
        return ok({"id": pk, "eligible": body["active"]})
