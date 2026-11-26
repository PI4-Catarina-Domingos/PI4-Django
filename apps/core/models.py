from django.db import models


class SchemaMigration(models.Model):
    name = models.TextField(primary_key=True)
    sha256 = models.TextField()
    applied_at = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "schema_migrations"
        app_label = "core"