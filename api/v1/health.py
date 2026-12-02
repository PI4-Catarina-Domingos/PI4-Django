from django.conf import settings
from django.db import DatabaseError, connection
from django.http import JsonResponse
from django.views.decorators.http import require_safe


@require_safe
def health(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT current_database(), current_schema(), "
                "current_setting('neon.branch_id', true)"
            )
            database_name, schema_name, branch_id = cursor.fetchone()
    except DatabaseError:
        return JsonResponse(
            {"status": "unavailable", "database": "down"},
            status=503,
        )

    if settings.PI4_DB_TARGET == "neon":
        environment = "neon-development"
        expected = ("neondb", settings.DB_SCHEMA, settings.PI4_NEON_BRANCH_ID)
        if (database_name, schema_name, branch_id) != expected:
            return JsonResponse(
                {"status": "unavailable", "database": "down", "environment": "unknown"},
                status=503,
            )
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
