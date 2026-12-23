from uuid import uuid4

from django.conf import settings
from django.db import connection


def record_read(actor, resource, pk=None):
    """Call only after scope checks. Mandatory on staging with schema 015."""
    if settings.PI4_ACCESS_LOG_ENABLED:
        with connection.cursor() as cursor:
            cursor.execute("""INSERT INTO pi4.access_events(id,actor_id,resource,resource_id)
                              VALUES (%s,%s,%s,%s)""", [uuid4(), actor.id, resource, pk])
