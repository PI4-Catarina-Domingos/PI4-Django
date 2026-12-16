import uuid

from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods
from rest_framework.exceptions import AuthenticationFailed

from apps.accounts.admin_service import AdminOperationError
from apps.accounts.auth_service import is_mobile_token
from apps.accounts.authentication import PI4TokenAuthentication
from apps.accounts.models import ClinicMembership
from apps.core.db05 import installed
from apps.core.projections import ClinicProfile
from apps.clinics.admin_service import (
    build_clinic_reports,
    create_clinic_record,
    get_clinic_or_404,
    list_clinic_orders_payload,
    list_clinics_for_admin,
    serialize_clinic,
    update_clinic_record,
)

from .admin_users import _error, _operation, _parse_body
from .auth import COOKIE_NAME
from . import directory


def _web_actor_and_clinic(request):
    if "Authorization" in request.headers:
        return None, None, _error("forbidden", "Utilize a sessão Web em separado.", 403)
    raw_token = request.COOKIES.get(COOKIE_NAME)
    if not raw_token or is_mobile_token(raw_token):
        return None, None, _error("unauthenticated", "Autenticação necessária.", 401)

    class CookieRequest:
        headers = {"Authorization": f"Bearer {raw_token}"}

    try:
        result = PI4TokenAuthentication().authenticate(CookieRequest())
    except AuthenticationFailed:
        return None, None, _error("unauthenticated", "Sessão inválida ou expirada.", 401)
    if result is None:
        return None, None, _error("unauthenticated", "Autenticação necessária.", 401)

    actor, _ = result
    if actor.role == "ADMIN":
        return actor, None, None
    if actor.role == "CLINIC":
        try:
            membership = ClinicMembership.objects.select_related("clinic").get(user=actor.user)
        except ClinicMembership.DoesNotExist:
            return actor, None, _error("forbidden", "Utilizador sem clínica associada.", 403)
        if installed() and not ClinicProfile.objects.filter(id=membership.clinic_id, active=True).exists():
            return actor, None, _error("forbidden", "Clínica inativa.", 403)
        return actor, membership.clinic, None

    return actor, None, _error("forbidden", "Sem permissão para aceder a clínicas.", 403)


def _parse_clinic_uuid(raw_id) -> uuid.UUID:
    try:
        return uuid.UUID(str(raw_id))
    except (ValueError, TypeError, AttributeError):
        raise AdminOperationError("not_found", "Clínica não encontrada.", status=404) from None


@never_cache
@csrf_protect
@require_http_methods(["GET", "POST"])
def clinics_collection(request):
    if installed():
        return directory.clinics(request)

    actor, own_clinic, denied = _web_actor_and_clinic(request)
    if denied:
        return denied

    if request.method == "POST":
        if actor.role != "ADMIN":
            return _error("forbidden", "Operação reservada a administradores.", 403)

        def create():
            created = create_clinic_record(_parse_body(request), actor_id=actor.id)
            return JsonResponse({"data": created}, status=201)

        return _operation(create)

    def list_items():
        if actor.role == "ADMIN":
            items, totals = list_clinics_for_admin(
                query=request.GET.get("q", ""),
                active_filter=request.GET.get("active", ""),
            )
            return JsonResponse({"data": items, "totals": totals})

        return JsonResponse(
            {
                "data": [serialize_clinic(own_clinic)],
                "totals": {
                    "all": 1,
                    "active": 1 if serialize_clinic(own_clinic)["active"] else 0,
                    "inactive": 0 if serialize_clinic(own_clinic)["active"] else 1,
                },
            }
        )

    return _operation(list_items)


@never_cache
@csrf_protect
@require_http_methods(["GET", "PATCH"])
def clinic_item(request, clinic_id):
    if installed():
        return directory.clinic(request, pk=clinic_id)

    actor, own_clinic, denied = _web_actor_and_clinic(request)
    if denied:
        return denied

    def handle():
        parsed_id = _parse_clinic_uuid(clinic_id)
        if actor.role == "CLINIC" and own_clinic.id != parsed_id:
            raise AdminOperationError("forbidden", "Acesso negado a outra clínica.", status=403)

        if request.method == "PATCH":
            if actor.role != "ADMIN":
                raise AdminOperationError(
                    "forbidden",
                    "Apenas administradores podem alterar dados da clínica.",
                    status=403,
                )
            updated = update_clinic_record(parsed_id, _parse_body(request), actor_id=actor.id)
            return JsonResponse({"data": updated})

        clinic = own_clinic if actor.role == "CLINIC" else get_clinic_or_404(parsed_id)
        return JsonResponse({"data": serialize_clinic(clinic)})

    return _operation(handle)


@never_cache
@require_http_methods(["GET"])
def clinic_reports(request):
    if installed():
        return directory.reports(request)

    actor, own_clinic, denied = _web_actor_and_clinic(request)
    if denied:
        return denied

    def reports():
        raw_clinic_id = request.GET.get("clinicId", "").strip()
        requested_id = _parse_clinic_uuid(raw_clinic_id) if raw_clinic_id else None
        allowed_ids = {own_clinic.id} if actor.role == "CLINIC" else None
        payload = build_clinic_reports(
            from_raw=request.GET.get("from"),
            to_raw=request.GET.get("to"),
            allowed_clinic_ids=allowed_ids,
            requested_clinic_id=requested_id,
        )
        return JsonResponse({"data": payload})

    return _operation(reports)


@never_cache
@require_http_methods(["GET"])
def clinic_orders(request, clinic_id):
    actor, own_clinic, denied = _web_actor_and_clinic(request)
    if denied:
        return denied

    def orders_view():
        parsed_id = _parse_clinic_uuid(clinic_id)
        if actor.role == "CLINIC" and own_clinic.id != parsed_id:
            raise AdminOperationError("forbidden", "Acesso negado às encomendas de outra clínica.", status=403)
        clinic = own_clinic if actor.role == "CLINIC" else get_clinic_or_404(parsed_id)
        return JsonResponse({"data": list_clinic_orders_payload(clinic)})

    return _operation(orders_view)