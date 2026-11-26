from django.db import models


class Order(models.Model):
    id = models.UUIDField(primary_key=True)
    clinic = models.ForeignKey(
        "clinics.Clinic",
        on_delete=models.DO_NOTHING,
        db_column="clinic_id",
        related_name="orders",
        null=True,
        blank=True,
    )
    doctor_name = models.TextField()
    patient_name = models.TextField()
    created_at = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "orders"
        app_label = "orders"
        indexes = [
            models.Index(
                fields=["clinic", "-created_at", "-id"],
                name="orders_clinic_created_id",
            ),
            models.Index(
                fields=["-created_at", "-id"],
                name="orders_created_id",
            ),
        ]


class Work(models.Model):
    id = models.UUIDField(primary_key=True)
    order = models.ForeignKey(
        Order,
        on_delete=models.DO_NOTHING,
        db_column="order_id",
        related_name="works",
    )
    position = models.IntegerField()
    work_type = models.ForeignKey(
        "catalog.WorkType",
        on_delete=models.DO_NOTHING,
        db_column="work_type_id",
        related_name="works",
    )
    type_name_snapshot = models.TextField()

    class Meta:
        managed = False
        db_table = "works"
        app_label = "orders"
        constraints = [
            models.UniqueConstraint(
                fields=["order", "position"],
                name="works_order_id_position_key",
            ),
        ]


class WorkStage(models.Model):
    id = models.UUIDField(primary_key=True)
    work = models.ForeignKey(
        Work,
        on_delete=models.DO_NOTHING,
        db_column="work_id",
        related_name="stages",
    )
    position = models.IntegerField()
    name_snapshot = models.TextField()

    class Meta:
        managed = False
        db_table = "work_stages"
        app_label = "orders"
        constraints = [
            models.UniqueConstraint(
                fields=["work", "position"],
                name="work_stages_work_id_position_key",
            ),
        ]