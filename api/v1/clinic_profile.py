import hashlib
import uuid
from functools import wraps

from django.db import DatabaseError, connection
from django.db.models import Count, Max, Min, Q
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from rest_framework.decorators import (
    api_view,
    authentication_classes,
)
from rest_framework.exceptions import AuthenticationFailed

from apps.accounts.authentication import PI4TokenAuthentication
from apps.accounts.models import ClinicMembership
from apps.core.db05 import installed
from apps.core.projections import ClinicProfile
from apps.doctors.models import Doctor
from apps.orders.models import Order

from .core_http import Problem, page_args
from .auth import COOKIE_NAME
from .mobile_auth import bearer_token


def profile_errors(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        try:
            return view(*args, **kwargs)
        except DatabaseError:
            return JsonResponse({"error": {"code": "DATABASE_UNAVAILABLE"}}, status=503)
    return wrapped


def _authenticated_clinic(request):
    if COOKIE_NAME in request.COOKIES or not bearer_token(request):
        return None, JsonResponse({"error": {"code": "UNAUTHENTICATED"}}, status=401)
    try:
        result = PI4TokenAuthentication().authenticate(request)
    except AuthenticationFailed:
        return None, JsonResponse(
            {"error": {"code": "UNAUTHENTICATED", "message": "Sessão inválida ou expirada."}},
            status=401,
        )
    if result is None:
        return None, JsonResponse(
            {"error": {"code": "UNAUTHENTICATED", "message": "Autenticação necessária."}},
            status=401,
        )

    actor, _ = result
    if actor.role != "CLINIC":
        return None, JsonResponse(
            {"error": {"code": "FORBIDDEN", "message": "Operação reservada ao perfil Clínica."}},
            status=403,
        )
    try:
        membership = ClinicMembership.objects.select_related("clinic").get(user=actor.user)
    except ClinicMembership.DoesNotExist:
        return None, JsonResponse(
            {"error": {"code": "FORBIDDEN", "message": "Utilizador sem clínica associada."}},
            status=403,
        )
    if installed() and not ClinicProfile.objects.filter(id=membership.clinic_id, active=True).exists():
        return None, JsonResponse({"error": {"code": "FORBIDDEN"}}, status=403)
    return membership.clinic, None


def _doctor_item(doctor):
    return {
        "id": str(doctor.id),
        "name": doctor.name,
        "email": doctor.email,
        "phone": doctor.phone,
        "licenseNumber": doctor.license_number,
        "specialty": doctor.specialty,
        "active": doctor.active,
    }


@never_cache
@api_view(["GET"])
@authentication_classes([])
@profile_errors
def clinic_doctors(request):
    clinic, denied = _authenticated_clinic(request)
    if denied:
        return denied

    query = request.query_params.get("q", "").strip()
    if len(query) > 200:
        return JsonResponse(
            {"error": {"code": "VALIDATION_ERROR", "message": "Pesquisa inválida."}},
            status=422,
        )

    queryset = (
        Doctor.objects.filter(
            clinic_associations__clinic=clinic,
            clinic_associations__active=True,
        )
        .distinct()
        .order_by("name", "id")
    )
    if query:
        queryset = queryset.filter(
            Q(name__icontains=query)
            | Q(email__icontains=query)
            | Q(license_number__icontains=query)
            | Q(specialty__icontains=query)
        )

    try:
        limit, offset = page_args(request.GET) if "cursor" in request.GET or "limit" in request.GET else (500, 0)
    except Problem:
        return JsonResponse({"error": {"code": "VALIDATION_ERROR"}}, status=422)
    items = list(queryset[offset:offset + limit + 1])
    more = len(items) > limit
    return JsonResponse(
        {
            "page": {"limit": limit, "hasMore": more, "nextCursor": str(offset + limit) if more else None},
            "data": {
                "doctors": [_doctor_item(item) for item in items[:limit]],
                "totals": {"all": queryset.count()},
            }
        }
    )


@never_cache
@api_view(["GET"])
@authentication_classes([])
@profile_errors
def clinic_doctor_detail(request, doctor_id):
    clinic, denied = _authenticated_clinic(request)
    if denied:
        return denied

    try:
        parsed_id = uuid.UUID(str(doctor_id))
    except (ValueError, TypeError, AttributeError):
        return JsonResponse(
            {"error": {"code": "NOT_FOUND", "message": "Médico não encontrado."}},
            status=404,
        )

    doctor = (
        Doctor.objects.filter(
            id=parsed_id,
            clinic_associations__clinic=clinic,
            clinic_associations__active=True,
        )
        .distinct()
        .first()
    )
    if doctor is None:
        return JsonResponse(
            {"error": {"code": "NOT_FOUND", "message": "Médico não encontrado."}},
            status=404,
        )
    return JsonResponse({"data": {"doctor": _doctor_item(doctor)}})


def _patient_id(clinic_id, patient_name):
    digest = hashlib.sha256(
        f"{clinic_id}:{patient_name.strip().casefold()}".encode("utf-8")
    ).hexdigest()
    return str(uuid.UUID(digest[:32]))


@never_cache
@api_view(["GET"])
@authentication_classes([])
@profile_errors
def clinic_patients(request):
    clinic, denied = _authenticated_clinic(request)
    if denied:
        return denied

    query = request.query_params.get("q", "").strip()
    if len(query) > 200:
        return JsonResponse(
            {"error": {"code": "VALIDATION_ERROR", "message": "Pesquisa inválida."}},
            status=422,
        )

    if connection.vendor == "postgresql" and not installed():
        return JsonResponse({"error": {"code": "NOT_CONFIGURED"}}, status=503)
    queryset = Order.objects.filter(clinic=clinic)
    if query:
        queryset = queryset.filter(patient_name__icontains=query)

    rows = list(
        queryset.values("patient_name")
        .annotate(
            orderCount=Count("id"),
            firstOrderAt=Min("created_at"),
            lastOrderAt=Max("created_at"),
        )
        .order_by("patient_name")[:500]
    )
    items = [
        {
            "id": _patient_id(clinic.id, row["patient_name"]),
            "name": row["patient_name"],
            "orderCount": row["orderCount"],
            "firstOrderAt": row["firstOrderAt"].isoformat(),
            "lastOrderAt": row["lastOrderAt"].isoformat(),
        }
        for row in rows
    ]
    return JsonResponse(
        {
            "data": {
                "patients": items,
                "totals": {"all": len(items)},
                "source": "orders",
            }
        }
    )


@never_cache
@api_view(["GET"])
@authentication_classes([])
@profile_errors
def clinic_patient_detail(request, patient_id):
    clinic, denied = _authenticated_clinic(request)
    if denied:
        return denied
    try:
        patient_id = str(uuid.UUID(str(patient_id)))
    except (ValueError, TypeError, AttributeError):
        return JsonResponse(
            {"error": {"code": "NOT_FOUND", "message": "Paciente não encontrado."}},
            status=404,
        )

    if connection.vendor == "postgresql" and not installed():
        return JsonResponse({"error": {"code": "NOT_CONFIGURED"}}, status=503)
    names = (
        Order.objects.filter(clinic=clinic)
        .values_list("patient_name", flat=True)
        .distinct()
    )
    patient_name = next(
        (name for name in names if _patient_id(clinic.id, name) == patient_id),
        None,
    )
    if patient_name is None:
        return JsonResponse(
            {"error": {"code": "NOT_FOUND", "message": "Paciente não encontrado."}},
            status=404,
        )

    orders = Order.objects.filter(clinic=clinic, patient_name=patient_name)
    order_count = orders.count()
    rows = list(orders.order_by("-created_at", "-id")[:100])
    if not rows:
        return JsonResponse(
            {"error": {"code": "NOT_FOUND", "message": "Paciente não encontrado."}},
            status=404,
        )
    return JsonResponse(
        {
            "data": {
                "patient": {
                    "id": patient_id,
                    "name": patient_name,
                    "orderCount": order_count,
                    "orders": [
                        {
                            "id": str(order.id),
                            "doctorName": order.doctor_name,
                            "createdAt": order.created_at.isoformat(),
                        }
                        for order in rows
                    ],
                }
            }
        }
    )


@never_cache
@api_view(["GET"])
@authentication_classes([])
@profile_errors
def clinic_odontogram(request):
    clinic, denied = _authenticated_clinic(request)
    if denied:
        return denied
    from .odontogram import (
        _patient_odontogram_payload,
        _work_odontogram_payload,
        odontogram_ready,
    )

    if not odontogram_ready():
        return JsonResponse(
            {
                "error": {
                    "code": "NOT_CONFIGURED",
                    "message": "O odontograma ainda não está disponível no schema de dados.",
                }
            },
            status=501,
        )

    patient_id = request.query_params.get("patientId")
    work_id = request.query_params.get("workId")
    if patient_id:
        try:
            parsed_patient = str(uuid.UUID(str(patient_id)))
        except (ValueError, TypeError, AttributeError):
            return JsonResponse({"error": {"code": "VALIDATION_ERROR"}}, status=422)
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT 1 FROM pi4.patients WHERE id = %s AND clinic_id = %s",
                [parsed_patient, clinic.id],
            )
            if not cursor.fetchone():
                return JsonResponse({"error": {"code": "NOT_FOUND"}}, status=404)
        return JsonResponse({"data": _patient_odontogram_payload(parsed_patient, clinic_scope=clinic.id)})

    if work_id:
        try:
            parsed_work = str(uuid.UUID(str(work_id)))
        except (ValueError, TypeError, AttributeError):
            return JsonResponse({"error": {"code": "VALIDATION_ERROR"}}, status=422)
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT 1
                FROM pi4.works w
                JOIN pi4.orders o ON o.id = w.order_id
                WHERE w.id = %s AND o.clinic_id = %s
            """, [parsed_work, clinic.id])
            if not cursor.fetchone():
                return JsonResponse({"error": {"code": "NOT_FOUND"}}, status=404)
        return JsonResponse({"data": _work_odontogram_payload(parsed_work)})

    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT p.id, p.name, po.fdi_code, po.status, po.notes
            FROM pi4.patient_odontogram po
            JOIN pi4.patients p ON p.id = po.patient_id
            WHERE p.clinic_id = %s AND p.active = true
            ORDER BY p.name, po.fdi_code
        """, [clinic.id])
        rows = [
            {
                "patientId": str(row[0]),
                "patientName": row[1],
                "fdiCode": row[2],
                "status": row[3],
                "notes": row[4],
            }
            for row in cursor.fetchall()
        ]
    return JsonResponse({"data": {"clinicId": str(clinic.id), "entries": rows}})
