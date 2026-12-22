from django.conf import settings
from django.db import DatabaseError, connection
from django.http import JsonResponse
from django.views.decorators.http import require_safe


@require_safe
def health(request):
    try:
        with connection.cursor() as cursor:
            if settings.PI4_DB_TARGET in {"neon", "staging"}:
                # O guard da ligação já valida a base, branch, schema e role.
                cursor.execute("SELECT 1")
                cursor.fetchone()
            else:
                cursor.execute(
                    "SELECT current_database(), current_schema(), "
                    "current_setting('neon.branch_id', true)"
                )
                database_name, schema_name, _ = cursor.fetchone()
    except DatabaseError:
        return JsonResponse(
            {"status": "unavailable", "database": "down"},
            status=503,
        )

    if settings.PI4_DB_TARGET in {"neon", "staging"}:
        environment = "neon-staging" if settings.PI4_DB_TARGET == "staging" else "neon-development"
    elif settings.PI4_DB_TARGET == "local":
        environment = "postgresql-local"
        if database_name != settings.DATABASES["default"]["NAME"] or schema_name != settings.DB_SCHEMA:
            return JsonResponse(
                {"status": "unavailable", "database": "down", "environment": "unknown"},
                status=503,
            )
    else:
        environment = "isolated-test"

    return JsonResponse(
        {"status": "ok", "database": "up", "environment": environment}
    )
