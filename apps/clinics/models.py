from django.db import models


class Clinic(models.Model):
    id = models.UUIDField(primary_key=True)
    name = models.TextField()

    class Meta:
        managed = False
        db_table = "clinics"
        app_label = "clinics"