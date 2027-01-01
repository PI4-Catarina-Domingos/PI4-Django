
import base64
import binascii
import hashlib
import re
import secrets
import uuid

from datetime import timedelta

from django.contrib.auth.hashers import check_password
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import AuthSession, PI4User


SESSION_DURATION = timedelta(hours=12)
MOBILE_SESSION_DURATION = timedelta(minutes=30)

_MOBILE_TOKEN_PATTERN = re.compile(r"m_[A-Za-z0-9_-]{43}")

LEGACY_SCRYPT_WORK_FACTOR = 2**14
LEGACY_SCRYPT_BLOCK_SIZE = 8
LEGACY_SCRYPT_PARALLELISM = 1
LEGACY_SCRYPT_SALT_BYTES = 16
LEGACY_SCRYPT_KEY_BYTES = 32
LEGACY_SCRYPT_MAX_MEMORY = 32 * 1024 * 1024

DJANGO_SCRYPT_MAX_MEMORY = 64 * 1024 * 1024
DJANGO_SCRYPT_MAX_PARALLELISM = 16
DJANGO_SCRYPT_MAX_CPU_COST = 2**21

_LEGACY_SCRYPT_PATTERN = re.compile(
    r"scrypt\$16384\$8\$1\$(?P<salt>[0-9a-f]{32})\$(?P<digest>[0-9a-f]{64})"
)
_DUMMY_LEGACY_HASH = (
    "scrypt$16384$8$1$"
    + ("00" * LEGACY_SCRYPT_SALT_BYTES)
    + "$"
    + ("00" * LEGACY_SCRYPT_KEY_BYTES)
)


def _verify_legacy_scrypt(password, encoded):
    """Verifica o formato scrypt criado pela API Node.js anterior."""

    match = _LEGACY_SCRYPT_PATTERN.fullmatch(encoded)

    if match is None:
        return None

    try:
        expected = bytes.fromhex(match.group("digest"))
        actual = hashlib.scrypt(
            password=password.encode("utf-8"),
            salt=bytes.fromhex(match.group("salt")),
            n=LEGACY_SCRYPT_WORK_FACTOR,
            r=LEGACY_SCRYPT_BLOCK_SIZE,
            p=LEGACY_SCRYPT_PARALLELISM,
            maxmem=LEGACY_SCRYPT_MAX_MEMORY,
            dklen=LEGACY_SCRYPT_KEY_BYTES,
        )
    except (MemoryError, OverflowError, UnicodeEncodeError, ValueError):
        return False

    return secrets.compare_digest(actual, expected)


def _is_safe_django_scrypt(encoded):
    """Valida um scrypt nativo antes de delegar a verificação ao Django."""

    parts = encoded.split("$")

    if len(parts) != 6 or parts[0] != "scrypt":
        return False

    _, work_factor, salt, block_size, parallelism, digest = parts

    try:
        n = int(work_factor)
        r = int(block_size)
        p = int(parallelism)
        decoded_digest = base64.b64decode(digest, validate=True)
    except (binascii.Error, TypeError, ValueError):
        return False

    if (
        n <= 1
        or n & (n - 1)
        or r <= 0
        or p <= 0
        or p > DJANGO_SCRYPT_MAX_PARALLELISM
        or not 1 <= len(salt) <= 128
        or "$" in salt
        or len(decoded_digest) != 64
    ):
        return False

    memory_cost = 128 * n * r
    cpu_cost = n * r * p

    return (
        memory_cost <= DJANGO_SCRYPT_MAX_MEMORY
        and cpu_cost <= DJANGO_SCRYPT_MAX_CPU_COST
    )


def verify_stored_password(password, encoded):
    """Aceita hashes PI4 legados e hashes nativos suportados pelo Django."""

    if not isinstance(password, str) or not isinstance(encoded, str):
        return False

    legacy_result = _verify_legacy_scrypt(password, encoded)

    if legacy_result is not None:
        return legacy_result

    if encoded.startswith("scrypt$") and not _is_safe_django_scrypt(encoded):
        return False

    try:
        return check_password(password, encoded)
    except (AssertionError, TypeError, ValueError):
        return False


def hash_legacy_password(password):
    """Cria um hash no formato scrypt original da API PI4 Node.js."""

    if not isinstance(password, str):
        raise TypeError("password must be a string")

    salt = secrets.token_bytes(LEGACY_SCRYPT_SALT_BYTES)
    digest = hashlib.scrypt(
        password=password.encode("utf-8"),
        salt=salt,
        n=LEGACY_SCRYPT_WORK_FACTOR,
        r=LEGACY_SCRYPT_BLOCK_SIZE,
        p=LEGACY_SCRYPT_PARALLELISM,
        maxmem=LEGACY_SCRYPT_MAX_MEMORY,
        dklen=LEGACY_SCRYPT_KEY_BYTES,
    )
    return (
        f"scrypt${LEGACY_SCRYPT_WORK_FACTOR}${LEGACY_SCRYPT_BLOCK_SIZE}"
        f"${LEGACY_SCRYPT_PARALLELISM}${salt.hex()}${digest.hex()}"
    )


def authenticate_credentials(email, password):
    """
    Valida as credenciais de uma conta PI4.
    """

    if not isinstance(email, str) or not isinstance(password, str):
        return None

    normalized_email = email.strip().lower()

    if not normalized_email or not password or len(password) > 1024:
        return None

    try:
        user = PI4User.objects.get(email=normalized_email)
    except PI4User.DoesNotExist:
        verify_stored_password(password, _DUMMY_LEGACY_HASH)
        return None

    password_is_valid = verify_stored_password(password, user.password_hash)

    if not user.active or not password_is_valid:
        return None

    return user


def is_mobile_token(raw_token):
    return isinstance(raw_token, str) and _MOBILE_TOKEN_PATTERN.fullmatch(raw_token) is not None


@transaction.atomic
def create_session(user, *, mobile=False):
    """
    Cria uma sessão com token aleatório.
    Apenas o hash SHA-256 é armazenado na BD.
    """

    # Serialize login with password rotation, including mobile logins.
    current = PI4User.objects.select_for_update().get(pk=user.pk)
    if not current.active or current.password_hash != user.password_hash:
        return None, None
    raw_token = f"m_{secrets.token_urlsafe(32)}" if mobile else secrets.token_urlsafe(48)
    duration = MOBILE_SESSION_DURATION if mobile else SESSION_DURATION

    token_hash = hashlib.sha256(
        raw_token.encode("utf-8")
    ).hexdigest()

    now = timezone.now()

    session = AuthSession.objects.create(
        id=uuid.uuid4(),
        user=user,
        token_hash=token_hash,
        created_at=now,
        expires_at=now + duration,
    )

    return session, raw_token


def revoke_session(raw_token):
    """
    Revoga uma sessão através do token recebido.
    """

    if not isinstance(raw_token, str) or not raw_token:
        return False

    token_hash = hashlib.sha256(
        raw_token.encode("utf-8")
    ).hexdigest()

    updated = AuthSession.objects.filter(
        token_hash=token_hash,
        revoked_at__isnull=True,
    ).update(
        revoked_at=timezone.now()
    )

    return updated > 0
