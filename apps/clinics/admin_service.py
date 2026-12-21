from datetime import datetime
import uuid

from django.db import IntegrityError, connection, transaction
from django.db.models import Count, Max, Min
from django.utils import timezone

from apps.accounts.admin_service import AdminOperationError
from apps.accounts.models import ClinicMembership
from apps.clinics.models import Clinic
from apps.core.admin_audit import record_admin_event
from apps.doctors.models import DoctorClinic
from apps.orders.models import Order, Work


def _clinic_table_columns() -> set[str]:
    table_name = Clinic._meta.db_table
    with connection.cursor() as cursor:
        description = connection.introspection.get_table_description(cursor, table_name)
    return {col.name for col in description}


def _clean_optional_text(value, field_label: str, max_len: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise AdminOperationError("validation_error", f"Campo '{field_label}' inválido.", status=422)
    trimmed = value.strip()
    if not trimmed:
        return None
    if len(trimmed) > max_len:
        raise AdminOperationError(
            "validation_error",
            f"Campo '{field_label}' excede o limite de {max_len} caracteres.",
            status=422,
        )
    return trimmed


def _clean_name(value) -> str:
    if not isinstance(value, str):
        raise AdminOperationError("validation_error", "O nome da clínica é obrigatório.", status=422)
    trimmed = value.strip()
    if len(trimmed) < 1 or len(trimmed) > 200:
        raise AdminOperationError(
            "validation_error",
            "O nome da clínica deve ter entre 1 e 200 caracteres.",
            status=422,
        )
    return trimmed


def _clean_nif(value) -> str | None:
    cleaned = _clean_optional_text(value, "nif", 9)
    if cleaned is None:
        return None
    if not cleaned.isdigit() or len(cleaned) != 9:
        raise AdminOperationError(
            "validation_error",
            "O NIF deve conter exatamente 9 dígitos.",
            status=422,
        )
    return cleaned


def _parse_iso_bound(raw_value: str | None, *, end_of_day: bool = False):
    if not raw_value:
        return None
    text = raw_value.strip()
    if not text:
        return None
    try:
        if len(text) == 10 and text[4] == "-" and text[7] == "-":
            dt = datetime.fromisoformat(text)
            if end_of_day:
                dt = dt.replace(hour=23, minute=59, second=59, microsecond=999999)
        else:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise AdminOperationError("validation_error", "Data de filtro inválida.", status=422) from None
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone.get_current_timezone())
    return dt


def serialize_clinic(clinic: Clinic) -> dict:
    cols = _clinic_table_columns()
    raw_active = getattr(clinic, "active", True) if "active" in cols else True
    raw_created = getattr(clinic, "created_at", None) if "created_at" in cols else None
    return {
        "id": str(clinic.id),
        "name": clinic.name,
        "nif": getattr(clinic, "nif", None) if "nif" in cols else None,
        "email": getattr(clinic, "email", None) if "email" in cols else None,
        "phone": getattr(clinic, "phone", None) if "phone" in cols else None,
        "address": getattr(clinic, "address", None) if "address" in cols else None,
        "active": bool(raw_active) if raw_active is not None else True,
        "createdAt": raw_created.isoformat() if hasattr(raw_created, "isoformat") else None,
    }


def list_clinics_for_admin(*, query: str = "", active_filter: str = "") -> tuple[list[dict], dict]:
    cleaned_q = query.strip()
    if len(cleaned_q) > 200:
        raise AdminOperationError("invalid_query", "Pesquisa inválida.", status=422)

    all_clinics = list(Clinic.objects.order_by("name", "id"))
    serialized_all = [serialize_clinic(item) for item in all_clinics]

    totals = {
        "all": len(serialized_all),
        "active": sum(1 for item in serialized_all if item["active"]),
        "inactive": sum(1 for item in serialized_all if not item["active"]),
    }

    filtered = serialized_all
    if active_filter:
        normalized_active = active_filter.strip().lower()
        if normalized_active not in {"true", "false"}:
            raise AdminOperationError("invalid_active", "Estado inválido.", status=422)
        expected_active = normalized_active == "true"
        filtered = [item for item in filtered if item["active"] is expected_active]

    if cleaned_q:
        q_lower = cleaned_q.lower()
        filtered = [
            item
            for item in filtered
            if q_lower in (item["name"] or "").lower()
            or q_lower in (item["nif"] or "").lower()
            or q_lower in (item["email"] or "").lower()
            or q_lower in (item["phone"] or "").lower()
            or q_lower in (item["address"] or "").lower()
        ]

    return filtered[:500], totals


def get_clinic_or_404(clinic_id: uuid.UUID) -> Clinic:
    try:
        return Clinic.objects.get(id=clinic_id)
    except Clinic.DoesNotExist:
        raise AdminOperationError("not_found", "Clínica não encontrada.", status=404) from None


def create_clinic_record(payload: dict, *, actor_id: uuid.UUID) -> dict:
    allowed_keys = {"name", "nif", "email", "phone", "address", "active"}
    unknown_keys = set(payload.keys()) - allowed_keys
    if unknown_keys:
        raise AdminOperationError("validation_error", "Campos não suportados na criação.", status=422)

    name = _clean_name(payload.get("name"))
    nif = _clean_nif(payload.get("nif"))
    email = _clean_optional_text(payload.get("email"), "email", 254)
    phone = _clean_optional_text(payload.get("phone"), "phone", 30)
    address = _clean_optional_text(payload.get("address"), "address", 300)
    active = payload.get("active", True)
    if not isinstance(active, bool):
        raise AdminOperationError("validation_error", "Campo 'active' inválido.", status=422)

    cols = _clinic_table_columns()
    clinic = Clinic(id=uuid.uuid4(), name=name)
    if "nif" in cols:
        setattr(clinic, "nif", nif)
    if "email" in cols:
        setattr(clinic, "email", email)
    if "phone" in cols:
        setattr(clinic, "phone", phone)
    if "address" in cols:
        setattr(clinic, "address", address)
    if "active" in cols:
        setattr(clinic, "active", active)
    if "created_at" in cols:
        setattr(clinic, "created_at", timezone.now())

    try:
        with transaction.atomic():
            clinic.save(force_insert=True)
            record_admin_event(
                actor_id=actor_id,
                entity_type="clinic",
                entity_id=clinic.id,
                operation="clinic.create",
                fields=["name"] + (["nif", "email", "phone", "address", "active"] if nif or email or phone or address or not active else []),
            )
    except IntegrityError:
        raise AdminOperationError(
            "clinic_conflict",
            "Já existe uma clínica com este identificador ou NIF.",
            status=409,
        ) from None

    return serialize_clinic(clinic)


def update_clinic_record(clinic_id: uuid.UUID, payload: dict, *, actor_id: uuid.UUID) -> dict:
    allowed_keys = {"name", "nif", "email", "phone", "address", "active"}
    if not payload or (set(payload.keys()) - allowed_keys):
        raise AdminOperationError("validation_error", "Dados de atualização inválidos.", status=422)

    clinic = get_clinic_or_404(clinic_id)
    cols = _clinic_table_columns()
    changed = {}

    if "name" in payload:
        new_name = _clean_name(payload["name"])
        if new_name != clinic.name:
            clinic.name = new_name
            changed["name"] = new_name

    if "nif" in payload:
        new_nif = _clean_nif(payload["nif"])
        if "nif" in cols and getattr(clinic, "nif", None) != new_nif:
            setattr(clinic, "nif", new_nif)
            changed["nif"] = new_nif

    if "email" in payload:
        new_email = _clean_optional_text(payload["email"], "email", 254)
        if "email" in cols and getattr(clinic, "email", None) != new_email:
            setattr(clinic, "email", new_email)
            changed["email"] = new_email

    if "phone" in payload:
        new_phone = _clean_optional_text(payload["phone"], "phone", 30)
        if "phone" in cols and getattr(clinic, "phone", None) != new_phone:
            setattr(clinic, "phone", new_phone)
            changed["phone"] = new_phone

    if "address" in payload:
        new_address = _clean_optional_text(payload["address"], "address", 300)
        if "address" in cols and getattr(clinic, "address", None) != new_address:
            setattr(clinic, "address", new_address)
            changed["address"] = new_address

    if "active" in payload:
        if not isinstance(payload["active"], bool):
            raise AdminOperationError("validation_error", "Campo 'active' inválido.", status=422)
        if "active" in cols and bool(getattr(clinic, "active", True)) != payload["active"]:
            setattr(clinic, "active", payload["active"])
            changed["active"] = payload["active"]

    try:
        with transaction.atomic():
            if changed:
                clinic.save()
            record_admin_event(
                actor_id=actor_id,
                entity_type="clinic",
                entity_id=clinic.id,
                operation="clinic.update",
                fields=sorted(changed.keys()),
         )
    except IntegrityError:
        raise AdminOperationError(
            "clinic_conflict",
            "Conflito ao atualizar dados da clínica.",
            status=409,
        ) from None

    return serialize_clinic(clinic)


def build_clinic_reports(
    *,
    from_raw: str | None = None,
    to_raw: str | None = None,
    allowed_clinic_ids: set[uuid.UUID] | None = None,
    requested_clinic_id: uuid.UUID | None = None,
) -> dict:
    from_dt = _parse_iso_bound(from_raw, end_of_day=False)
    to_dt = _parse_iso_bound(to_raw, end_of_day=True)
    if from_dt is not None and to_dt is not None and from_dt > to_dt:
        raise AdminOperationError(
            "validation_error",
            "O início do intervalo não pode ser posterior ao fim.",
            status=422,
        )

    clinics_qs = Clinic.objects.order_by("name", "id")
    if allowed_clinic_ids is not None:
        clinics_qs = clinics_qs.filter(id__in=allowed_clinic_ids)
    if requested_clinic_id is not None:
        if allowed_clinic_ids is not None and requested_clinic_id not in allowed_clinic_ids:
            raise AdminOperationError("forbidden", "Acesso negado a esta clínica.", status=403)
        clinics_qs = clinics_qs.filter(id=requested_clinic_id)

    clinics = list(clinics_qs)
    clinic_ids = [c.id for c in clinics]

    orders_qs = Order.objects.filter(clinic_id__in=clinic_ids)
    if from_dt is not None:
        orders_qs = orders_qs.filter(created_at__gte=from_dt)
    if to_dt is not None:
        orders_qs = orders_qs.filter(created_at__lte=to_dt)

    order_rows = list(orders_qs.values("id", "clinic_id", "doctor_name", "patient_name", "created_at"))
    order_to_clinic = {row["id"]: row["clinic_id"] for row in order_rows}

    orders_by_clinic: dict[uuid.UUID, list[dict]] = {cid: [] for cid in clinic_ids}
    for row in order_rows:
        orders_by_clinic.setdefault(row["clinic_id"], []).append(row)

    works_qs = Work.objects.filter(order_id__in=order_to_clinic.keys()).values(
        "id",
        "order_id",
        "type_name_snapshot",
    )
    works_by_clinic: dict[uuid.UUID, int] = {cid: 0 for cid in clinic_ids}
    work_type_counts: dict[tuple[uuid.UUID, str], int] = {}
    monthly_works: dict[tuple[uuid.UUID, str], int] = {}

    order_created_month = {
        row["id"]: row["created_at"].strftime("%Y-%m") if row["created_at"] else None
        for row in order_rows
    }

    for work in works_qs:
        cid = order_to_clinic.get(work["order_id"])
        if cid is None:
            continue
        works_by_clinic[cid] = works_by_clinic.get(cid, 0) + 1
        wt_name = (work["type_name_snapshot"] or "Sem tipo").strip() or "Sem tipo"
        work_type_counts[(cid, wt_name)] = work_type_counts.get((cid, wt_name), 0) + 1
        month_key = order_created_month.get(work["order_id"])
        if month_key:
            monthly_works[(cid, month_key)] = monthly_works.get((cid, month_key), 0) + 1

    memberships_qs = (
        ClinicMembership.objects.filter(clinic_id__in=clinic_ids)
        .values("clinic_id")
        .annotate(associated_users=Count("user_id", distinct=True))
    )
    users_by_clinic = {row["clinic_id"]: row["associated_users"] for row in memberships_qs}

    doctors_qs = (
        DoctorClinic.objects.filter(
            clinic_id__in=clinic_ids,
            active=True,
            doctor__active=True,
        )
        .values("clinic_id")
        .annotate(associated_doctors=Count("doctor_id", distinct=True))
    )
    doctors_by_clinic = {row["clinic_id"]: row["associated_doctors"] for row in doctors_qs}

    # Agregação adicional via queryset para consistência com ordenação
    _ = orders_qs.values("clinic_id").annotate(
        first_at=Min("created_at"),
        last_at=Max("created_at"),
    )

    clinic_names = {c.id: c.name for c in clinics}
    summary = []
    monthly_orders: dict[tuple[uuid.UUID, str], int] = {}

    for clinic in clinics:
        serialized = serialize_clinic(clinic)
        c_orders = orders_by_clinic.get(clinic.id, [])
        patients_set = {
            (r["patient_name"] or "").strip().casefold()
            for r in c_orders
            if (r["patient_name"] or "").strip()
        }
        timestamps = [r["created_at"] for r in c_orders if r["created_at"] is not None]
        for r in c_orders:
            if r["created_at"] is not None:
                m_key = r["created_at"].strftime("%Y-%m")
                monthly_orders[(clinic.id, m_key)] = monthly_orders.get((clinic.id, m_key), 0) + 1

        summary.append(
            {
                "clinicId": str(clinic.id),
                "clinicName": clinic.name,
                "nif": serialized["nif"],
                "active": serialized["active"],
                "totalOrders": len(c_orders),
                "totalWorks": works_by_clinic.get(clinic.id, 0),
                "distinctDoctors": doctors_by_clinic.get(clinic.id, 0),
                "distinctPatients": len(patients_set),
                "associatedUsers": users_by_clinic.get(clinic.id, 0),
                "firstOrderAt": min(timestamps).isoformat() if timestamps else None,
                "lastOrderAt": max(timestamps).isoformat() if timestamps else None,
            }
        )

    by_work_type = [
        {
            "clinicId": str(cid),
            "clinicName": clinic_names.get(cid, ""),
            "workType": wt,
            "totalWorks": count,
        }
        for (cid, wt), count in sorted(
            work_type_counts.items(),
            key=lambda pair: (clinic_names.get(pair[0][0], "").lower(), pair[0][1].lower()),
        )
    ]

    all_months = sorted(set(monthly_orders.keys()) | set(monthly_works.keys()))
    monthly = [
        {
            "clinicId": str(cid),
            "clinicName": clinic_names.get(cid, ""),
            "month": month,
            "totalOrders": monthly_orders.get((cid, month), 0),
            "totalWorks": monthly_works.get((cid, month), 0),
        }
        for (cid, month) in all_months
    ]

    return {
        "filters": {
            "from": from_dt.isoformat() if from_dt else None,
            "to": to_dt.isoformat() if to_dt else None,
            "clinicId": str(requested_clinic_id) if requested_clinic_id else None,
        },
        "summary": summary,
        "byWorkType": by_work_type,
        "monthly": monthly,
    }


def list_clinic_orders_payload(clinic: Clinic) -> list[dict]:
    orders = list(Order.objects.filter(clinic=clinic).order_by("-created_at", "-id")[:200])
    order_ids = [item.id for item in orders]
    work_counts_qs = (
        Work.objects.filter(order_id__in=order_ids)
        .values("order_id")
        .annotate(total=Count("id"))
    )
    work_counts = {row["order_id"]: row["total"] for row in work_counts_qs}

    return [
        {
            "id": str(item.id),
            "clinicId": str(item.clinic_id) if item.clinic_id else None,
            "doctor": {"name": item.doctor_name},
            "patient": {"name": item.patient_name},
            "workCount": work_counts.get(item.id, 0),
            "createdAt": item.created_at.isoformat() if item.created_at else None,
        }
        for item in orders
    ]