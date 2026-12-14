import uuid

from django.db import transaction
from django.test import Client, TransactionTestCase
from django.utils import timezone

from apps.accounts.auth_service import create_session, hash_legacy_password
from apps.accounts.models import AuthSession, ClinicMembership, PI4User, UserRole
from apps.catalog.models import WorkType, WorkTypeStage
from apps.core.db05 import installed
from apps.clinics.models import Clinic
from apps.collaborators.models import CollaboratorPermission
from apps.orders.models import Order, Work, WorkStage

from .auth import COOKIE_NAME
from .test_admin_users import UnmanagedTablesMixin


WORKS = "/api/v1/works"
CAPABILITIES = f"{WORKS}/capabilities"
PASSWORD = "Synthetic!Production2026"


class ProductionHttpScenarios:
    def setUp(self):
        super().setUp()
        self.client = Client(enforce_csrf_checks=True)
        self.collaborator = self.make_user("COLLABORATOR")
        self.admin = self.make_user("ADMIN")
        self.work = self.make_work()

    def make_user(self, role):
        user = PI4User.objects.create(
            id=uuid.uuid4(),
            email=f"sprint35-{uuid.uuid4().hex}@example.test",
            display_name="Pessoa sintética",
            password_hash=hash_legacy_password(PASSWORD),
            active=True,
            created_at=timezone.now(),
        )
        UserRole.objects.create(user=user, role_code=role)
        return user

    @transaction.atomic
    def make_work(self):
        work_type = WorkType.objects.create(
            id=uuid.uuid4(), name="Nome atual do catálogo", active=True,
        )
        order = Order.objects.create(
            id=uuid.uuid4(),
            doctor_name="Médico sintético",
            patient_name="Paciente sintético",
            created_at=timezone.now(),
        )
        automatic = installed()
        if automatic:
            work_type.name = "Nome na captura"
            work_type.save(update_fields=["name"])
            for index, name in enumerate(("Preparação", "Revisão"), 1):
                WorkTypeStage.objects.create(id=uuid.uuid4(), work_type=work_type, name=name, position=index)
        work = Work.objects.create(
            id=uuid.uuid4(),
            order=order,
            work_type=work_type,
            type_name_snapshot="Nome na captura",
            position=1,
        )
        if automatic:
            work_type.name = "Nome atual do catálogo"
            work_type.save(update_fields=["name"])
            work.refresh_from_db()
            return work
        WorkStage.objects.create(
            id=uuid.uuid4(), work=work, position=2, name_snapshot="Revisão",
        )
        WorkStage.objects.create(
            id=uuid.uuid4(), work=work, position=1, name_snapshot="Preparação",
        )
        return work

    def web_cookie(self, user):
        _, token = create_session(user)
        self.client.cookies[COOKIE_NAME] = token

    def mobile_login(self):
        response = self.client.post(
            "/api/v1/auth/mobile/login",
            {"email": self.collaborator.email, "password": PASSWORD},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()["data"]
        self.assertEqual(data["user"]["id"], str(self.collaborator.id))
        return {"HTTP_AUTHORIZATION": f"Bearer {data['token']}"}

    def test_mobile_session_gets_explicit_unavailability_regardless_of_create_permissions(self):
        auth = self.mobile_login()
        expected = {"data": {"available": False, "reasonCode": "PRODUCTION_NOT_CONFIGURED"}}
        response = self.client.get(CAPABILITIES, **auth)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), expected)
        self.assertIn("no-store", response.headers["Cache-Control"])

        CollaboratorPermission.objects.create(
            user=self.collaborator, can_create_orders=True, can_create_works=True,
        )
        self.assertEqual(self.client.get(CAPABILITIES, **auth).json(), expected)

    def test_missing_and_revoked_bearer_are_rejected(self):
        self.assertEqual(self.client.get(CAPABILITIES).status_code, 401)
        auth = self.mobile_login()
        self.assertEqual(self.client.post("/api/v1/auth/mobile/logout", **auth).status_code, 204)
        denied = self.client.get(CAPABILITIES, **auth)
        self.assertEqual(denied.status_code, 401)
        self.assertEqual(denied.json()["error"]["code"], "UNAUTHENTICATED")

    def test_mobile_capabilities_reject_web_cookies_and_non_collaborators(self):
        _, mobile_token = create_session(self.admin, mobile=True)
        self.assertEqual(
            self.client.get(CAPABILITIES, HTTP_AUTHORIZATION=f"Bearer {mobile_token}").status_code,
            403,
        )
        self.web_cookie(self.admin)
        self.assertEqual(self.client.get(CAPABILITIES).status_code, 403)

    def test_admin_reads_persisted_snapshots_ordered_and_without_clinical_data(self):
        self.web_cookie(self.admin)
        url = f"{WORKS}/{self.work.id}"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        body = response.json()["data"]
        self.assertEqual(set(body), {"id", "orderId", "position", "workTypeId", "typeName", "stages"})
        self.assertEqual(body["id"], str(self.work.id))
        self.assertEqual(body["orderId"], str(self.work.order_id))
        self.assertEqual(body["workTypeId"], str(self.work.work_type_id))
        self.assertEqual(body["typeName"], "Nome na captura")
        self.assertEqual(
            [(stage["position"], stage["name"]) for stage in body["stages"]],
            [(1, "Preparação"), (2, "Revisão")],
        )
        self.assertIn("no-store", response.headers["Cache-Control"])

        self.assertEqual(
            self.client.get(f"{url}/stages").json(), {"data": body["stages"]},
        )
        WorkType.objects.filter(pk=self.work.work_type_id).update(name="Catálogo editado")
        self.assertEqual(self.client.get(url).json()["data"], body)

    def test_admin_missing_work_returns_404_for_detail_and_stages(self):
        self.web_cookie(self.admin)
        unknown = f"{WORKS}/{uuid.uuid4()}"
        for path in (unknown, f"{unknown}/stages"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.json()["error"]["code"], "NOT_FOUND")

    def test_collaborator_cannot_infer_work_existence(self):
        auth = self.mobile_login()
        self.web_cookie(self.collaborator)
        for work_id in (self.work.id, uuid.uuid4()):
            for suffix in ("", "/stages"):
                with self.subTest(work_id=work_id, suffix=suffix):
                    self.assertEqual(self.client.get(f"{WORKS}/{work_id}{suffix}").status_code, 403)
        self.client.cookies.clear()
        unavailable = self.client.get(f"{WORKS}/{self.work.id}", **auth)
        self.assertEqual(unavailable.status_code, 503)
        self.assertEqual(unavailable.json()["error"]["code"], "PRODUCTION_NOT_CONFIGURED")
        self.web_cookie(self.admin)
        self.assertEqual(self.client.get(f"{WORKS}/{self.work.id}", **auth).status_code, 403)

    def test_clinic_cannot_read_internal_stage_snapshots_for_its_own_order(self):
        clinic = Clinic.objects.create(id=uuid.uuid4(), name="Clínica sintética")
        account = self.make_user("CLINIC")
        ClinicMembership.objects.create(user=account, clinic=clinic)
        Order.objects.filter(pk=self.work.order_id).update(clinic=clinic)
        self.web_cookie(account)
        self.assertEqual(self.client.get(f"{WORKS}/{self.work.id}").status_code, 403)
        self.assertEqual(self.client.get(f"{WORKS}/{self.work.id}/stages").status_code, 403)

    def test_snapshots_are_read_only(self):
        self.web_cookie(self.admin)
        url = f"{WORKS}/{self.work.id}"
        self.assertEqual(self.client.post(url, {"status": "AVAILABLE"}, content_type="application/json").status_code, 405)
        self.assertEqual(
            self.client.post(
                f"{url}/execution-commands", {}, content_type="application/json",
            ).status_code,
            403,
        )
        self.assertTrue(Work.objects.filter(pk=self.work.id).exists())


class ProductionTests(UnmanagedTablesMixin, ProductionHttpScenarios, TransactionTestCase):
    models = (
        Clinic, PI4User, UserRole, ClinicMembership, CollaboratorPermission, AuthSession,
        WorkType, Order, Work, WorkStage,
    )

    def setUp(self):
        for model in reversed(self.models):
            model.objects.all().delete()
        super().setUp()
