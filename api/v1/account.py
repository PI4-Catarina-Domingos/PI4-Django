"""Password operations for the existing PI4 cookie and scrypt contract."""
import hashlib
import json
import logging
import secrets
from concurrent.futures import ThreadPoolExecutor
from html import escape
from threading import BoundedSemaphore
from types import SimpleNamespace
from uuid import UUID

from django.conf import settings
from django.core import signing
from django.core.mail import EmailMultiAlternatives
from django.db import DatabaseError, connections, transaction
from django.http import JsonResponse
from django.utils.crypto import salted_hmac
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_POST
from rest_framework.exceptions import AuthenticationFailed

from apps.accounts.admin_service import AdminOperationError, normalize_email, reset_password, validate_password
from apps.accounts.auth_service import is_mobile_token, verify_stored_password
from apps.accounts.authentication import PI4TokenAuthentication
from django.utils import timezone
from apps.core.admin_audit import record_admin_event
from apps.accounts.models import AuthSession, PI4User
from apps.core.admin_audit import AdminAuditUnavailable
from config.guards import exceeded
from .auth import COOKIE_NAME, serialize_user

logger = logging.getLogger(__name__)
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="pi4-mail")
_slots = BoundedSemaphore(16)
INVALID = "A ligação é inválida, já foi utilizada ou expirou."
LIMIT = "Demasiadas tentativas. Aguarde um minuto."


def error(message, status=400):
    return JsonResponse({"error": message}, status=status)


def signer(user):
    # A new scrypt salt on every password change invalidates all outstanding links.
    key = salted_hmac("pi4.recovery.key", f"{user.pk}:{user.email}:{user.password_hash}",
                      algorithm="sha256").hexdigest()
    return signing.TimestampSigner(key=key, salt="pi4.recovery.v1", fallback_keys=[])


@sensitive_variables()
def deliver(email):
    user = PI4User.objects.filter(email=email, active=True).first()
    profile = serialize_user(user) if user else None
    if not profile:
        return
    token = signer(user).sign(f"{user.pk.hex}.{secrets.token_urlsafe(32)}")
    area = "clinic" if profile["role"] == "CLINIC" else "admin"
    link = f"{settings.PI4_RECOVERY_ORIGIN}/{area}#recover={token}"
    title = "Definir uma nova palavra-passe"
    text = "Esta ligação é pessoal, só pode ser usada uma vez e expira em 30 minutos."
    footer = "Se não pediu esta alteração, ignore a mensagem. A sua palavra-passe mantém-se."
    msg = EmailMultiAlternatives(
        f"Catarina Domingos · {title}", f"{title}\n{text}\n{link}\n\n{footer}", to=[user.email])
    msg.attach_alternative(f"""<div lang="pt-PT" style="background:#f4f0e7;padding:32px;color:#262626;font:16px/1.6 Arial">
    <strong style="letter-spacing:2px">CATARINA DOMINGOS</strong><br>Laboratório de prótese dentária
    <h1 style="font:30px Georgia">{title}</h1><p>{text}</p>
    <p><a style="display:inline-block;background:#090909;color:white;padding:13px 22px;border-bottom:3px solid #bba17c"
    href="{escape(link)}">Definir palavra-passe</a></p><p>{footer}</p></div>""", "text/html")
    if msg.send() != 1:
        raise RuntimeError
    logger.info("account.recovery.sent")


def worker(email):
    try:
        deliver(email)
    except Exception:
        logger.error("account.recovery.delivery_failed")
    finally:
        _slots.release()
        connections.close_all()


def enqueue(email):
    # Lookup and SMTP both run outside the request for all valid addresses.
    if not _slots.acquire(blocking=False):
        logger.warning("account.recovery.queue_full")
        return
    try:
        _pool.submit(worker, email)
    except RuntimeError:
        _slots.release()
        logger.error("account.recovery.queue_unavailable")


def cookie_user(request):
    raw = request.COOKIES.get(COOKIE_NAME)
    if not raw or is_mobile_token(raw):
        return None
    try:
        auth = PI4TokenAuthentication().authenticate(
            SimpleNamespace(headers={"Authorization": f"Bearer {raw}"}))
    except AuthenticationFailed:
        return None
    return auth[0].user if auth else None


@sensitive_variables()
def by_link(token):
    try:
        if len(token) > 256 or not token.isascii():
            return None
        uid, nonce = token.partition(":")[0].split(".")
        if len(nonce) != 43 or len(uid) != 32:
            return None
        user = PI4User.objects.select_for_update().get(pk=UUID(hex=uid), active=True)
        signer(user).unsign(token, max_age=1800)
        return user if serialize_user(user) else None
    except (ValueError, signing.BadSignature, PI4User.DoesNotExist):
        return None


@sensitive_variables()
def apply_password(request, body, action):
    with transaction.atomic():
        if action == "reset":
            user = by_link(body["token"])
            if not user:
                return error(INVALID)
        else:
            actor = cookie_user(request)
            if not actor:
                return error("Inicie sessão novamente.", 401)
            if exceeded("password-change", str(actor.pk), 5):
                return error(LIMIT, 429)
            user = PI4User.objects.select_for_update().get(pk=actor.pk, active=True)
            if not cookie_user(request) or not verify_stored_password(body["currentPassword"], user.password_hash):
                return error("Verifique a palavra-passe atual.")
            if action == "sessions":
                digest = hashlib.sha256(request.COOKIES[COOKIE_NAME].encode()).hexdigest()
                now = timezone.now()
                revoked = AuthSession.objects.filter(
                    user=user, revoked_at=None, expires_at__gt=now
                ).exclude(token_hash=digest).update(revoked_at=now)
                if revoked:
                    record_admin_event(user.pk, "USER", user.pk, "SESSIONS_REVOKE")
                return JsonResponse({"revoked": revoked})
        password = validate_password(body["newPassword"])
        if verify_stored_password(password, user.password_hash):
            return error("Escolha uma palavra-passe diferente da atual.")
        reset_password(user.pk, password, actor_id=user.pk)
    logger.info("account.password.%s", action)
    response = JsonResponse({"ok": True})
    if action == "change":
        response.delete_cookie(COOKIE_NAME, path="/", samesite="Lax")
    return response


@csrf_protect
@require_POST
@sensitive_variables()
def password(request, action):
    if request.content_type != "application/json" or len(request.body) > 8192:
        return error("Pedido inválido.")
    if action in {"request", "reset"} and not settings.PI4_RECOVERY_ENABLED:
        return error("Recuperação indisponível. Contacte o laboratório.", 503)
    fields = {"sessions": {"currentPassword"}, "request": {"email"}, "reset": {"token", "newPassword"},
              "change": {"currentPassword", "newPassword"}}
    try:
        body = json.loads(request.body)
        if not isinstance(body, dict) or set(body) != fields[action] or not all(
                isinstance(v, str) and 0 < len(v) <= 1024 for v in body.values()):
            return error("Pedido inválido.")
    except (ValueError, RecursionError):
        return error("Pedido inválido.")
    if exceeded("password-ip-" + action, request.META.get("REMOTE_ADDR", ""), 30):
        return error(LIMIT, 429)
    try:
        if action == "request":
            email = normalize_email(body["email"])
            if not exceeded("recovery-recipient", email, 3):
                enqueue(email)
            return JsonResponse({"ok": True}, status=202)
        return apply_password(request, body, action)
    except AdminOperationError as exc:
        return error(exc.message)
    except (DatabaseError, AdminAuditUnavailable, PI4User.DoesNotExist):
        return error("Não foi possível concluir a operação.", 503)

