"""Shared guards and response contract for DB-05."""
import json
import re
from functools import wraps
from types import SimpleNamespace
from uuid import UUID, uuid4

from django.core.exceptions import RequestDataTooBig
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt, csrf_protect
from rest_framework.exceptions import AuthenticationFailed

from apps.accounts.authentication import PI4TokenAuthentication
from apps.accounts.auth_service import is_mobile_token
from apps.accounts.models import ClinicMembership
from apps.collaborators.models import CollaboratorPermission
from apps.core.access import record_read
from apps.core.admin_audit import AdminAuditEvent
from apps.core.db05 import installed
from .auth import COOKIE_NAME
from .mobile_auth import bearer_token


class Problem(Exception):
    def __init__(self, status=422, code="VALIDATION_ERROR", message="Campos inválidos ou em falta."):
        self.status, self.code, self.message = status, code, message


def require(condition):
    if not condition:
        raise Problem()


def allow(condition):
    if not condition:
        raise Problem(403, "FORBIDDEN", "Operação não autorizada.")


def found(value):
    if value is None:
        raise Problem(404, "NOT_FOUND", "Registo não encontrado.")
    return value


def identifier(value):
    try:
        return UUID(str(value))
    except ValueError:
        raise Problem() from None


def label(value, maximum=200):
    require(isinstance(value, str) and 0 < len(value.strip()) <= maximum and "\x00" not in value)
    return value.strip()


def fields(data, allowed, required=()):
    require(isinstance(data, dict) and data and set(required) <= data.keys() <= set(allowed))
    if "active" in data:
        require(type(data["active"]) is bool)


def actor_for(request):
    cookie = request.COOKIES.get(COOKIE_NAME)
    if "Authorization" in request.headers:
        allow(COOKIE_NAME not in request.COOKIES)
        token = bearer_token(request)
    else:
        token = cookie if cookie and not is_mobile_token(cookie) else None
    if not token:
        raise AuthenticationFailed()
    actor, _ = PI4TokenAuthentication().authenticate(
        SimpleNamespace(headers={"Authorization": f"Bearer {token}"})
    )
    allow(actor.role in {"ADMIN", "CLINIC", "COLLABORATOR"})
    allow(not (actor.role == "ADMIN" and not cookie))
    actor.admin = actor.role == "ADMIN"
    actor.clinic = None
    actor.orders = actor.works = actor.admin
    if actor.role == "CLINIC":
        actor.clinic = ClinicMembership.objects.filter(user=actor.user).values_list("clinic_id", flat=True).first()
        allow(actor.clinic is not None)
    if actor.role == "COLLABORATOR":
        permissions = CollaboratorPermission.objects.filter(user=actor.user)
        if request.method != "GET":
            permissions = permissions.select_for_update()
        row = permissions.first()
        actor.orders = bool(row and row.can_create_orders)
        actor.works = bool(row and row.can_create_works)
    return actor


def failure(status, code, message):
    return JsonResponse({"error": {"code": code, "message": message}}, status=status)


def endpoint(*methods, read_resource=None):
    def decorate(view):
        @wraps(view)
        def run(request, **kwargs):
            if request.method not in methods:
                return failure(405, "METHOD_NOT_ALLOWED", "Método não permitido.")
            try:
                with transaction.atomic():
                    actor = actor_for(request)
                    if not installed():
                        raise Problem(503, "NOT_CONFIGURED", "O módulo de encomendas ainda não está disponível.")
                    if actor.clinic:
                        with connection.cursor() as cursor:
                            cursor.execute("SELECT active FROM pi4.clinics WHERE id=%s", [actor.clinic])
                            allow(cursor.fetchone() == (True,))
                    body = {}
                    if request.method != "GET":
                        require(request.content_type == "application/json")
                        if len(request.body) > 65536:
                            raise RequestDataTooBig()
                        try:
                            body = json.loads(request.body)
                        except ValueError:
                            raise Problem() from None
                        require(isinstance(body, dict))
                    response = view(request, actor, body, **kwargs)
                    if read_resource and request.method == "GET" and response.status_code == 200:
                        record_read(actor, read_resource, kwargs.get("pk"))
                    return response
            except Problem as exc:
                return failure(exc.status, exc.code, exc.message)
            except AuthenticationFailed:
                return failure(401, "UNAUTHENTICATED", "Sessão inválida ou expirada.")
            except RequestDataTooBig:
                return failure(413, "BODY_TOO_LARGE", "Pedido demasiado grande.")
            except (UnicodeError, json.JSONDecodeError, RecursionError):
                return failure(422, "VALIDATION_ERROR", "Pedido inválido.")
            except IntegrityError:
                return failure(409, "CONFLICT", "Registo duplicado ou alteração incompatível.")
            except DatabaseError as exc:
                if getattr(exc.__cause__, "sqlstate", None) in ("40P01", "40001", "55P03"):
                    return failure(409, "CONFLICT", "Atualize os dados e tente novamente.")
                return failure(503, "DATABASE_UNAVAILABLE", "Serviço temporariamente indisponível.")

        protected = csrf_protect(run)

        @csrf_exempt
        @never_cache
        @wraps(view)
        def dispatch(request, **kwargs):
            # Only an explicit mobile token without any session cookie can bypass CSRF.
            if COOKIE_NAME not in request.COOKIES and bearer_token(request):
                return run(request, **kwargs)
            response = protected(request, **kwargs)
            if response.status_code == 403 and not isinstance(response, JsonResponse):
                return failure(403, "CSRF_FAILED", "Atualize a sessão e tente novamente.")
            return response
        return dispatch
    return decorate


def audit(actor, entity, pk, op, names):
    AdminAuditEvent.objects.create(id=uuid4(), actor_user_id=actor.id, entity_type=entity,
                                   entity_id=pk, operation=op, changed_fields=sorted(names))


def ok(data, status=200):
    return JsonResponse({"data": data}, status=status)


def page_args(query, default=20):
    limit, offset = query.get("limit", str(default)), query.get("cursor", "0")
    require(re.fullmatch("[0-9]{1,3}", limit) and 1 <= int(limit) <= 100)
    require(re.fullmatch("[0-9]{1,9}", offset))
    return int(limit), int(offset)


def listing(request, items, render, sorts, default, filters=()):
    query = request.GET
    require(all(len(values) == 1 for _, values in query.lists()))
    require(set(query) <= {"q", "sort", "limit", "cursor", *filters})
    key = query.get("sort", default)
    field = key.removeprefix("-")
    require(field in sorts)
    order = ("-" if key.startswith("-") else "") + sorts[field]
    limit, offset = page_args(query)
    batch = list(items.order_by(order, "id")[offset:offset + limit + 1])
    more = len(batch) > limit
    return JsonResponse({
        "data": [render(row) for row in batch[:limit]],
        "page": {"limit": limit, "hasMore": more, "nextCursor": str(offset + limit) if more else None},
    })


def search(request):
    term = request.GET.get("q", "").strip()
    require(len(term) <= 200 and "\x00" not in term)
    return term


def by_active(request, rows):
    value = request.GET.get("active")
    if value is None:
        return rows
    require(value in ("true", "false"))
    return rows.filter(active=value == "true")


def scope(request, actor):
    selected = request.GET.get("clinicId")
    if selected is not None:
        selected = identifier(selected)
        if actor.clinic and selected != actor.clinic:
            found(None)
    return actor.clinic or selected
