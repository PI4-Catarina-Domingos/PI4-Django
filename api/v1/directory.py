import re
from datetime import datetime, time
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import connection
from django.db.models import Count, Max, Min, Q, Sum
from django.db.models.functions import TruncMonth

from django.utils import timezone

from apps.accounts.models import ClinicMembership
from apps.core.projections import AuditEntry, ClinicProfile, OrderSummary
from apps.doctors.models import Doctor, DoctorClinic
from apps.orders.models import Work
from .core_http import (
    Problem, allow, audit, by_active, endpoint, fields, found, identifier,
    label, listing, ok, require, scope, search,
)


def clinic_item(row):
    return {"id": row.id, "name": row.name, "nif": row.nif, "email": row.email,
            "phone": row.phone, "address": row.address, "active": row.active,
            "createdAt": row.created_at.isoformat()}


@endpoint("GET")
def clinic_identity(request, actor, body, pk, mobile=False):
    """Legacy auth lookup deliberately returns just the clinic identity."""
    if ("Authorization" in request.headers) != mobile:
        raise Problem(401, "UNAUTHENTICATED", "Canal de autenticação inválido.")
    allow(actor.admin or actor.clinic)
    rows = ClinicProfile.objects.filter(pk=pk)
    if actor.clinic:
        rows = rows.filter(pk=actor.clinic)
    return ok(found(rows.values("id", "name").first()))


@endpoint("GET")
def clinic_doctors(request, actor, body):
    """Web directory. Never accept a client-selected clinic or expose contact details."""
    allow(actor.clinic and "Authorization" not in request.headers)
    rows = Doctor.objects.filter(
        active=True, clinic_associations__clinic_id=actor.clinic, clinic_associations__active=True,
    ).only("id", "name", "specialty", "active")
    if term := search(request):
        rows = rows.filter(Q(name__icontains=term) | Q(specialty__icontains=term))

    def item(row):
        return {"id": row.id, "name": row.name, "specialty": row.specialty, "active": row.active}

    return listing(request, rows, item, {"name": "name"}, "name")


def clean_clinic(body, create):
    fields(body, {"name", "nif", "phone", "email", "address", "active"}, {"name"} if create else ())
    for key, size in (("name", 200), ("nif", 9), ("phone", 30), ("email", 254), ("address", 300)):
        if key in body and (key == "name" or body[key] is not None):
            body[key] = label(body[key], size)
    if body.get("nif"):
        require(re.fullmatch("[0-9]{9}", body["nif"]))
    if body.get("email"):
        body["email"] = body["email"].lower()
        try:
            validate_email(body["email"])
        except ValidationError:
            raise Problem() from None


@endpoint("GET", "POST")
def clinics(request, actor, body):
    if request.method == "POST":
        allow(actor.admin)
        clean_clinic(body, True)
        pk = uuid4()
        with connection.cursor() as cursor:
            cursor.execute("""INSERT INTO pi4.clinics(id,name,nif,email,phone,address,active)
                VALUES (%s,%s,%s,%s,%s,%s,%s)""", [
                pk, body["name"], body.get("nif"), body.get("email"), body.get("phone"),
                body.get("address"), body.get("active", True)])
        audit(actor, "CLINIC", pk, "CREATE", body)
        return ok(clinic_item(ClinicProfile.objects.get(pk=pk)), 201)
    allow(actor.admin or actor.clinic)
    rows = by_active(request, ClinicProfile.objects.all())
    if actor.clinic:
        rows = rows.filter(pk=actor.clinic)
    if term := search(request):
        rows = rows.filter(Q(name__icontains=term) | Q(nif__icontains=term) | Q(email__icontains=term))
    return listing(request, rows, clinic_item, {"name": "name", "createdAt": "created_at"}, "name", ["active"])


@endpoint("GET", "PATCH")
def clinic(request, actor, body, pk):
    allow(actor.admin or (actor.clinic and request.method == "GET"))
    rows = ClinicProfile.objects.filter(pk=pk)
    if actor.clinic:
        rows = rows.filter(pk=actor.clinic)
    if request.method == "PATCH":
        clean_clinic(body, False)
        found(rows.select_for_update().first())
        rows.update(**body)
        audit(actor, "CLINIC", pk, "UPDATE", body)
    return ok(clinic_item(found(rows.first())))


def report_bound(value, *, end=False):
    if value is None:
        return None
    try:
        dt = datetime.fromisoformat(value)
        if len(value) == 10 and end:
            dt = datetime.combine(dt.date(), time.max)
        return timezone.make_aware(dt) if timezone.is_naive(dt) else dt
    except (ValueError, OverflowError):
        raise Problem() from None


@endpoint("GET")
def reports(request, actor, body):
    allow(actor.admin or actor.clinic)
    require(set(request.GET) <= {"from", "to", "clinicId"})
    selected = scope(request, actor)
    clinics = ClinicProfile.objects.order_by("name", "id")
    if selected:
        clinics = clinics.filter(id=selected)
        found(clinics.first())
    orders = OrderSummary.objects.filter(clinic_id__in=clinics.values("id"))
    start, end = request.GET.get("from"), request.GET.get("to")
    lower, upper = report_bound(start), report_bound(end, end=True)
    require(not (lower and upper) or lower <= upper)
    if lower:
        orders = orders.filter(created_at__gte=lower)
    if upper:
        orders = orders.filter(created_at__lte=upper)
    counts = dict(ClinicMembership.objects.filter(clinic_id__in=clinics.values("id"))
                  .values_list("clinic_id").annotate(n=Count("user_id")))
    doctor_counts = dict(DoctorClinic.objects.filter(
        clinic_id__in=clinics.values("id"), active=True, doctor__active=True)
        .values_list("clinic_id").annotate(n=Count("doctor_id", distinct=True)))
    totals = orders.values("clinic_id").annotate(
        totalOrders=Count("id"), totalWorks=Sum("work_count"),
        distinctPatients=Count("patient_name", distinct=True),
        firstOrderAt=Min("created_at"), lastOrderAt=Max("created_at"))
    lookup = {row.pop("clinic_id"): row for row in totals}
    summary = [{"clinicId": c.id, "clinicName": c.name, "active": c.active, "nif": c.nif,
                "associatedUsers": counts.get(c.id, 0), **lookup.get(c.id, {
                    "totalOrders": 0, "totalWorks": 0, "distinctPatients": 0,
                    "firstOrderAt": None, "lastOrderAt": None})} for c in clinics]
    for row in summary:
        row["distinctDoctors"] = doctor_counts.get(row["clinicId"], 0)
    types = (Work.objects.filter(order_id__in=orders.values("id"))
             .values("order__clinic_id", "order__clinic__name", "type_name_snapshot")
             .annotate(n=Count("id")).order_by("order__clinic_id", "-n", "type_name_snapshot"))
    months = (orders.annotate(month=TruncMonth("created_at")).values("clinic_id", "clinic_name", "month")
              .annotate(n=Count("id"), works=Sum("work_count")).order_by("-month", "clinic_id"))
    return ok({"filters": {"from": start, "to": end, "clinicId": selected}, "summary": summary,
               "byWorkType": [{"clinicId": t["order__clinic_id"], "clinicName": t["order__clinic__name"],
                               "workType": t["type_name_snapshot"], "totalWorks": t["n"]} for t in types],
               "monthly": [{"clinicId": m["clinic_id"], "clinicName": m["clinic_name"],
                            "month": m["month"].strftime("%Y-%m"), "totalOrders": m["n"],
                            "totalWorks": m["works"]} for m in months]})


@endpoint("GET")
def dashboard(request, actor, body):
    allow(actor.admin)
    with connection.cursor() as cursor:
        cursor.execute("""SELECT order_count,pending_count,work_count,stage_count,active_collaborator_count
                          FROM pi4.v_dashboard_statistics""")
        return ok(dict(zip(("orders", "pendingOrders", "works", "stages", "activeCollaborators"),
                           cursor.fetchone())))


def audit_item(row):
    return {"id": row.id, "actorUserId": row.actor_user_id, "entityType": row.entity_type,
            "entityId": row.entity_id, "operation": row.operation, "changedFields": row.changed_fields,
            "occurredAt": row.occurred_at.isoformat(), "outcome": row.outcome}


@endpoint("GET")
def events(request, actor, body, pk=None):
    allow(actor.admin)
    rows = AuditEntry.objects.all()
    if pk:
        return ok(audit_item(found(rows.filter(pk=pk).first())))
    filters = {"actorUserId": "actor_user_id", "entityId": "entity_id",
               "entityType": "entity_type", "operation": "operation"}
    for key, field in filters.items():
        if key in request.GET:
            value = request.GET[key]
            rows = rows.filter(**{field: identifier(value) if key.endswith("Id") else label(value)})
    if term := search(request):
        rows = rows.filter(Q(entity_type__icontains=term) | Q(operation__icontains=term))
    return listing(request, rows, audit_item, {"occurredAt": "occurred_at"}, "-occurredAt", filters)


@endpoint("GET", read_resource="order")
def patients(request, actor, body, pk=None):
    """One historical reference per order. A name does not identify a person."""
    allow(actor.admin or actor.clinic)
    rows = OrderSummary.objects.filter(patient_name__icontains=search(request))
    if clinic := scope(request, actor):
        rows = rows.filter(clinic_id=clinic)

    def reference(row):
        return {"id": row.id, "orderId": row.id, "clinicId": row.clinic_id,
                "name": row.patient_name, "createdAt": row.created_at.isoformat(), "source": "orders"}

    if pk:
        return ok(reference(found(rows.filter(id=pk).first())))
    return listing(request, rows, reference, {"name": "patient_name", "createdAt": "created_at"},
                   "name", ["clinicId"])
