from uuid import uuid4

from django.db import connection
from django.db.models import Exists, OuterRef, Q

from apps.catalog.models import WorkType, WorkTypeStage
from apps.core.projections import ClinicProfile, OrderPatient, OrderSummary, Patient, WorkSummary
from .operations import configured, registry_ready
from .production import _workflow_tables_ready
from apps.orders.models import Order, Work, WorkStage
from .core_http import (
    Problem, allow, audit, by_active, endpoint, fields, found, identifier,
    label, listing, ok, require, scope, search,
)

STATES = ("Novo", "Por aceitar", "Aceite", "Em processamento", "Concluído")


def catalog_item(row):
    return {"id": row.id, "name": row.name, "active": row.active, "used": row.used,
            "stages": [{"id": s.id, "name": s.name, "position": s.position}
                       for s in sorted(row.stages.all(), key=lambda s: s.position)]}


def catalog():
    return WorkType.objects.annotate(used=Exists(Work.objects.filter(work_type_id=OuterRef("pk")))).prefetch_related("stages")


def save_type(actor, body, pk=None):
    allow(actor.admin)
    fields(body, {"name", "active", "stages"}, () if pk else ("name", "stages"))
    if "name" in body:
        body["name"] = label(body["name"])
    if "stages" in body:
        require(isinstance(body["stages"], list) and 1 <= len(body["stages"]) <= 100)
        names = [label(name) for name in body["stages"]]
    if pk:
        item = found(WorkType.objects.select_for_update().filter(pk=pk).first())
        item.name = body.get("name", item.name)
        item.active = body.get("active", item.active)
        item.save(update_fields=["name", "active"])
    else:
        item = WorkType.objects.create(id=uuid4(), name=body["name"], active=body.get("active", True))
    if "stages" in body:
        WorkTypeStage.objects.filter(work_type=item).delete()
        WorkTypeStage.objects.bulk_create([
            WorkTypeStage(id=uuid4(), work_type=item, position=i, name=name)
            for i, name in enumerate(names, 1)
        ])
    audit(actor, "WORK_TYPE", item.id, "UPDATE" if pk else "CREATE", body)
    return ok(catalog_item(catalog().get(pk=item.pk)), 200 if pk else 201)


@endpoint("GET", "POST")
def work_types(request, actor, body):
    if request.method == "POST":
        return save_type(actor, body)
    allow(actor.works)
    rows = by_active(request, catalog()).filter(name__icontains=search(request))
    if not actor.admin:
        rows = rows.filter(active=True)
    return listing(request, rows, catalog_item, {"name": "name"}, "name", ["active"])


@endpoint("GET", "PATCH")
def work_type(request, actor, body, pk):
    if request.method == "PATCH":
        return save_type(actor, body, pk)
    allow(actor.works)
    rows = catalog().filter(pk=pk)
    if not actor.admin:
        rows = rows.filter(active=True)
    return ok(catalog_item(found(rows.first())))


def work_item(work, internal=True):
    item = {"id": work.id, "orderId": work.order_id, "position": work.position,
            "workTypeId": work.work_type_id, "typeName": work.type_name_snapshot}
    if internal:
        item["stages"] = [{"id": s.id, "position": s.position, "name": s.name_snapshot}
                          for s in sorted(work.stages.all(), key=lambda s: s.position)]
    return item


def summary(row):
    return {"id": row.id, "doctor": {"name": row.doctor_name}, "patient": {"name": row.patient_name},
            "clinicId": row.clinic_id, "clinicName": row.clinic_name, "status": row.status,
            "createdAt": row.created_at.isoformat(), "workCount": row.work_count}


def detail(row, actor):
    works = Work.objects.filter(order_id=row.id).order_by("position")
    if actor.admin:
        works = works.prefetch_related("stages")
    result = {**summary(row), "works": [work_item(w, actor.admin) for w in works]}
    if registry_ready() and (actor.clinic or actor.admin):
        patient = OrderPatient.objects.get(pk=row.id).patient_id
        if patient:
            result["patient"]["id"] = patient
    return result


def insert_work(order_id, type_id, actor):
    pk = uuid4()
    with connection.cursor() as cursor:
        cursor.execute("INSERT INTO pi4.works(id,order_id,work_type_id) VALUES(%s,%s,%s)",
                       [pk, order_id, type_id])
    audit(actor, "WORK", pk, "CREATE", ["work_type_id"])
    return pk


def work_ref(data):
    fields(data, {"workTypeId"}, {"workTypeId"})
    return identifier(data["workTypeId"])


def lock_types(ids):
    if ids:
        with connection.cursor() as cursor:
            cursor.execute("SELECT id FROM pi4.work_types WHERE active AND id=ANY(%s) ORDER BY id FOR SHARE",
                           [sorted(set(ids))])
            require(len(cursor.fetchall()) == len(set(ids)))


def create_order(actor, body):
    allow(actor.orders)
    fields(body, {"doctor", "patient", "clinicId", "works"}, {"doctor", "patient"})
    fields(body["doctor"], {"name"}, {"name"})
    doctor = label(body["doctor"]["name"])
    fields(body["patient"], {"name", "id"})
    require(len(body["patient"]) == 1)
    works = body.get("works", [])
    require(isinstance(works, list) and len(works) <= 50)
    allow(not works or actor.works)
    ids = [work_ref(item) for item in works]
    clinic = body.get("clinicId")
    if clinic is not None:
        allow(actor.admin)
        clinic = identifier(clinic)
        require(ClinicProfile.objects.filter(id=clinic, active=True).exists())
    patient_id = None
    if "id" in body["patient"]:
        allow(actor.admin)
        configured(registry_ready())
        patient_id = identifier(body["patient"]["id"])
        require(clinic is not None)
        found(Patient.objects.filter(id=patient_id, clinic_id=clinic, active=True).first())
    else:
        patient = label(body["patient"]["name"])
    lock_types(ids)
    pk = uuid4()
    with connection.cursor() as cursor:
        if patient_id:
            cursor.execute("""INSERT INTO pi4.orders(id,clinic_id,doctor_name,patient_id)
                              VALUES(%s,%s,%s,%s)""", [pk, clinic, doctor, patient_id])
        else:
            cursor.execute("""INSERT INTO pi4.orders(id,clinic_id,doctor_name,patient_name)
                              VALUES(%s,%s,%s,%s)""", [pk, clinic, doctor, patient])
    audit(actor, "ORDER", pk, "CREATE", ["doctor_name", "patient_name"] + (["clinic_id"] if clinic else []))
    for type_id in ids:
        insert_work(pk, type_id, actor)
    return ok(detail(OrderSummary.objects.get(id=pk), actor), 201)


@endpoint("GET", "POST", read_resource="order")
def orders(request, actor, body):
    if request.method == "POST":
        return create_order(actor, body)
    allow(actor.admin or actor.clinic)
    rows = OrderSummary.objects.all()
    if clinic := scope(request, actor):
        rows = rows.filter(clinic_id=clinic)
    if term := search(request):
        rows = rows.filter(Q(doctor_name__icontains=term) | Q(patient_name__icontains=term)
                           | Q(clinic_name__icontains=term) | Q(id__icontains=term))
    if "patientId" in request.GET:
        configured(registry_ready())
        linked = OrderPatient.objects.filter(patient_id=identifier(request.GET["patientId"]))
        rows = rows.filter(id__in=linked.values("id"))
    if "status" in request.GET:
        require(request.GET["status"] in STATES)
        rows = rows.filter(status=request.GET["status"])
    return listing(request, rows, summary, {"createdAt": "created_at", "status": "status",
                   "patient": "patient_name"}, "-createdAt", ["clinicId", "patientId", "status"])


def locked(pk):
    found(Order.objects.select_for_update().filter(id=pk).first())
    return OrderSummary.objects.get(id=pk)


@endpoint("GET", "PATCH", read_resource="order")
def order(request, actor, body, pk):
    allow(actor.admin or (actor.clinic and request.method == "GET"))
    if request.method == "PATCH":
        fields(body, {"clinicId"}, {"clinicId"})
        clinic = identifier(body["clinicId"])
        if locked(pk).clinic_id is not None:
            raise Problem(409, "ALREADY_ASSOCIATED", "A encomenda já tem uma clínica.")
        require(ClinicProfile.objects.filter(pk=clinic, active=True).exists())
        Order.objects.filter(pk=pk).update(clinic_id=clinic)
        audit(actor, "ORDER", pk, "UPDATE", ["clinic_id"])
    rows = OrderSummary.objects.filter(id=pk)
    if actor.clinic:
        rows = rows.filter(clinic_id=actor.clinic)
    return ok(detail(found(rows.first()), actor))


@endpoint("PATCH")
def status(request, actor, body, pk):
    allow(actor.admin)
    configured(_workflow_tables_ready())
    fields(body, {"status"}, {"status"})
    require(body["status"] in STATES)
    found(Order.objects.filter(id=pk).first())
    with connection.cursor() as cursor:
        cursor.execute("CALL pi4.submit_order(%s,%s,%s)", [pk, actor.id, body["status"]])
    audit(actor, "ORDER", pk, "UPDATE", ["status"])
    return ok(detail(OrderSummary.objects.get(id=pk), actor))


@endpoint("POST")
def add_work(request, actor, body, pk):
    allow(actor.works)
    type_id = work_ref(body)
    if locked(pk).status not in STATES[:2]:
        raise Problem(409, "CONFLICT", "A encomenda já não admite novos trabalhos.")
    lock_types([type_id])
    work_id = insert_work(pk, type_id, actor)
    return ok(work_item(Work.objects.get(pk=work_id), actor.admin), 201)


@endpoint("GET")
def works(request, actor, body):
    allow(actor.admin)
    rows = WorkSummary.objects.all()
    if term := search(request):
        rows = rows.filter(Q(id__icontains=term) | Q(order_id__icontains=term)
                           | Q(type_name_snapshot__icontains=term))
    for key, field in (("orderId", "order_id"), ("workTypeId", "work_type_id")):
        if key in request.GET:
            rows = rows.filter(**{field: identifier(request.GET[key])})
    return listing(request, rows, lambda r: {**work_item(r, False), "stageCount": r.stage_count},
                   {"typeName": "type_name_snapshot", "position": "position"}, "typeName", ["orderId", "workTypeId"])
