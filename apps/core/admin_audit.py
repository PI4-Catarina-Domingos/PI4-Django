import logging
import re
import uuid

from django.conf import settings
from django.db import DatabaseError, models, transaction


logger = logging.getLogger(__name__)


class AdminAuditUnavailable(Exception):
    pass


class AdminAuditEvent(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    actor_user_id = models.UUIDField()
    entity_type = models.TextField()
    entity_id = models.UUIDField()
    operation = models.TextField()
    changed_fields = models.JSONField()

    class Meta:
        managed = False
        app_label = "core"
        db_table = "admin_audit_events"


def record_admin_event(actor_id, entity_type, entity_id, operation, fields=()):
    if not settings.PI4_ADMIN_AUDIT_ENABLED:
        return
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("Os eventos administrativos exigem uma transação.")
    try:
        # A base atribui occurred_at e outcome. O runtime não pode inseri-los.
        AdminAuditEvent.objects.create(
            actor_user_id=actor_id,
            entity_type=entity_type,
            entity_id=entity_id,
            operation=operation,
            changed_fields=sorted(set(fields)),
        )
    except DatabaseError as exc:
        # Never log SQL, bound values or PostgreSQL's failing row detail.
        state = getattr(exc.__cause__, "sqlstate", None)
        logger.error(
            "Falha na persistência da auditoria administrativa (SQLSTATE %s)",
            state if isinstance(state, str) and re.fullmatch(r"[0-9A-Z]{5}", state) else "unknown",
            extra={"operation": operation},
        )
        raise AdminAuditUnavailable from None
