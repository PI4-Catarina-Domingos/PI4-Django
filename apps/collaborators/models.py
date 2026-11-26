from django.db import models


class CollaboratorPermission(models.Model):
    user = models.OneToOneField(
        "accounts.PI4User",
        on_delete=models.DO_NOTHING,
        primary_key=True,
        db_column="user_id",
        related_name="collaborator_permissions",
    )
    can_create_orders = models.BooleanField()
    can_create_works = models.BooleanField()

    class Meta:
        managed = False
        db_table = "collaborator_permissions"
        app_label = "collaborators"