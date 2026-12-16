"""DB-05 projections, separate from models used on the 005 schema."""
from django.db import models


class ClinicProfile(models.Model):
    id = models.UUIDField(primary_key=True)
    name = models.TextField()
    nif = models.TextField(null=True)
    phone = models.TextField(null=True)
    email = models.TextField(null=True)
    address = models.TextField(null=True)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(db_default=models.functions.Now())

    class Meta:
        managed = False
        db_table = "clinics"


class OrderSummary(models.Model):
    id = models.UUIDField(primary_key=True)
    clinic_id = models.UUIDField(null=True)
    clinic_name = models.TextField(null=True)
    doctor_name = models.TextField()
    patient_name = models.TextField()
    status = models.TextField()
    work_count = models.IntegerField()
    created_at = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "v_orders_summary"


class WorkSummary(models.Model):
    id = models.UUIDField(primary_key=True)
    order_id = models.UUIDField()
    position = models.IntegerField()
    work_type_id = models.UUIDField()
    type_name_snapshot = models.TextField()
    stage_count = models.IntegerField()

    class Meta:
        managed = False
        db_table = "v_works_summary"


class AuditEntry(models.Model):
    id = models.UUIDField(primary_key=True)
    actor_user_id = models.UUIDField()
    entity_type = models.TextField()
    entity_id = models.UUIDField()
    operation = models.TextField()
    changed_fields = models.JSONField()
    occurred_at = models.DateTimeField()
    outcome = models.TextField()

    class Meta:
        managed = False
        db_table = "admin_audit_events"


class Patient(models.Model):
    id = models.UUIDField(primary_key=True)
    clinic_id = models.UUIDField()
    name = models.TextField()
    active = models.BooleanField()
    revision = models.BigIntegerField()
    created_at = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "patients"


class OrderPatient(models.Model):
    """Optional columns must not be loaded by the DB-05 order model."""
    id = models.UUIDField(primary_key=True)
    patient_id = models.UUIDField(null=True)

    class Meta:
        managed = False
        db_table = "orders"


class ProductionEligibility(models.Model):
    user_id = models.UUIDField(primary_key=True)
    active = models.BooleanField()

    class Meta:
        managed = False
        db_table = "production_eligibilities"
