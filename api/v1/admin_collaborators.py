from django.db.models import Q
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from apps.accounts.admin_service import (
    AdminOperationError,
    ROLE_COLLABORATOR,
    create_user,
    update_user,
)
from apps.accounts.models import PI4User

from .admin_users import (
    _admin,
    _error,
    _operation,
    _parse_body,
    _serialize,
    _user_query,
    _uuid,
)


def _collaborator_query():
    return _user_query().filter(role__role_code=ROLE_COLLABORATOR)


def _serialize_collaborator(user):
    serialized = _serialize(user)
    return {
        "id": serialized["id"],
        "account": {
            "id": serialized["id"],
            "email": serialized["email"],
            "displayName": serialized["displayName"],
            "active": serialized["active"],
            "createdAt": serialized["createdAt"],
            "activeSessions": serialized["activeSessions"],
        },
        "profile": {"permissions": serialized["permissions"]},
    }


def _available_accounts():
    users = (
        _user_query()
        .exclude(role__role_code=ROLE_COLLABORATOR)
        .filter(role__role_code__in={"ADMIN", "CLINIC"})
        .order_by("display_name", "email", "id")[:500]
    )
    return [
        {
            "id": str(user.id),
            "email": user.email,
            "displayName": user.display_name,
            "active": user.active,
            "role": user.role.role_code,
        }
        for user in users
    ]


def _create_payload(body, *, actor_id):
    if set(body) - {"account", "permissions"}:
        raise AdminOperationError("unknown_field", "O pedido contém campos desconhecidos.")
    account = body.get("account")
    if not isinstance(account, dict):
        raise AdminOperationError("invalid_account", "Conta de utilizador inválida.")
    permissions = body.get("permissions", {})
    if "userId" in account:
        if set(account) != {"userId"}:
            raise AdminOperationError(
                "invalid_account",
                "Ao associar uma conta existente indique apenas userId.",
            )
        user = update_user(
            _uuid(account["userId"]),
            {"role": ROLE_COLLABORATOR, "permissions": permissions},
            actor_id=actor_id,
            rejected_role=ROLE_COLLABORATOR,
        )
    else:
        if set(account) - {"email", "displayName", "password"}:
            raise AdminOperationError("invalid_account", "Conta de utilizador inválida.")
        user = create_user(
            {
                **account,
                "role": ROLE_COLLABORATOR,
                "permissions": permissions,
            },
            actor_id=actor_id,
            entity_type="COLLABORATOR",
        )
    return user


def _update_payload(body):
    if not body or set(body) - {"account", "permissions"}:
        raise AdminOperationError("invalid_body", "Pedido inválido.")
    payload = {}
    if "account" in body:
        account = body["account"]
        if not isinstance(account, dict) or not account or set(account) - {
            "email",
            "displayName",
            "active",
        }:
            raise AdminOperationError("invalid_account", "Conta de utilizador inválida.")
        payload.update(account)
    if "permissions" in body:
        payload["permissions"] = body["permissions"]
    if not payload:
        raise AdminOperationError("invalid_body", "Pedido inválido.")
    return payload


@csrf_protect
@require_http_methods(["GET", "POST"])
def collaborators(request):
    actor, denied = _admin(request)
    if denied:
        return denied

    if request.method == "POST":
        def create():
            user = _create_payload(_parse_body(request), actor_id=actor.id)
            item = _collaborator_query().get(id=user.id)
            return JsonResponse(
                {"data": {"collaborator": _serialize_collaborator(item)}},
                status=201,
            )

        return _operation(create)

    queryset = _collaborator_query().order_by("display_name", "email", "id")
    query = request.GET.get("q", "").strip()
    active = request.GET.get("active", "").strip().lower()
    permission = request.GET.get("permission", "").strip().lower()
    if len(query) > 200:
        return _error("invalid_query", "Pesquisa inválida.", 400)
    if query:
        queryset = queryset.filter(
            Q(display_name__icontains=query) | Q(email__icontains=query)
        )
    if active:
        if active not in {"true", "false"}:
            return _error("invalid_active", "Estado inválido.", 400)
        queryset = queryset.filter(active=active == "true")
    if permission:
        if permission == "orders":
            queryset = queryset.filter(collaborator_permissions__can_create_orders=True)
        elif permission == "works":
            queryset = queryset.filter(collaborator_permissions__can_create_works=True)
        else:
            return _error("invalid_permission", "Permissão inválida.", 400)
    items = list(queryset[:500])
    base = _collaborator_query()
    return JsonResponse(
        {
            "data": {
                "collaborators": [_serialize_collaborator(user) for user in items],
                "totals": {
                    "all": base.count(),
                    "active": base.filter(active=True).count(),
                    "inactive": base.filter(active=False).count(),
                },
                "availableAccounts": _available_accounts(),
            }
        }
    )


@csrf_protect
@require_http_methods(["GET", "PATCH"])
def collaborator_detail(request, collaborator_id):
    actor, denied = _admin(request)
    if denied:
        return denied
    parsed_id = _uuid(collaborator_id)

    if request.method == "PATCH":
        def update():
            user = update_user(
                parsed_id,
                _update_payload(_parse_body(request)),
                actor_id=actor.id,
                required_role=ROLE_COLLABORATOR,
            )
            item = _collaborator_query().get(id=user.id)
            return JsonResponse(
                {"data": {"collaborator": _serialize_collaborator(item)}}
            )

        return _operation(update)

    try:
        item = _collaborator_query().get(id=parsed_id)
    except PI4User.DoesNotExist:
        return _error("not_found", "Colaborador não encontrado.", 404)
    return JsonResponse({"data": {"collaborator": _serialize_collaborator(item)}})
