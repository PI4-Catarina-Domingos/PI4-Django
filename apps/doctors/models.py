
import uuid

from django.db import models
from django.utils import timezone


class Doctor(models.Model):
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    name = models.TextField()
    email = models.TextField()
    phone = models.TextField()
    license_number = models.TextField()
    specialty = models.TextField()
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        managed = False
        db_table = "doctors"
        app_label = "doctors"

    def __str__(self):
        return self.name


class DoctorClinic(models.Model):
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    doctor = models.ForeignKey(
        Doctor,
        on_delete=models.DO_NOTHING,
        db_column="doctor_id",
        related_name="clinic_associations",
    )
    clinic = models.ForeignKey(
        "clinics.Clinic",
        on_delete=models.DO_NOTHING,
        db_column="clinic_id",
        related_name="doctor_associations",
    )
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        managed = False
        db_table = "doctor_clinics"
        app_label = "doctors"
        constraints = [
            models.UniqueConstraint(
                fields=["doctor", "clinic"],
                name="doctor_clinics_doctor_clinic_key",
            ),
        ]

    def __str__(self):
        return f"{self.doctor} - {self.clinic}"
