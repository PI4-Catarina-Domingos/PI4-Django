import uuid

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.admin_service import AdminOperationError
from apps.clinics.models import Clinic
from apps.core.admin_audit import record_admin_event
from apps.doctors.models import Doctor, DoctorClinic


def _text(value, label, maximum):
    if not isinstance(value, str):
        raise AdminOperationError("invalid_field", f"{label} inválido.")
    cleaned = value.strip()
    if not 1 <= len(cleaned) <= maximum:
        raise AdminOperationError("invalid_field", f"{label} inválido.")
    return cleaned


def _email(value):
    email = _text(value, "Email", 254).lower()
    try:
        validate_email(email)
    except ValidationError:
        raise AdminOperationError("invalid_email", "Introduza um email válido.") from None
    return email


def _boolean(value, label):
    if not isinstance(value, bool):
        raise AdminOperationError("invalid_field", f"{label} deve ser booleano.")
    return value


def _clinics(values):
    if values is None:
        return None
    if not isinstance(values, list) or len(values) > 100:
        raise AdminOperationError("invalid_clinics", "Associações de clínicas inválidas.")
    parsed = []
    for value in values:
        try:
            parsed.append(uuid.UUID(str(value)))
        except (ValueError, TypeError, AttributeError):
            raise AdminOperationError("invalid_clinic", "Clínica inválida.") from None
    if len(set(parsed)) != len(parsed):
        raise AdminOperationError(
            "duplicate_association", "A mesma clínica foi indicada mais do que uma vez.", status=409
        )
    clinics = list(Clinic.objects.filter(id__in=parsed).order_by("id"))
    if len(clinics) != len(parsed):
        raise AdminOperationError("invalid_clinic", "Uma das clínicas indicadas não existe.")
    return clinics


def _doctor_values(payload, current=None):
    current = current or {}
    return {
        "name": _text(payload.get("name", current.get("name")), "Nome", 200),
        "email": _email(payload.get("email", current.get("email"))),
        "phone": _text(payload.get("phone", current.get("phone")), "Telefone", 30),
        "license_number": _text(
            payload.get("licenseNumber", current.get("license_number")),
            "Número de licença",
            50,
        ),
        "specialty": _text(
            payload.get("specialty", current.get("specialty")), "Especialidade", 100
        ),
        "active": _boolean(payload.get("active", current.get("active", True)), "active"),
    }


def _ensure_unique_license(license_number, exclude_id=None):
    query = Doctor.objects.filter(license_number__iexact=license_number)
    if exclude_id is not None:
        query = query.exclude(id=exclude_id)
    if query.exists():
        raise AdminOperationError(
            "duplicate_license", "Já existe um médico com este número de licença.", status=409
        )


def _apply_clinics(doctor, clinics):
    if clinics is None:
        return False
    desired = {clinic.id: clinic for clinic in clinics}
    existing = {
        association.clinic_id: association
        for association in DoctorClinic.objects.select_for_update().filter(doctor=doctor)
    }
    changed = False
    for clinic_id, association in existing.items():
        should_be_active = clinic_id in desired
        if association.active != should_be_active:
            changed = True
            association.active = should_be_active
            association.save(update_fields=["active"])
    for clinic_id, clinic in desired.items():
        if clinic_id not in existing:
            changed = True
            DoctorClinic.objects.create(
                id=uuid.uuid4(),
                doctor=doctor,
                clinic=clinic,
                active=True,
                created_at=timezone.now(),
            )
    return changed


def create_doctor(payload, *, actor_id):
    if not isinstance(payload, dict):
        raise AdminOperationError("invalid_body", "Pedido inválido.")
    allowed = {
        "name", "email", "phone", "licenseNumber", "specialty", "active", "clinicIds"
    }
    if set(payload) - allowed:
        raise AdminOperationError("unknown_field", "O pedido contém campos desconhecidos.")
    values = _doctor_values(payload)
    clinics = _clinics(payload.get("clinicIds", []))
    if not values["active"] and clinics:
        raise AdminOperationError(
            "invalid_relation", "Um médico inativo não pode ter associações ativas."
        )
    try:
        with transaction.atomic():
            _ensure_unique_license(values["license_number"])
            doctor = Doctor.objects.create(id=uuid.uuid4(), created_at=timezone.now(), **values)
            fields = list(values)
            if _apply_clinics(doctor, clinics):
                fields.append("clinic_ids")
            record_admin_event(actor_id, "DOCTOR", doctor.id, "CREATE", fields)
    except IntegrityError:
        raise AdminOperationError(
            "duplicate_doctor", "Já existe um médico com estes dados.", status=409
        ) from None
    return doctor


def update_doctor(doctor_id, payload, *, actor_id):
    if not isinstance(payload, dict) or not payload:
        raise AdminOperationError("invalid_body", "Pedido inválido.")
    allowed = {
        "name", "email", "phone", "licenseNumber", "specialty", "active", "clinicIds"
    }
    if set(payload) - allowed:
        raise AdminOperationError("unknown_field", "O pedido contém campos desconhecidos.")

    with transaction.atomic():
        try:
            doctor = Doctor.objects.select_for_update().get(id=doctor_id)
        except Doctor.DoesNotExist:
            raise AdminOperationError("not_found", "Médico não encontrado.", status=404) from None
        current = {
            "name": doctor.name,
            "email": doctor.email,
            "phone": doctor.phone,
            "license_number": doctor.license_number,
            "specialty": doctor.specialty,
            "active": doctor.active,
        }
        values = _doctor_values(payload, current)
        clinics = _clinics(payload["clinicIds"]) if "clinicIds" in payload else None
        if not values["active"]:
            clinics = []
        _ensure_unique_license(values["license_number"], doctor.id)
        profile_fields = [
            field for field in values if field != "active" and values[field] != current[field]
        ]
        for field, value in values.items():
            setattr(doctor, field, value)
        try:
            doctor.save(update_fields=list(values))
            clinics_changed = _apply_clinics(doctor, clinics)
        except IntegrityError:
            raise AdminOperationError(
                "duplicate_doctor", "Já existe um médico com estes dados.", status=409
            ) from None
        if profile_fields:
            record_admin_event(actor_id, "DOCTOR", doctor.id, "UPDATE", profile_fields)
        if values["active"] != current["active"]:
            operation = "ACTIVATE" if values["active"] else "DEACTIVATE"
            record_admin_event(actor_id, "DOCTOR", doctor.id, operation, ["active"])
        if clinics_changed:
            record_admin_event(actor_id, "DOCTOR", doctor.id, "CLINIC_ASSOCIATIONS_CHANGE", ["clinic_ids"])
    return doctor
