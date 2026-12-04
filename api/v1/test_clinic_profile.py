import uuid

from django.db import connection
from django.test import Client, TransactionTestCase
from django.utils import timezone

from apps.accounts.auth_service import create_session, hash_legacy_password
from apps.accounts.models import AuthSession, ClinicMembership, PI4User, UserRole
from apps.clinics.models import Clinic
from apps.doctors.models import Doctor, DoctorClinic
from apps.orders.models import Order


class ClinicProfileApiTests(TransactionTestCase):
    reset_sequences = False
    models = (
        Clinic,
        PI4User,
        UserRole,
        ClinicMembership,
        AuthSession,
        Doctor,
        DoctorClinic,
        Order,
    )

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with connection.schema_editor() as editor:
            for model in cls.models:
                editor.create_model(model)

    @classmethod
    def tearDownClass(cls):
        with connection.schema_editor() as editor:
            for model in reversed(cls.models):
                editor.delete_model(model)
        super().tearDownClass()

    def setUp(self):
        for model in reversed(self.models):
            model.objects.all().delete()
        self.client = Client(enforce_csrf_checks=True)
        self.clinic = Clinic.objects.create(id=uuid.uuid4(), name="Clínica Perfil")
        self.other_clinic = Clinic.objects.create(id=uuid.uuid4(), name="Outra Clínica")
        self.user = PI4User.objects.create(
            id=uuid.uuid4(),
            email="clinic.profile@example.test",
            display_name="Clínica Perfil",
            password_hash=hash_legacy_password("Synthetic!Password2026"),
            active=True,
            created_at=timezone.now(),
        )
        UserRole.objects.create(user=self.user, role_code="CLINIC")
        ClinicMembership.objects.create(user=self.user, clinic=self.clinic)
        _, self.token = create_session(self.user, mobile=True)
        self.auth = {"HTTP_AUTHORIZATION": f"Bearer {self.token}"}

    def create_doctor(self, name, *, clinic=None):
        doctor = Doctor.objects.create(
            id=uuid.uuid4(),
            name=name,
            email=f"{name.lower().replace(' ', '.')}@example.test",
            phone="+351210000000",
            license_number=f"LICENSE-{name}",
            specialty="Ortodontia",
            active=True,
            created_at=timezone.now(),
        )
        DoctorClinic.objects.create(
            id=uuid.uuid4(),
            doctor=doctor,
            clinic=clinic or self.clinic,
            active=True,
            created_at=timezone.now(),
        )
        return doctor

    def test_clinic_lists_and_searches_only_associated_doctors(self):
        associated = self.create_doctor("Dra. Ana")
        self.create_doctor("Dr. Externo", clinic=self.other_clinic)

        response = self.client.get(
            "/api/v1/mobile/clinic/doctors?q=Ana",
            **self.auth,
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()["data"]
        self.assertEqual(payload["totals"]["all"], 1)
        self.assertEqual(payload["doctors"][0]["id"], str(associated.id))

    def test_clinic_cannot_read_doctor_from_another_clinic(self):
        doctor = self.create_doctor("Dr. Externo", clinic=self.other_clinic)
        response = self.client.get(
            f"/api/v1/mobile/clinic/doctors/{doctor.id}",
            **self.auth,
        )
        self.assertEqual(response.status_code, 404)

    def test_clinic_routes_reject_missing_or_non_clinic_bearer(self):
        missing = self.client.get("/api/v1/mobile/clinic/doctors")
        self.assertEqual(missing.status_code, 401)

        collaborator = PI4User.objects.create(
            id=uuid.uuid4(),
            email="collaborator.profile@example.test",
            display_name="Colaborador",
            password_hash=hash_legacy_password("Synthetic!Password2026"),
            active=True,
            created_at=timezone.now(),
        )
        UserRole.objects.create(user=collaborator, role_code="COLLABORATOR")
        _, collaborator_token = create_session(collaborator, mobile=True)
        denied = self.client.get(
            "/api/v1/mobile/clinic/doctors",
            HTTP_AUTHORIZATION=f"Bearer {collaborator_token}",
        )
        self.assertEqual(denied.status_code, 403)

    def test_patients_are_derived_from_orders_without_demo_data(self):
        now = timezone.now()
        Order.objects.create(
            id=uuid.uuid4(),
            clinic=self.clinic,
            doctor_name="Dra. Ana",
            patient_name="Paciente Real",
            created_at=now,
        )
        Order.objects.create(
            id=uuid.uuid4(),
            clinic=self.clinic,
            doctor_name="Dra. Ana",
            patient_name="Paciente Real",
            created_at=now,
        )
        Order.objects.create(
            id=uuid.uuid4(),
            clinic=self.other_clinic,
            doctor_name="Dr. Externo",
            patient_name="Paciente Outro",
            created_at=now,
        )

        response = self.client.get(
            "/api/v1/mobile/clinic/patients",
            **self.auth,
        )
        self.assertEqual(response.status_code, 200)
        patients = response.json()["data"]["patients"]
        self.assertEqual(len(patients), 1)
        self.assertEqual(patients[0]["name"], "Paciente Real")
        self.assertEqual(patients[0]["orderCount"], 2)

        detail = self.client.get(
            f"/api/v1/mobile/clinic/patients/{patients[0]['id']}",
            **self.auth,
        )
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["data"]["patient"]["orderCount"], 2)

    def test_odontogram_reports_schema_not_configured(self):
        response = self.client.get(
            "/api/v1/mobile/clinic/odontogram",
            **self.auth,
        )
        self.assertEqual(response.status_code, 501)
        self.assertEqual(response.json()["error"]["code"], "NOT_CONFIGURED")
