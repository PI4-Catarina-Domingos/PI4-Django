"""Explicit patient identities and administrative workflow controls."""
from uuid import uuid4

from django.db import connection
from django.db.models import Exists, F, OuterRef

from apps.accounts.models import PI4User
from apps.core.projections import ClinicProfile, Patient, ProductionEligibility
from .core_http import (
    Problem, allow, audit, by_active, endpoint, fields, found, identifier, label,
    listing, ok, require, scope, search,
)
from .production import _workflow_tables_ready


def registry_ready():
    if connection.vendor != "postgresql":
        return False
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT coalesce(has_table_privilege(to_regclass('pi4.patients'),'SELECT'),false)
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


@endpoint("GET", "POST", read_resource="patient")
def records(request, actor, body):
    allow(actor.admin or (actor.clinic and request.method == "GET"))
    configured(registry_ready())
    if request.method == "POST":
        fields(body, {"name", "clinicId"}, {"name", "clinicId"})
        clinic = identifier(body["clinicId"])
        require(ClinicProfile.objects.select_for_update().filter(id=clinic, active=True).first())
        pk = uuid4()
        with connection.cursor() as cursor:
            cursor.execute("INSERT INTO pi4.patients(id,clinic_id,name) VALUES(%s,%s,%s)",
                           [pk, clinic, label(body["name"])])
        audit(actor, "PATIENT", pk, "CREATE", ["name", "clinic_id"])
        return ok(record(Patient.objects.get(pk=pk)), 201)
    rows = by_active(request, Patient.objects.filter(name__icontains=search(request)))
    if clinic := scope(request, actor):
        rows = rows.filter(clinic_id=clinic)
    return listing(request, rows, record, {"name": "name", "createdAt": "created_at"},
                   "name", ["active", "clinicId"])


@endpoint("GET", "PATCH", read_resource="patient")
def record_detail(request, actor, body, pk):
    allow(actor.admin or (actor.clinic and request.method == "GET"))
    configured(registry_ready())
    rows = Patient.objects.filter(id=pk)
    if actor.clinic:
        rows = rows.filter(clinic_id=actor.clinic)
    if request.method == "PATCH":
        fields(body, {"name", "active", "expectedRevision"}, {"expectedRevision"})
        revision = body.pop("expectedRevision")
        require(body and type(revision) is int and revision > 0)
        if "name" in body:
            body["name"] = label(body["name"])
        if found(rows.select_for_update().first()).revision != revision:
            raise Problem(409, "STALE_REVISION", "Atualize a ficha antes de guardar.")
        rows.update(**body, revision=F("revision") + 1)
        audit(actor, "PATIENT", pk, "UPDATE", body)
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
