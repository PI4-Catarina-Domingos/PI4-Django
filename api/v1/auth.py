
import json

from django.http import JsonResponse
from django.conf import settings
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_POST
from rest_framework.exceptions import AuthenticationFailed
from django.middleware.csrf import get_token
from django.views.decorators.csrf import ensure_csrf_cookie

from apps.accounts.auth_service import (
    authenticate_credentials,
    create_session,
    is_mobile_token,
    revoke_session,
)
from apps.accounts.authentication import PI4TokenAuthentication
from apps.accounts.models import (
    UserRole,
    ClinicMembership,
)
from apps.collaborators.models import CollaboratorPermission


COOKIE_NAME = "pi4_session"


def serialize_user(user):
    try:
        role = UserRole.objects.get(user=user).role_code
    except UserRole.DoesNotExist:
        return None

    if role not in {"ADMIN", "COLLABORATOR", "CLINIC"}:
        return None

    clinic_id = None
    permissions = {
        "canCreateOrders": role == "ADMIN",
        "canCreateWorks": role == "ADMIN",
    }

    try:
        membership = ClinicMembership.objects.get(user=user)
        clinic_id = str(membership.clinic_id)
    except ClinicMembership.DoesNotExist:
        pass

    if (role == "CLINIC") != (clinic_id is not None):
        return None

    if role == "COLLABORATOR":
        try:
            collaborator_permissions = CollaboratorPermission.objects.get(user=user)
            permissions = {
                "canCreateOrders": collaborator_permissions.can_create_orders,
                "canCreateWorks": collaborator_permissions.can_create_works,
            }
        except CollaboratorPermission.DoesNotExist:
            pass

    return {
        "id": str(user.id),
        "email": user.email,
        "displayName": user.display_name,
        "role": role,
        "clinicId": clinic_id,
        "permissions": permissions,
    }


@ensure_csrf_cookie
def csrf_token(request):
    return JsonResponse({
        "csrfToken": get_token(request),
    })


@csrf_protect
@require_POST
def login(request):
    try:
        body = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "Pedido inválido."}, status=400)

    if not isinstance(body, dict):
        return JsonResponse({"error": "Pedido inválido."}, status=400)

    email = body.get("email")
    password = body.get("password")

    user = authenticate_credentials(email, password)

    if user is None:
        return JsonResponse(
            {"error": "Email ou palavra-passe inválidos."},
            status=401,
        )

    serialized_user = serialize_user(user)

    if serialized_user is None:
        return JsonResponse(
            {"error": "Utilizador sem perfil definido."},
            status=403,
        )

    session, raw_token = create_session(user)
    if session is None:
        return JsonResponse({"error": "Email ou palavra-passe inválidos."}, status=401)

    response = JsonResponse({
        "data": {
            "user": serialized_user,
        }
    })

    response.set_cookie(
        COOKIE_NAME,
        raw_token,
        max_age=43200,
        httponly=True,
        secure=settings.SESSION_COOKIE_SECURE or request.get_host().split(":")[0] not in {"127.0.0.1", "localhost"},
        samesite="Lax",
        path="/",
    )

    return response


def current_session(request):
    raw_token = request.COOKIES.get(COOKIE_NAME)

    if not raw_token or is_mobile_token(raw_token):
        return JsonResponse({"error": "Sessão inexistente."}, status=401)

    authentication = PI4TokenAuthentication()

    class CookieRequest:
        headers = {
            "Authorization": f"Bearer {raw_token}"
        }

    try:
        result = authentication.authenticate(CookieRequest())
    except AuthenticationFailed:
        return JsonResponse({"error": "Sessão inválida ou expirada."}, status=401)

    if result is None:
        return JsonResponse({"error": "Sessão inexistente."}, status=401)

    authenticated_user, _ = result
    serialized_user = serialize_user(authenticated_user.user)

    if serialized_user is None:
        return JsonResponse({"error": "Perfil inválido."}, status=403)

    return JsonResponse({
        "data": {
            "user": serialized_user,
        }
    })


@csrf_protect
@require_POST
def logout(request):
    raw_token = request.COOKIES.get(COOKIE_NAME)

    if raw_token and not is_mobile_token(raw_token):
        revoke_session(raw_token)

    response = JsonResponse({"message": "Sessão terminada."})
    response.delete_cookie(
        COOKIE_NAME,
        path="/",
        samesite="Lax",
    )

    return response
