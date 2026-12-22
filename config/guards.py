import json

from django.conf import settings
from django.core.cache import cache
from django.http import JsonResponse
from django.utils.crypto import salted_hmac

LOGIN = {"/api/v1/auth/login", "/api/v1/auth/mobile/login"}


def exceeded(category, value, limit):
    key = salted_hmac(category, value, algorithm="sha256").hexdigest()
    if cache.add(key, 1, timeout=60):
        return False
    try:
        return cache.incr(key) > limit
    except ValueError:  # expired between add and increment
        return False


class ApiGuards:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method == "POST" and request.path_info in LOGIN:
            if len(request.body) > 8192:
                return JsonResponse({"error": {"code": "BODY_TOO_LARGE"}}, status=413)
            if settings.PI4_LOGIN_LIMIT:
                try:
                    body = json.loads(request.body)
                except (ValueError, RecursionError):
                    return JsonResponse({"error": {"code": "VALIDATION_ERROR"}}, status=400)
                email = body.get("email") if isinstance(body, dict) else None
                if isinstance(email, str):
                    email = email.strip().casefold()
                else:
                    email = ""
                # Never trust a client-supplied forwarding header.
                if (exceeded("login-peer", request.META.get("REMOTE_ADDR", ""), 120)
                        or exceeded("login-account", email, settings.PI4_LOGIN_LIMIT)):
                    response = JsonResponse({"error": {"code": "RATE_LIMITED"}}, status=429)
                    response["Retry-After"] = "60"
                    response["Cache-Control"] = "no-store"
                    return response
        response = self.get_response(request)
        if request.path_info.startswith("/api/"):
            response["Cache-Control"] = "private, no-store"
            response["X-Robots-Tag"] = "noindex, nofollow"
        return response
