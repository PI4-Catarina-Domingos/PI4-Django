from django.apps import AppConfig
from django.conf import settings
from django.db.backends.signals import connection_created

from config.database import check_neon_connection
from .storage import validate_store


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.core"
    label = "core"

    def ready(self):
        validate_store()
        if settings.PI4_DB_TARGET in {"neon", "staging"}:
            connection_created.connect(
                check_neon_connection, dispatch_uid="pi4.check_neon_connection"
            )
