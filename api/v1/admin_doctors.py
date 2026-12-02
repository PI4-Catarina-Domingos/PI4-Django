from django.db import DatabaseError
from django.db.models import Q
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from apps.accounts.admin_service import AdminOperationError
from apps.clinics.models import Clinic
from apps.doctors.admin_service import create_doctor, update_doctor
from apps.doctors.models import Doctor

from .admin_users import _admin, _error, _parse_body, _uuid


def _doctor_query():
    return Doctor.objects.prefetch_related("clinic_associations__clinic")


def _serialize(doctor):
    associations = sorted(
        (
            {
                "id": str(item.clinic_id),
                "name": item.clinic.name,
                "active": item.active,
            }
            for item in doctor.clinic_associations.all()
        ),
        key=lambda item: (item["name"].lower(), item["id"]),
    )
    return {
        "id": str(doctor.id),
        "name": doctor.name,
        "email": doctor.email,
        "phone": doctor.phone,
        "licenseNumber": doctor.license_number,
        "specialty": doctor.specialty,
        "active": doctor.active,
        "createdAt": doctor.created_at.isoformat(),
        "clinics": [item for item in associations if item["active"]],
        "associations": associations,
    }


def _clinics():
    return [
        {"id": str(clinic.id), "name": clinic.name}
        for clinic in Clinic.objects.order_by("name", "id")
    ]


def _operation(callable_):
    try:
        return callable_()
    except AdminOperationError as exc:
        return _error(exc.code, exc.message, exc.status)
    except DatabaseError:
        return _error(
            "doctors_unavailable",
            "O módulo de médicos aguarda a aplicação das migrations autorizadas.",
            503,
        )


@csrf_protect
@require_http_methods(["GET", "POST"])
def doctors(request):
    _, denied = _admin(request)
    if denied:
        return denied

    if request.method == "POST":
        def create():
            doctor = create_doctor(_parse_body(request))
            item = _doctor_query().get(id=doctor.id)
            return JsonResponse({"data": {"doctor": _serialize(item)}}, status=201)

        return _operation(create)

    def list_items():
        queryset = _doctor_query().order_by("name", "id")
        query = request.GET.get("q", "").strip()
        active = request.GET.get("active", "").strip().lower()
        clinic_id = request.GET.get("clinicId", "").strip()
        if len(query) > 200:
            raise AdminOperationError("invalid_query", "Pesquisa inválida.")
        if query:
            queryset = queryset.filter(
                Q(name__icontains=query)
                | Q(email__icontains=query)
                | Q(license_number__icontains=query)
                | Q(specialty__icontains=query)
            )
        if active:
            if active not in {"true", "false"}:
                raise AdminOperationError("invalid_active", "Estado inválido.")
            queryset = queryset.filter(active=active == "true")
        if clinic_id:
            parsed_clinic_id = _uuid(clinic_id)
            queryset = queryset.filter(
                clinic_associations__clinic_id=parsed_clinic_id,
                clinic_associations__active=True,
            )
        items = list(queryset.distinct()[:500])
        base = Doctor.objects.all()
        return JsonResponse(
            {
                "data": {
                    "doctors": [_serialize(item) for item in items],
                    "clinics": _clinics(),
                    "totals": {
                        "all": base.count(),
                        "active": base.filter(active=True).count(),
                        "inactive": base.filter(active=False).count(),
                    },
                }
            }
        )

    return _operation(list_items)


@csrf_protect
@require_http_methods(["GET", "PATCH"])
def doctor_detail(request, doctor_id):
    _, denied = _admin(request)
    if denied:
        return denied
    parsed_id = _uuid(doctor_id)

    if request.method == "PATCH":
        def update():
            doctor = update_doctor(parsed_id, _parse_body(request))
            item = _doctor_query().get(id=doctor.id)
            return JsonResponse({"data": {"doctor": _serialize(item)}})

        return _operation(update)

    def detail():
        try:
            item = _doctor_query().get(id=parsed_id)
        except Doctor.DoesNotExist:
            raise AdminOperationError("not_found", "Médico não encontrado.", status=404) from None
        return JsonResponse({"data": {"doctor": _serialize(item)}})

    return _operation(detail)
