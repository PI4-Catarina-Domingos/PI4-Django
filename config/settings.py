import os
import re
from pathlib import Path

from dotenv import load_dotenv
from django.core.exceptions import ImproperlyConfigured

from .database import database_for_target, workflow_allowed

BASE_DIR = Path(__file__).resolve().parent.parent
if not (os.environ.get("RENDER") or os.environ.get("PI4_DB_TARGET") in {"test", "staging"}
        or os.environ.get("PI4_DB_NAME") in {"pi4_core_test", "pi4_operational_test", "pi4_abd_test"}):
    load_dotenv(BASE_DIR / ".env", override=False)

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-only-change-this-key")
DEBUG = os.environ.get("DJANGO_DEBUG", "false").lower() == "true"
ALLOWED_HOSTS = [
    host.strip()
    for host in os.environ.get("DJANGO_ALLOWED_HOSTS", "127.0.0.1,localhost").split(",")
    if host.strip()
]
if DEBUG and "10.0.2.2" not in ALLOWED_HOSTS:
    ALLOWED_HOSTS.append("10.0.2.2")

DB_SCHEMA = os.environ.get("PI4_DB_SCHEMA", "pi4")
if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", DB_SCHEMA):
    raise ValueError("PI4_DB_SCHEMA must be a simple PostgreSQL schema identifier.")

INSTALLED_APPS = [
    "rest_framework",
    "apps.core.apps.CoreConfig",
    "apps.accounts.apps.AccountsConfig",
    "apps.clinics.apps.ClinicsConfig",
    "apps.catalog.apps.CatalogConfig",
    "apps.orders.apps.OrdersConfig",
    "apps.collaborators.apps.CollaboratorsConfig",
    "apps.doctors.apps.DoctorsConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "django.middleware.common.CommonMiddleware",
    "config.guards.ApiGuards",
    "django.middleware.csrf.CsrfViewMiddleware",
]
CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get(
        "DJANGO_CSRF_TRUSTED_ORIGINS",
        "http://localhost:5173,http://127.0.0.1:5173",
    ).split(",")
    if origin.strip()
]
ROOT_URLCONF = "config.urls"
TEMPLATES = []
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

PI4_DB_TARGET = os.environ.get("PI4_DB_TARGET", "local")
if os.environ.get("RENDER") and PI4_DB_TARGET != "staging":
    raise ImproperlyConfigured("Render reservado a staging. Defina PI4_DB_TARGET=staging.")
PI4_NEON_BRANCH_ID = os.environ.get("PI4_NEON_BRANCH_ID", "")
PI4_OPERATIONAL_WORKFLOW_ENABLED = workflow_allowed(os.environ, PI4_DB_TARGET)
PI4_ODONTOGRAM_WRITES_ENABLED = os.environ.get("PI4_ODONTOGRAM_WRITES_ENABLED", "false").lower() == "true"
PI4_PRIVATE_DOCUMENT_ROOT = Path(
    os.environ.get("PI4_PRIVATE_DOCUMENT_ROOT", str(BASE_DIR / ".private-documents"))
)
PI4_STORAGE = os.environ.get("PI4_STORAGE", "local")
PI4_SITE_ROOT = Path(os.environ.get("PI4_SITE_ROOT", str(BASE_DIR / ".site-media")))
PI4_R2_ENDPOINT = os.environ.get("PI4_R2_ENDPOINT", "")
PI4_R2 = {
    area: {key: os.environ.get(f"PI4_R2_{area.upper()}_{key.upper()}", "")
           for key in ("bucket", "key", "secret")}
    for area in ("private", "site")
}
PI4_ORPHAN_DAYS = int(os.environ.get("PI4_ORPHAN_DAYS", "0"))
PI4_ADMIN_AUDIT_ENABLED = (
    PI4_DB_TARGET in {"neon", "staging"} or os.environ.get("PI4_ADMIN_AUDIT_ENABLED") == "true"
)
PI4_ABD_ADMIN_USERS_VIEW = (
    PI4_DB_TARGET == "local" and os.environ.get("PI4_ABD_ADMIN_USERS_VIEW") == "true"
)
DATABASES = {"default": database_for_target(os.environ, PI4_DB_TARGET, DB_SCHEMA)}
TEST_RUNNER = "config.test_runner.IsolatedTestRunner"

LANGUAGE_CODE = "pt-pt"
TIME_ZONE = "Europe/Lisbon"
USE_I18N = True
USE_TZ = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": [],
    "UNAUTHENTICATED_USER": None,
}

PI4_ACCESS_LOG_ENABLED = os.environ.get("PI4_ACCESS_LOG_ENABLED") == "true"

PI4_LOGIN_LIMIT = 0 if PI4_DB_TARGET == "test" else 10
if PI4_DB_TARGET == "staging":
    if DEBUG or PI4_ODONTOGRAM_WRITES_ENABLED:
        raise ImproperlyConfigured("Staging exige DJANGO_DEBUG=false e PI4_ODONTOGRAM_WRITES_ENABLED=false.")
    if len(SECRET_KEY) < 50 or len(set(SECRET_KEY)) < 12 or SECRET_KEY.startswith("django-insecure-"):
        raise ImproperlyConfigured("Defina DJANGO_SECRET_KEY com um segredo forte e exclusivo de staging.")
    if not os.environ.get("DJANGO_ALLOWED_HOSTS") or not ALLOWED_HOSTS or any(
        not re.fullmatch(r"[a-z0-9][a-z0-9.-]*\.[a-z]{2,}", h) for h in ALLOWED_HOSTS
    ):
        raise ImproperlyConfigured("DJANGO_ALLOWED_HOSTS exige nomes de domínio explícitos, sem esquema.")
    if not CSRF_TRUSTED_ORIGINS or any(
        not re.fullmatch(r"https://[a-z0-9][a-z0-9.-]*\.[a-z]{2,}", origin) for origin in CSRF_TRUSTED_ORIGINS
    ):
        raise ImproperlyConfigured("DJANGO_CSRF_TRUSTED_ORIGINS exige origens HTTPS explícitas, sem caminho.")
    if PI4_STORAGE != "r2":
        raise ImproperlyConfigured("Staging exige PI4_STORAGE=r2.")
    PI4_ACCESS_LOG_ENABLED = True
    # Render terminates TLS. Only the trusted proxy may supply this header.
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = True
    SECURE_HSTS_SECONDS = 3600
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = True
    CSRF_COOKIE_HTTPONLY = True
    SECURE_REFERRER_POLICY = "same-origin"
    # No Django request logs, tracebacks, query strings or unredacted SQL on the platform.
    LOGGING = {
        "version": 1, "disable_existing_loggers": False,
        "handlers": {"discard": {"class": "logging.NullHandler"}},
        "loggers": {name: {"handlers": ["discard"], "propagate": False}
                    for name in ("django", "django.server", "django.request", "django.security", "botocore")},
    }

# Recovery links never use request headers or an arbitrary return URL.
PI4_RECOVERY_ORIGIN = "https://catarinadomingoslab.vercel.app"
PI4_RECOVERY_ENABLED = PI4_DB_TARGET == "staging" and os.environ.get("PI4_RECOVERY_ENABLED") == "true"
if PI4_RECOVERY_ENABLED:
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    EMAIL_HOST = os.environ.get("PI4_SMTP_HOST")
    EMAIL_HOST_USER = os.environ.get("PI4_SMTP_USER")
    EMAIL_HOST_PASSWORD = os.environ.get("PI4_SMTP_PASSWORD")
    DEFAULT_FROM_EMAIL = os.environ.get("PI4_SMTP_FROM")
    EMAIL_PORT = int(os.environ.get("PI4_SMTP_PORT", "587"))
    EMAIL_TIMEOUT = 10
    EMAIL_USE_TLS = True
    if not all((EMAIL_HOST, EMAIL_HOST_USER, EMAIL_HOST_PASSWORD, DEFAULT_FROM_EMAIL)):
        raise ImproperlyConfigured("Configuração SMTP incompleta.")
