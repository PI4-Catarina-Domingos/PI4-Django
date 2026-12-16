import os
import re
from pathlib import Path

from dotenv import load_dotenv

from .database import database_for_target

BASE_DIR = Path(__file__).resolve().parent.parent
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
    "django.middleware.common.CommonMiddleware",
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
PI4_NEON_BRANCH_ID = os.environ.get("PI4_NEON_BRANCH_ID", "")
PI4_OPERATIONAL_WORKFLOW_ENABLED = (
    PI4_DB_TARGET == "local"
    and os.environ.get("PI4_DB_NAME") in {"pi4_operational_test", "pi4_core_test"}
    and os.environ.get("PI4_OPERATIONAL_WORKFLOW_ENABLED") == "true"
)
PI4_PRIVATE_DOCUMENT_ROOT = Path(
    os.environ.get("PI4_PRIVATE_DOCUMENT_ROOT", str(BASE_DIR / ".private-documents"))
)
PI4_ADMIN_AUDIT_ENABLED = (
    PI4_DB_TARGET == "neon" or os.environ.get("PI4_ADMIN_AUDIT_ENABLED") == "true"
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
