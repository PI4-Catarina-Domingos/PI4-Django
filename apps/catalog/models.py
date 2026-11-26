from django.db import models


class WorkType(models.Model):
    id = models.UUIDField(primary_key=True)
    name = models.TextField()
    active = models.BooleanField()

    class Meta:
        managed = False
        db_table = "work_types"
        app_label = "catalog"


class WorkTypeStage(models.Model):
    id = models.UUIDField(primary_key=True)
    work_type = models.ForeignKey(
        WorkType,
        on_delete=models.DO_NOTHING,
        db_column="work_type_id",
        related_name="stages",
    )
    position = models.IntegerField()
    name = models.TextField()

    class Meta:
        managed = False
        db_table = "work_type_stages"
        app_label = "catalog"
        constraints = [
            models.UniqueConstraint(
                fields=["work_type", "position"],
                name="work_type_stages_work_type_id_position_key",
            ),
        ]