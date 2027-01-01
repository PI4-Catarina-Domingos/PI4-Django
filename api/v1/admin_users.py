import json
import logging
import uuid

from django.conf import settings
from django.db import DatabaseError
from django.db.models import Q
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods
from rest_framework.exceptions import AuthenticationFailed

from apps.accounts.admin_service import (
    AdminOperationError,
    create_user,
    reset_password,
    revoke_user_sessions,
    update_user,
)
from apps.accounts.auth_service import is_mobile_token, verify_stored_password
from apps.accounts.authentication import PI4TokenAuthentication
from apps.accounts.models import AdminUserSummary, AuthSession, ClinicMembership, PI4User, UserRole
from apps.clinics.models import Clinic
from apps.collaborators.models import CollaboratorPermission
from apps.core.admin_audit import AdminAuditUnavailable
from apps.core.db05 import installed

from .auth import COOKIE_NAME

logger = logging.getLogger(__name__)


def _error(code, message, status):
    return JsonResponse({"error": {"code": code, "message": message}}, status=status)


def _parse_body(request):
    if len(request.body) > 65536:
        raise AdminOperationError("body_too_large", "Pedido demasiado grande.", status=413)
    try:
        body = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise AdminOperationError("invalid_body", "Pedido inválido.") from None
    if not isinstance(body, dict):
        raise AdminOperationError("invalid_body", "Pedido inválido.")
    return body


def _admin(request):
    raw_token = request.COOKIES.get(COOKIE_NAME)
    if not raw_token or is_mobile_token(raw_token):
        return None, _error("unauthenticated", "Autenticação necessária.", 401)

    class CookieRequest:
        headers = {"Authorization": f"Bearer {raw_token}"}

    try:
        result = PI4TokenAuthentication().authenticate(CookieRequest())
    except AuthenticationFailed:
        return None, _error("unauthenticated", "Sessão inválida ou expirada.", 401)
    if result is None:
        return None, _error("unauthenticated", "Autenticação necessária.", 401)
    actor, _ = result
    if actor.role != "ADMIN":
        return None, _error("forbidden", "Operação reservada a administradores.", 403)
    return actor, None


def _user_query():
    return PI4User.objects.select_related(
        "role", "clinic_membership__clinic", "collaborator_permissions"
    )


def _serialize(user):
    try:
        role = user.role.role_code
    except UserRole.DoesNotExist:
        role = None
    try:
        membership = user.clinic_membership
        clinic = {"id": str(membership.clinic_id), "name": membership.clinic.name}
    except ClinicMembership.DoesNotExist:
        clinic = None
    try:
        permissions_row = user.collaborator_permissions
        permissions = {
            "canCreateOrders": permissions_row.can_create_orders,
            "canCreateWorks": permissions_row.can_create_works,
        }
    except CollaboratorPermission.DoesNotExist:
        permissions = {
            "canCreateOrders": role == "ADMIN",
            "canCreateWorks": role == "ADMIN",
        }
    active_sessions = AuthSession.objects.filter(
        user=user,
        revoked_at__isnull=True,
        expires_at__gt=timezone.now(),
    ).count()
    return _user_payload(user, role, clinic, permissions, active_sessions)


def _serialize_summary(user):
    clinic = None
    if user.clinic_id is not None:
        clinic = {"id": str(user.clinic_id), "name": user.clinic_name}
    permissions = {
        "canCreateOrders": user.can_create_orders,
        "canCreateWorks": user.can_create_works,
    }
    return _user_payload(user, user.role_code, clinic, permissions, user.active_sessions)


def _user_payload(user, role, clinic, permissions, active_sessions):
    return {
        "id": str(user.id),
        "email": user.email,
        "displayName": user.display_name,
        "active": user.active,
        "createdAt": user.created_at.isoformat(),
        "role": role,
        "clinic": clinic,
        "permissions": permissions,
        "activeSessions": active_sessions,
    }


def _clinics():
    return [
        {"id": str(clinic.id), "name": clinic.name}
        for clinic in Clinic.objects.order_by("name", "id")
    ]


def _uuid(value):
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        raise AdminOperationError("not_found", "Utilizador não encontrado.", status=404) from None


def _operation(callable_):
    try:
        return callable_()
    except AdminOperationError as exc:
        logger.info("Operação administrativa rejeitada", extra={"admin_error_code": exc.code})
        return _error(exc.code, exc.message, exc.status)
    except AdminAuditUnavailable:
        return _error("audit_unavailable", "A operação foi revertida porque a auditoria está indisponível.", 503)
    except DatabaseError:
        logger.error("Erro de base de dados numa operação administrativa")
        return _error("database_unavailable", "Base de dados temporariamente indisponível.", 503)


@csrf_protect
@require_http_methods(["GET", "POST"])
def users(request):
    actor, denied = _admin(request)
    if denied:
        return denied

    if request.method == "POST":
        def create():
            user = create_user(_parse_body(request), actor_id=actor.id)
            return JsonResponse({"data": {"user": _serialize(_user_query().get(id=user.id))}}, status=201)
        return _operation(create)

    use_view = settings.PI4_ABD_ADMIN_USERS_VIEW or installed()
    queryset = AdminUserSummary.objects.all() if use_view else _user_query()
    queryset = queryset.order_by("display_name", "email", "id")
    query = request.GET.get("q", "").strip()
    role = request.GET.get("role", "").strip().upper()
    active = request.GET.get("active", "").strip().lower()
    if len(query) > 200:
        return _error("invalid_query", "Pesquisa inválida.", 400)
    if query:
        queryset = queryset.filter(Q(display_name__icontains=query) | Q(email__icontains=query))
    if role:
        if role not in {"ADMIN", "COLLABORATOR", "CLINIC"}:
            return _error("invalid_role", "Role inválida.", 400)
        role_field = "role_code" if use_view else "role__role_code"
        queryset = queryset.filter(**{role_field: role})
    if active:
        if active not in {"true", "false"}:
            return _error("invalid_active", "Estado inválido.", 400)
        queryset = queryset.filter(active=active == "true")

    def list_users():
        serialize = _serialize_summary if use_view else _serialize
        items = [serialize(user) for user in queryset[:500]]
        totals = {
            "all": PI4User.objects.count(),
            "active": PI4User.objects.filter(active=True).count(),
            "inactive": PI4User.objects.filter(active=False).count(),
        }
        return JsonResponse({"data": {"users": items, "totals": totals, "clinics": _clinics()}})

    return _operation(list_users) if use_view else list_users()


@csrf_protect
@require_http_methods(["GET", "PATCH"])
def user_detail(request, user_id):
    actor, denied = _admin(request)
    if denied:
        return denied
    parsed_id = _uuid(user_id)
    if request.method == "PATCH":
        return _operation(
            lambda: JsonResponse(
                {
                    "data": {
                        "user": _serialize(
                            _user_query().get(id=update_user(parsed_id, _parse_body(request), actor_id=actor.id).id)
                        )
                    }
                }
            )
        )
    try:
        user = _user_query().get(id=parsed_id)
    except PI4User.DoesNotExist:
        return _error("not_found", "Utilizador não encontrado.", 404)
    return JsonResponse({"data": {"user": _serialize(user)}})


@csrf_protect
@require_http_methods(["POST"])
def user_password(request, user_id):
    actor, denied = _admin(request)
    if denied:
        return denied
    parsed_id = _uuid(user_id)

    def reset():
        body = _parse_body(request)
        if set(body) != {"password", "confirmationPassword", "adminPassword", "reason"}:
            raise AdminOperationError("invalid_body", "Pedido inválido.")
        if not isinstance(body["reason"], str) or not 10 <= len(body["reason"].strip()) <= 500:
            raise AdminOperationError("invalid_reason", "Indique um motivo entre 10 e 500 caracteres.")
        if body["confirmationPassword"] != body["password"]:
            raise AdminOperationError("password_confirmation", "A confirmação da palavra-passe não coincide.")
        if not isinstance(body["adminPassword"], str) or not verify_stored_password(body["adminPassword"], actor.user.password_hash):
            raise AdminOperationError(
                "identity_confirmation",
                "Confirme a sua identidade com a palavra-passe atual.",
                status=401,
            )
        _, revoked = reset_password(
            parsed_id,
            body["password"],
            actor_id=actor.id,
            reason=body["reason"].strip(),
        )
        return JsonResponse({"data": {"sessionsRevoked": revoked}})

    return _operation(reset)


@csrf_protect
@require_http_methods(["POST"])
def user_sessions(request, user_id):
    actor, denied = _admin(request)
    if denied:
        return denied
    parsed_id = _uuid(user_id)

    def revoke():
        body = _parse_body(request)
        if body:
            raise AdminOperationError("invalid_body", "Pedido inválido.")
        _, revoked = revoke_user_sessions(parsed_id, actor_id=actor.id)
        return JsonResponse({"data": {"sessionsRevoked": revoked}})

    return _operation(revoke)
