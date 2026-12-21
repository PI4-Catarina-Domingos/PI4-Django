import uuid
from unittest.mock import patch

from django.db import connection
from django.http import JsonResponse
from django.test import Client, TransactionTestCase
from django.utils import timezone

from apps.accounts.auth_service import create_session, hash_legacy_password
from apps.accounts.models import AuthSession, ClinicMembership, PI4User, UserRole
from apps.catalog.models import WorkType
from apps.clinics.models import Clinic
from apps.core.admin_audit import AdminAuditEvent
from apps.doctors.models import Doctor, DoctorClinic
from apps.orders.models import Order, Work


class ClinicsApiTests(TransactionTestCase):
    reset_sequences = False
    models = (
        Clinic,
        Doctor,
        DoctorClinic,
        PI4User,
        UserRole,
        ClinicMembership,
        AuthSession,
        WorkType,
        Order,
        Work,
        AdminAuditEvent,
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

        self.clinic_a = Clinic.objects.create(id=uuid.uuid4(), name="Clínica Norte")
        self.clinic_b = Clinic.objects.create(id=uuid.uuid4(), name="Clínica Sul")

        self.admin_user = PI4User.objects.create(
            id=uuid.uuid4(),
            email="admin.clinics@example.test",
            display_name="Admin Clínicas",
            password_hash=hash_legacy_password("Synthetic!Password2026"),
            active=True,
            created_at=timezone.now(),
        )
        UserRole.objects.create(user=self.admin_user, role_code="ADMIN")
        _, admin_token = create_session(self.admin_user, mobile=False)
        self.client.cookies["pi4_session"] = admin_token

        self.clinic_user = PI4User.objects.create(
            id=uuid.uuid4(),
            email="user.clinica@example.test",
            display_name="Utilizador Clínica Norte",
            password_hash=hash_legacy_password("Synthetic!Password2026"),
            active=True,
            created_at=timezone.now(),
        )
        UserRole.objects.create(user=self.clinic_user, role_code="CLINIC")
        ClinicMembership.objects.create(user=self.clinic_user, clinic=self.clinic_a)
        _, self.clinic_token = create_session(self.clinic_user, mobile=False)

    def _get_csrf_token(self, client):
        csrf_res = client.get("/api/v1/auth/csrf")
        cookie = csrf_res.cookies.get("csrftoken") or client.cookies.get("csrftoken")
        return cookie.value if cookie else ""

    def test_admin_can_list_create_and_update_clinic(self):
        res_list = self.client.get("/api/v1/clinics")
        self.assertEqual(res_list.status_code, 200)
        self.assertEqual(len(res_list.json()["data"]), 2)

        csrf_token = self._get_csrf_token(self.client)

        res_create = self.client.post(
            "/api/v1/clinics",
            data='{"name":"Clínica Central"}',
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(res_create.status_code, 201)
        created = res_create.json()["data"]
        self.assertEqual(created["name"], "Clínica Central")

        res_patch = self.client.patch(
            f"/api/v1/clinics/{created['id']}",
            data='{"name":"Clínica Central Atualizada"}',
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(res_patch.status_code, 200)
        self.assertEqual(res_patch.json()["data"]["name"], "Clínica Central Atualizada")

    def test_clinic_user_is_scoped_to_own_clinic_and_orders(self):
        wt = WorkType.objects.create(id=uuid.uuid4(), name="Prótese Fixa", active=True)
        order_a = Order.objects.create(
            id=uuid.uuid4(),
            clinic=self.clinic_a,
            doctor_name="Dra. Sofia",
            patient_name="Paciente A",
            created_at=timezone.now(),
        )
        Work.objects.create(
            id=uuid.uuid4(),
            order=order_a,
            position=1,
            work_type=wt,
            type_name_snapshot="Prótese Fixa",
        )
        Order.objects.create(
            id=uuid.uuid4(),
            clinic=self.clinic_b,
            doctor_name="Dr. Rui",
            patient_name="Paciente B",
            created_at=timezone.now(),
        )

        clinic_client = Client(enforce_csrf_checks=True)
        clinic_client.cookies["pi4_session"] = self.clinic_token

        own_detail = clinic_client.get(f"/api/v1/clinics/{self.clinic_a.id}")
        self.assertEqual(own_detail.status_code, 200)
        self.assertEqual(own_detail.json()["data"]["name"], "Clínica Norte")

        other_detail = clinic_client.get(f"/api/v1/clinics/{self.clinic_b.id}")
        self.assertEqual(other_detail.status_code, 403)

        own_orders = clinic_client.get(f"/api/v1/clinics/{self.clinic_a.id}/orders")
        self.assertEqual(own_orders.status_code, 200)
        orders_data = own_orders.json()["data"]
        self.assertEqual(len(orders_data), 1)
        self.assertEqual(orders_data[0]["workCount"], 1)

        reports = clinic_client.get("/api/v1/clinics/reports")
        self.assertEqual(reports.status_code, 200)
        summary = reports.json()["data"]["summary"]
        self.assertEqual(len(summary), 1)
        self.assertEqual(summary[0]["clinicId"], str(self.clinic_a.id))
        self.assertEqual(summary[0]["totalOrders"], 1)
        self.assertEqual(summary[0]["totalWorks"], 1)

    def test_clinic_report_counts_active_doctor_associations(self):
        for name, doctor_active, association_active in (
            ("Associado", True, True),
            ("Associação inativa", True, False),
            ("Médico inativo", False, True),
        ):
            doctor = Doctor.objects.create(
                id=uuid.uuid4(),
                name=name,
                email=f"{uuid.uuid4()}@example.test",
                phone="210000000",
                license_number=f"LICENSE-{uuid.uuid4()}",
                specialty="Teste",
                active=doctor_active,
                created_at=timezone.now(),
            )
            DoctorClinic.objects.create(
                id=uuid.uuid4(),
                doctor=doctor,
                clinic=self.clinic_a,
                active=association_active,
                created_at=timezone.now(),
            )

        response = self.client.get(
            f"/api/v1/clinics/reports?clinicId={self.clinic_a.id}"
        )
        self.assertEqual(response.status_code, 200)
        summary = response.json()["data"]["summary"][0]
        self.assertEqual(summary["totalOrders"], 0)
        self.assertEqual(summary["distinctDoctors"], 1)

    def test_clinic_report_rejects_reversed_date_range(self):
        response = self.client.get(
            "/api/v1/clinics/reports?from=2026-02-01&to=2026-01-01"
        )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "validation_error")

    @patch("api.v1.clinics.directory.clinic")
    @patch("api.v1.clinics.directory.reports")
    @patch("api.v1.clinics.directory.clinics")
    @patch("api.v1.clinics.installed", return_value=True)
    def test_db05_clinic_routes_keep_existing_handlers(
        self, installed, clinics_handler, reports_handler, clinic_handler
    ):
        clinics_handler.return_value = JsonResponse({"data": []})
        reports_handler.return_value = JsonResponse({"data": {}})
        clinic_handler.return_value = JsonResponse({"data": {}})
        clinic_id = uuid.uuid4()

        self.assertEqual(self.client.get("/api/v1/clinics").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/clinics/reports").status_code, 200)
        self.assertEqual(self.client.get(f"/api/v1/clinics/{clinic_id}").status_code, 200)

        clinics_handler.assert_called_once()
        reports_handler.assert_called_once()
        clinic_handler.assert_called_once()
        self.assertEqual(clinic_handler.call_args.kwargs, {"pk": clinic_id})