import datetime
import uuid
from unittest.mock import patch

from django.db import connection
from django.test import Client, SimpleTestCase, TransactionTestCase
from django.utils import timezone

from apps.accounts.auth_service import create_session, hash_legacy_password
from apps.accounts.models import AuthSession, ClinicMembership, PI4User, UserRole
from apps.clinics.models import Clinic
from apps.collaborators.models import CollaboratorPermission

from .auth import COOKIE_NAME
from .core_http import Problem
from .odontogram import _parse_teeth_payload
from .operations import _clean_patient_details


class PatientDetailsValidationTests(SimpleTestCase):
    def test_valid_patient_details_and_normalizations(self):
        cleaned = _clean_patient_details({
            "gender": " Feminino ",
            "age": 34,
            "birthDate": "1992-05-14",
            "phone": " +351 912345678 ",
            "email": " Maria.Silva@Example.Test ",
            "nif": " 123456789 ",
            "notes": " Sensibilidade oclusal ",
        })
        self.assertEqual(cleaned["gender"], "Feminino")
        self.assertEqual(cleaned["age"], 34)
        self.assertEqual(cleaned["birth_date"], datetime.date(1992, 5, 14))
        self.assertEqual(cleaned["phone"], "+351 912345678")
        self.assertEqual(cleaned["email"], "maria.silva@example.test")
        self.assertEqual(cleaned["nif"], "123456789")
        self.assertEqual(cleaned["notes"], "Sensibilidade oclusal")

    def test_empty_strings_and_none_clear_optional_fields(self):
        cleaned = _clean_patient_details({
            "gender": "",
            "age": None,
            "birthDate": "   ",
            "phone": None,
            "email": "",
            "nif": "",
            "notes": "  ",
        })
        self.assertEqual(
            cleaned,
            {
                "gender": None,
                "age": None,
                "birth_date": None,
                "phone": None,
                "email": None,
                "nif": None,
                "notes": None,
            },
        )

    def test_rejects_invalid_gender_age_future_birthdate_email_and_nif(self):
        tomorrow = (datetime.date.today() + datetime.timedelta(days=1)).isoformat()
        invalid_cases = [
            {"gender": "Desconhecido"},
            {"age": -1},
            {"age": 131},
            {"age": True},
            {"birthDate": "14-05-1992"},
            {"birthDate": tomorrow},
            {"email": "email-invalido"},
            {"nif": "12345678"},
            {"nif": "12345678A"},
        ]
        for payload in invalid_cases:
            with self.subTest(payload=payload):
                with self.assertRaises(Problem) as exc:
                    _clean_patient_details(payload)
                self.assertEqual(exc.exception.status, 422)


class OdontogramPayloadValidationTests(SimpleTestCase):
    @patch("api.v1.odontogram._valid_fdi_codes", return_value={11, 21, 46, 55})
    def test_parses_mixed_dentitions_and_statuses(self, _mock_codes):
        parsed = _parse_teeth_payload(
            {
                "teeth": [
                    11,
                    {"fdiCode": 55, "status": "PLANNED", "notes": " Dente decíduo "},
                ]
            },
            allow_status=True,
        )
        self.assertEqual(
            parsed,
            [
                {"fdiCode": 11, "status": "INTERVENED", "notes": None},
                {"fdiCode": 55, "status": "PLANNED", "notes": "Dente decíduo"},
            ],
        )

    @patch("api.v1.odontogram._valid_fdi_codes", return_value={11, 21})
    def test_rejects_duplicate_invalid_code_or_unexpected_status(self, _mock_codes):
        for bad, allow_status in [
            ({"teeth": [11, 11]}, True),
            ({"teeth": [99]}, True),
            ({"teeth": [{"fdiCode": 11, "status": "UNKNOWN"}]}, True),
            ({"teeth": [{"fdiCode": 11, "status": "PLANNED"}]}, False),
        ]:
            with self.subTest(bad=bad, allow_status=allow_status):
                with self.assertRaises(Problem) as exc:
                    _parse_teeth_payload(bad, allow_status=allow_status)
                self.assertEqual(exc.exception.status, 422)


class OdontogramEndpointsAccessTests(TransactionTestCase):
    reset_sequences = False
    models = (
        Clinic,
        PI4User,
        UserRole,
        ClinicMembership,
        CollaboratorPermission,
        AuthSession,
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
        self.clinic = Clinic.objects.create(id=uuid.uuid4(), name="Clínica Teste")

        self.admin = self._user("ADMIN", "admin.odonto@example.test")
        _, admin_cookie = create_session(self.admin, mobile=False)
        self.client_admin = Client()
        self.client_admin.cookies[COOKIE_NAME] = admin_cookie

        self.clinic_user = self._user("CLINIC", "clinic.odonto@example.test", clinic=self.clinic)
        _, clinic_token = create_session(self.clinic_user, mobile=True)
        self.clinic_auth = {"HTTP_AUTHORIZATION": f"Bearer {clinic_token}"}

        self.collab = self._user("COLLABORATOR", "collab.odonto@example.test")
        _, collab_token = create_session(self.collab, mobile=True)
        self.collab_auth = {"HTTP_AUTHORIZATION": f"Bearer {collab_token}"}

    def _user(self, role, email, clinic=None):
        user = PI4User.objects.create(
            id=uuid.uuid4(),
            email=email,
            display_name=role,
            password_hash=hash_legacy_password("Synthetic!Odonto2026"),
            active=True,
            created_at=timezone.now(),
        )
        UserRole.objects.create(user=user, role_code=role)
        if clinic is not None:
            ClinicMembership.objects.create(user=user, clinic=clinic)
        return user

    @patch("api.v1.core_http.installed", return_value=True)
    def test_capabilities_requires_auth_and_reports_flags(self, _mock_installed):
        anon = self.client.get("/api/v1/odontogram/capabilities")
        self.assertEqual(anon.status_code, 401)

        for res in (
            self.client_admin.get("/api/v1/odontogram/capabilities"),
            self.client.get("/api/v1/odontogram/capabilities", **self.collab_auth),
        ):
            self.assertEqual(res.status_code, 200)
            self.assertEqual(
                set(res.json()["data"]),
                {"patientRecords", "patientDetails", "odontogram", "odontogramWritesEnabled"},
            )
            self.assertIs(res.json()["data"]["odontogramWritesEnabled"], False)

    @patch("api.v1.core_http.installed", return_value=True)
    def test_role_permissions_and_pre_014_503_guards(self, _mock_installed):
        patient_id = uuid.uuid4()
        work_id = uuid.uuid4()

        collab_patient = self.client.get(
            f"/api/v1/patient-records/{patient_id}/odontogram",
            **self.collab_auth,
        )
        self.assertEqual(collab_patient.status_code, 403)

        collab_work_put = self.client.put(
            f"/api/v1/works/{work_id}/odontogram",
            data='{"teeth": [11]}',
            content_type="application/json",
            **self.collab_auth,
        )
        self.assertEqual(collab_work_put.status_code, 403)

        admin_get = self.client_admin.get(
            f"/api/v1/patient-records/{patient_id}/odontogram"
        )
        self.assertEqual(admin_get.status_code, 503)

        admin_work = self.client_admin.get(
            f"/api/v1/works/{work_id}/odontogram"
        )
        self.assertEqual(admin_work.status_code, 503)

    def test_clinic_odontogram_returns_501_when_not_configured(self):
        res = self.client.get("/api/v1/mobile/clinic/odontogram", **self.clinic_auth)
        self.assertEqual(res.status_code, 501)
        self.assertEqual(res.json()["error"]["code"], "NOT_CONFIGURED")

    @patch("api.v1.odontogram.odontogram_ready", return_value=True)
    def test_clinic_odontogram_rejects_invalid_query_uuids_when_enabled(self, _mock_ready):
        res_patient = self.client.get(
            "/api/v1/mobile/clinic/odontogram?patientId=not-a-uuid",
            **self.clinic_auth,
        )
        self.assertEqual(res_patient.status_code, 422)

        res_work = self.client.get(
            "/api/v1/mobile/clinic/odontogram?workId=not-a-uuid",
            **self.clinic_auth,
        )
        self.assertEqual(res_work.status_code, 422)

    @patch("api.v1.core_http.installed", return_value=True)
    @patch("api.v1.odontogram.odontogram_ready", return_value=True)
    def test_odontogram_writes_blocked_by_default_even_when_schema_ready(self, _mock_ready, _mock_installed):
        patient_id = uuid.uuid4()
        work_id = uuid.uuid4()

        admin_patient_put = self.client_admin.put(
            f"/api/v1/patient-records/{patient_id}/odontogram",
            data='{"teeth": [{"fdiCode": 11, "status": "PLANNED"}]}',
            content_type="application/json",
        )
        self.assertEqual(admin_patient_put.status_code, 403)
        self.assertEqual(admin_patient_put.json()["error"]["code"], "ODONTOGRAM_WRITES_DISABLED")

        admin_work_put = self.client_admin.put(
            f"/api/v1/works/{work_id}/odontogram",
            data='{"teeth": [11]}',
            content_type="application/json",
        )
        self.assertEqual(admin_work_put.status_code, 403)
        self.assertEqual(admin_work_put.json()["error"]["code"], "ODONTOGRAM_WRITES_DISABLED")

        # Note: clinic_work_put requires pi4.clinics in PostgreSQL and is exercised in test-core-postgres.py.
