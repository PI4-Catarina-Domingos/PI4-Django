from django.http import HttpResponse, JsonResponse
from django.views.decorators.cache import never_cache
from rest_framework.decorators import api_view, authentication_classes, parser_classes
from rest_framework.exceptions import AuthenticationFailed, ParseError, UnsupportedMediaType
from rest_framework.parsers import JSONParser

from apps.accounts.auth_service import (
    authenticate_credentials,
    create_session,
    is_mobile_token,
    revoke_session,
)
from apps.accounts.authentication import PI4TokenAuthentication

from .auth import COOKIE_NAME, serialize_user


def error(code, status):
    return JsonResponse({"error": {"code": code}}, status=status)


def bearer_token(request):
    parts = request.headers.get("Authorization", "").split()
    if len(parts) == 2 and parts[0].lower() == "bearer" and is_mobile_token(parts[1]):
        return parts[1]
    return None


# Mobile uses explicit Bearer credentials. Web cookies are rejected on these routes.
@never_cache
@api_view(["POST"])
@authentication_classes([])
@parser_classes([JSONParser])
def mobile_login(request):
    if COOKIE_NAME in request.COOKIES or "Authorization" in request.headers:
        return error("FORBIDDEN", 403)

    try:
        body = request.data
    except (ParseError, UnsupportedMediaType):
        return error("VALIDATION_ERROR", 422)

    if not isinstance(body, dict) or not all(
        isinstance(body.get(key), str) and body[key]
        for key in ("email", "password")
    ):
        return error("VALIDATION_ERROR", 422)

    user = authenticate_credentials(body["email"], body["password"])
    if user is None:
        return error("INVALID_CREDENTIALS", 401)

    profile = serialize_user(user)
    if profile is None or profile["role"] not in {"COLLABORATOR", "CLINIC"}:
        return error("FORBIDDEN", 403)

    session, token = create_session(user, mobile=True)
    if session is None:
        return error("INVALID_CREDENTIALS", 401)
    return JsonResponse({
        "data": {
            "token": token,
            "user": profile,
            "expiresAt": session.expires_at.isoformat(),
        }
    })


@never_cache
@api_view(["GET"])
@authentication_classes([])
def mobile_session(request):
    if COOKIE_NAME in request.COOKIES:
        return error("FORBIDDEN", 403)
    if bearer_token(request) is None:
        return error("UNAUTHENTICATED", 401)

    try:
        authenticated, _ = PI4TokenAuthentication().authenticate(request)
    except AuthenticationFailed:
        return error("UNAUTHENTICATED", 401)

    profile = serialize_user(authenticated.user)
    if profile is None or profile["role"] not in {"COLLABORATOR", "CLINIC"}:
        return error("FORBIDDEN", 403)
    return JsonResponse({"data": {"user": profile}})


@never_cache
@api_view(["POST"])
@authentication_classes([])
def mobile_logout(request):
    if COOKIE_NAME in request.COOKIES:
        return error("FORBIDDEN", 403)

    token = bearer_token(request)
    if token is None:
        return error("UNAUTHENTICATED", 401)
    revoke_session(token)
    return HttpResponse(status=204)
