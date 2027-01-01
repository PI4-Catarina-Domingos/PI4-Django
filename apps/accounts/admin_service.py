import re
import uuid

from django.conf import settings

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from apps.core.db05 import installed
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone

from apps.accounts.auth_service import hash_legacy_password, verify_stored_password
from apps.accounts.models import AuthSession, ClinicMembership, PI4User, UserRole
from apps.clinics.models import Clinic
from apps.collaborators.models import CollaboratorPermission
from apps.core.admin_audit import record_admin_event


ROLE_ADMIN = "ADMIN"
ROLE_COLLABORATOR = "COLLABORATOR"
ROLE_CLINIC = "CLINIC"
ROLES = {ROLE_ADMIN, ROLE_COLLABORATOR, ROLE_CLINIC}


class AdminOperationError(Exception):
    def __init__(self, code, message, *, status=400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _text(value, label, *, maximum=200):
    if not isinstance(value, str):
        raise AdminOperationError("invalid_field", f"{label} inválido.")
    cleaned = value.strip()
    if not cleaned or len(cleaned) > maximum:
        raise AdminOperationError("invalid_field", f"{label} inválido.")
    return cleaned


def normalize_email(value):
    email = _text(value, "Email", maximum=254).lower()
    try:
        validate_email(email)
    except ValidationError:
        raise AdminOperationError("invalid_email", "Introduza um email válido.") from None
    return email


def validate_password(value):
    if not isinstance(value, str) or not 12 <= len(value) <= 1024:
        raise AdminOperationError(
            "invalid_password",
            "A palavra-passe deve ter entre 12 e 1024 caracteres.",
        )
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise AdminOperationError("invalid_password", "A palavra-passe contém caracteres inválidos.") from None
    checks = (
        re.search(r"[a-z]", value),
        re.search(r"[A-Z]", value),
        re.search(r"[0-9]", value),
        re.search(r"[^A-Za-z0-9]", value),
    )
    if not all(checks):
        raise AdminOperationError(
            "invalid_password",
            "A palavra-passe deve incluir minúscula, maiúscula, número e símbolo.",
        )
    return value


def _role(value):
    if value not in ROLES:
        raise AdminOperationError("invalid_role", "Role inválida.")
    return value


def _boolean(value, label):
    if not isinstance(value, bool):
        raise AdminOperationError("invalid_field", f"{label} deve ser booleano.")
    return value


def _permissions(payload, current=None):
    if payload is None:
        return current or {"canCreateOrders": False, "canCreateWorks": False}
    if not isinstance(payload, dict) or set(payload) - {"canCreateOrders", "canCreateWorks"}:
        raise AdminOperationError("invalid_permissions", "Permissões inválidas.")
    base = current or {"canCreateOrders": False, "canCreateWorks": False}
    return {
        "canCreateOrders": _boolean(
            payload.get("canCreateOrders", base["canCreateOrders"]),
            "canCreateOrders",
        ),
        "canCreateWorks": _boolean(
            payload.get("canCreateWorks", base["canCreateWorks"]),
            "canCreateWorks",
        ),
    }


def _clinic(clinic_id):
    if not isinstance(clinic_id, str):
        raise AdminOperationError("clinic_required", "Selecione uma clínica.")
    try:
        parsed = uuid.UUID(clinic_id)
    except (ValueError, TypeError, AttributeError):
        raise AdminOperationError("invalid_clinic", "Clínica inválida.") from None
    try:
        return Clinic.objects.get(id=parsed)
    except Clinic.DoesNotExist:
        raise AdminOperationError("invalid_clinic", "A clínica indicada não existe.") from None


def _role_for(user):
    try:
        return UserRole.objects.get(user=user).role_code
    except UserRole.DoesNotExist:
        raise AdminOperationError(
            "invalid_profile", "O utilizador não possui uma role válida.", status=409
        ) from None


def _current_permissions(user):
    try:
        item = CollaboratorPermission.objects.get(user=user)
        return {
            "canCreateOrders": item.can_create_orders,
            "canCreateWorks": item.can_create_works,
        }
    except CollaboratorPermission.DoesNotExist:
        return {"canCreateOrders": False, "canCreateWorks": False}


def _current_clinic_id(user):
    try:
        return str(ClinicMembership.objects.get(user=user).clinic_id)
    except ClinicMembership.DoesNotExist:
        return None


def _lock_active_administrators():
    if connection.vendor != "postgresql":
        return set(
            UserRole.objects.select_for_update()
            .filter(role_code=ROLE_ADMIN, user__active=True)
            .values_list("user_id", flat=True)
        )
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT u.id
            FROM users u
            JOIN user_roles r ON r.user_id = u.id
            WHERE u.active AND r.role_code = %s
            ORDER BY u.id
            FOR UPDATE OF u, r
            """,
            [ROLE_ADMIN],
        )
        return {row[0] for row in cursor.fetchall()}


def _revoke_sessions(user):
    return AuthSession.objects.filter(
        user=user,
        revoked_at__isnull=True,
    ).update(revoked_at=timezone.now())


def _apply_relations(user, role, clinic, permissions):
    UserRole.objects.update_or_create(user=user, defaults={"role_code": role})
    if role == ROLE_ADMIN:
        ClinicMembership.objects.filter(user=user).delete()
        CollaboratorPermission.objects.filter(user=user).delete()
    elif role == ROLE_COLLABORATOR:
        ClinicMembership.objects.filter(user=user).delete()
        CollaboratorPermission.objects.update_or_create(
            user=user,
            defaults={
                "can_create_orders": permissions["canCreateOrders"],
                "can_create_works": permissions["canCreateWorks"],
            },
        )
    else:
        CollaboratorPermission.objects.filter(user=user).delete()
        ClinicMembership.objects.update_or_create(user=user, defaults={"clinic": clinic})


def create_user(payload, *, actor_id, entity_type="USER"):
    if not isinstance(payload, dict):
        raise AdminOperationError("invalid_body", "Pedido inválido.")
    allowed = {"email", "displayName", "password", "role", "permissions", "clinicId"}
    if set(payload) - allowed:
        raise AdminOperationError("unknown_field", "O pedido contém campos desconhecidos.")

    email = normalize_email(payload.get("email"))
    display_name = _text(payload.get("displayName"), "Nome")
    password = validate_password(payload.get("password"))
    role = _role(payload.get("role"))
    if role != ROLE_CLINIC and payload.get("clinicId") not in {None, ""}:
        raise AdminOperationError("invalid_relation", "Apenas contas CLINIC podem ter clínica.")
    if role != ROLE_COLLABORATOR and "permissions" in payload:
        raise AdminOperationError(
            "invalid_relation", "Apenas contas COLLABORATOR podem ter estas permissões."
        )
    permissions = _permissions(payload.get("permissions"))
    clinic = _clinic(payload.get("clinicId")) if role == ROLE_CLINIC else None

    try:
        with transaction.atomic():
            if PI4User.objects.filter(email=email).exists():
                raise AdminOperationError(
                    "duplicate_email", "Já existe uma conta com este email.", status=409
                )
            user = PI4User.objects.create(
                id=uuid.uuid4(),
                email=email,
                display_name=display_name,
                password_hash=hash_legacy_password(password),
                active=True,
                created_at=timezone.now(),
            )
            _apply_relations(user, role, clinic, permissions)
            fields = ["email", "display_name", "active"]
            if entity_type == "USER":
                fields.append("role_code")
            if role == ROLE_COLLABORATOR:
                fields.extend(["can_create_orders", "can_create_works"])
            if clinic is not None:
                fields.append("clinic_id")
            record_admin_event(actor_id, entity_type, user.id, "CREATE", fields)
    except IntegrityError:
        raise AdminOperationError(
            "duplicate_email", "Já existe uma conta com este email.", status=409
        ) from None
    return user


def update_user(user_id, payload, *, actor_id, required_role=None, rejected_role=None):
    if not isinstance(payload, dict) or not payload:
        raise AdminOperationError("invalid_body", "Pedido inválido.")
    allowed = {"email", "displayName", "role", "active", "permissions", "clinicId"}
    if set(payload) - allowed:
        raise AdminOperationError("unknown_field", "O pedido contém campos desconhecidos.")

    with transaction.atomic():
        active_admins = _lock_active_administrators()
        try:
            user = PI4User.objects.select_for_update().get(id=user_id)
        except PI4User.DoesNotExist:
            raise AdminOperationError("not_found", "Utilizador não encontrado.", status=404) from None

        old_role = _role_for(user)
        if required_role is not None and old_role != required_role:
            raise AdminOperationError(
                "not_found", "Colaborador não encontrado.", status=404
            )
        if rejected_role is not None and old_role == rejected_role:
            raise AdminOperationError(
                "duplicate_profile",
                "A conta indicada já está associada a um colaborador.",
                status=409,
            )
        old_permissions = _current_permissions(user)
        old_clinic_id = _current_clinic_id(user)
        role = _role(payload.get("role", old_role))
        if role != ROLE_CLINIC and payload.get("clinicId") not in {None, ""}:
            raise AdminOperationError("invalid_relation", "Apenas contas CLINIC podem ter clínica.")
        if role != ROLE_COLLABORATOR and "permissions" in payload:
            raise AdminOperationError(
                "invalid_relation", "Apenas contas COLLABORATOR podem ter estas permissões."
            )
        active = _boolean(payload.get("active", user.active), "active")
        email = normalize_email(payload.get("email", user.email))
        display_name = _text(payload.get("displayName", user.display_name), "Nome")
        permissions = _permissions(payload.get("permissions"), old_permissions)
        clinic_id = payload.get("clinicId", old_clinic_id)
        clinic = _clinic(clinic_id) if role == ROLE_CLINIC else None

        if (settings.PI4_OPERATIONAL_WORKFLOW_ENABLED and old_role == ROLE_COLLABORATOR
                and (not active or role != ROLE_COLLABORATOR)):
            with connection.cursor() as cursor:
                cursor.execute("SELECT to_regclass('pi4.production_eligibilities')")
                if cursor.fetchone()[0]:
                    cursor.execute("SELECT active FROM pi4.production_eligibilities WHERE user_id=%s FOR UPDATE",
                                   [user.id])
                    cursor.execute("""SELECT 1 FROM pi4.stage_executions WHERE assigned_user_id=%s
                                      AND status IN ('AVAILABLE','IN_PROGRESS','PAUSED') LIMIT 1""", [user.id])
                    if cursor.fetchone():
                        raise AdminOperationError("work_assigned", "Existem etapas atribuídas.", status=409)
                    cursor.execute("UPDATE pi4.production_eligibilities SET active=false WHERE user_id=%s", [user.id])

        removes_active_admin = (
            user.id in active_admins and (not active or role != ROLE_ADMIN)
        )
        if removes_active_admin and len(active_admins) <= 1:
            raise AdminOperationError(
                "last_active_admin",
                "Não é possível remover o último administrador ativo.",
                status=409,
            )

        security_changed = (
            role != old_role
            or active != user.active
            or (role == ROLE_COLLABORATOR and permissions != old_permissions)
            or (role == ROLE_CLINIC and str(clinic.id) != old_clinic_id)
        )
        entity_type = "COLLABORATOR" if required_role == ROLE_COLLABORATOR else "USER"
        profile_fields = [
            field
            for field, value in (("email", email), ("display_name", display_name))
            if getattr(user, field) != value
        ]
        active_changed = active != user.active
        clinic_changed = (str(clinic.id) if clinic is not None else None) != old_clinic_id
        permission_fields = [
            field
            for key, field in (
                ("canCreateOrders", "can_create_orders"),
                ("canCreateWorks", "can_create_works"),
            )
            if (role == ROLE_COLLABORATOR) != (old_role == ROLE_COLLABORATOR)
            or (role == ROLE_COLLABORATOR and permissions[key] != old_permissions[key])
        ]
        user.email = email
        user.display_name = display_name
        user.active = active
        try:
            user.save(update_fields=["email", "display_name", "active"])
            _apply_relations(user, role, clinic, permissions)
        except IntegrityError:
            raise AdminOperationError(
                "duplicate_email", "Já existe uma conta com este email.", status=409
            ) from None
        if security_changed:
            if _revoke_sessions(user):
                record_admin_event(actor_id, entity_type, user.id, "SESSIONS_REVOKE")
        if profile_fields:
            record_admin_event(actor_id, entity_type, user.id, "UPDATE", profile_fields)
        if active_changed:
            record_admin_event(
                actor_id, entity_type, user.id, "ACTIVATE" if active else "DEACTIVATE", ["active"]
            )
        if role != old_role:
            fields = ["role_code", *permission_fields]
            if clinic_changed:
                fields.append("clinic_id")
            record_admin_event(actor_id, "USER", user.id, "ROLE_CHANGE", fields)
            if rejected_role == ROLE_COLLABORATOR:
                record_admin_event(actor_id, "COLLABORATOR", user.id, "CREATE", permission_fields)
        else:
            if permission_fields:
                record_admin_event(actor_id, entity_type, user.id, "PERMISSIONS_CHANGE", permission_fields)
            if clinic_changed:
                record_admin_event(actor_id, "USER", user.id, "CLINIC_ASSOCIATIONS_CHANGE", ["clinic_id"])
    return user


def reset_password(user_id, password, *, actor_id, reason=None):
    password = validate_password(password)
    with transaction.atomic():
        try:
            user = PI4User.objects.select_for_update().get(id=user_id)
        except PI4User.DoesNotExist:
            raise AdminOperationError("not_found", "Utilizador não encontrado.", status=404) from None
        if verify_stored_password(password, user.password_hash):
            raise AdminOperationError("password_unchanged", "Escolha uma palavra-passe diferente da atual.")
        user.password_hash = hash_legacy_password(password)
        user.save(update_fields=["password_hash"])
        revoked = _revoke_sessions(user)
        audit_fields = ["password_hash"]
        if reason:
            audit_fields.append(f"reason:{reason}")
        record_admin_event(actor_id, "USER", user.id, "PASSWORD_RESET", audit_fields)
        if revoked:
            record_admin_event(actor_id, "USER", user.id, "SESSIONS_REVOKE")
    return user, revoked


def revoke_user_sessions(user_id, *, actor_id):
    with transaction.atomic():
        try:
            user = PI4User.objects.select_for_update().get(id=user_id)
        except PI4User.DoesNotExist:
            raise AdminOperationError("not_found", "Utilizador não encontrado.", status=404) from None
        if installed():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("CALL pi4.revoke_user_sessions_audited(%s,%s,NULL)", [actor_id, user.id])
                    revoked, = cursor.fetchone()
            except DatabaseError as exc:
                code = getattr(exc.__cause__, "sqlstate", None)
                if code == "P0002":
                    raise AdminOperationError("not_found", "Utilizador não encontrado.", status=404) from None
                if code == "42501":
                    raise AdminOperationError("forbidden", "Revogação não autorizada.", status=403) from None
                raise
        else:
            revoked = _revoke_sessions(user)
            record_admin_event(actor_id, "USER", user.id, "SESSIONS_REVOKE")
    return user, revoked
