import json
import secrets
import uuid
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.db import DatabaseError, connection
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, SimpleTestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.accounts.admin_service import _lock_active_administrators
from apps.accounts.auth_service import (
    authenticate_credentials,
    create_session,
    hash_legacy_password,
)
from apps.accounts.models import AuthSession, ClinicMembership, PI4User, UserRole
from apps.clinics.models import Clinic
from apps.collaborators.models import CollaboratorPermission
from apps.core.admin_audit import AdminAuditEvent
from apps.doctors.models import Doctor, DoctorClinic


PASSWORD = "Synthetic!Password2026"
NEW_PASSWORD = "Changed!Password2026"


class UnmanagedTablesMixin:
    models = (
        Clinic,
        PI4User,
        UserRole,
        ClinicMembership,
        CollaboratorPermission,
        Doctor,
        DoctorClinic,
        AuthSession,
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


@override_settings(PI4_ADMIN_AUDIT_ENABLED=True)
class AdminUsersApiTests(UnmanagedTablesMixin, TransactionTestCase):
    reset_sequences = False

    def setUp(self):
        for model in reversed(self.models):
            model.objects.all().delete()
        self.client = Client(enforce_csrf_checks=True)
        self.clinic = Clinic.objects.create(id=uuid.uuid4(), name="Clínica Sintética")
        self.admin = self.make_user("admin@example.test", "ADMIN")
        _, token = create_session(self.admin)
        self.client.cookies["pi4_session"] = token
        response = self.client.get("/api/v1/auth/csrf")
        self.csrf = response.json()["csrfToken"]

    def make_user(self, email, role, *, active=True):
        user = PI4User.objects.create(
            id=uuid.uuid4(),
            email=email,
            display_name=email.split("@")[0].title(),
            password_hash=hash_legacy_password(PASSWORD),
            active=active,
            created_at=timezone.now(),
        )
        UserRole.objects.create(user=user, role_code=role)
        if role == "COLLABORATOR":
            CollaboratorPermission.objects.create(
                user=user, can_create_orders=False, can_create_works=False
            )
        elif role == "CLINIC":
            ClinicMembership.objects.create(user=user, clinic=self.clinic)
        return user

    def request(self, method, path, body=None, *, csrf=True):
        headers = {"HTTP_X_CSRFTOKEN": self.csrf} if csrf else {}
        return getattr(self.client, method)(
            path,
            data=json.dumps(body) if body is not None else None,
            content_type="application/json",
            **headers,
        )

    def test_audit_records_actor_operation_and_changed_field_names(self):
        target = self.make_user("audit-target@example.test", "COLLABORATOR")
        response = self.request(
            "patch",
            f"/api/v1/admin/collaborators/{target.id}",
            {"account": {"displayName": "Novo nome"}, "permissions": {"canCreateWorks": True}},
        )
        self.assertEqual(response.status_code, 200)
        events = AdminAuditEvent.objects.filter(entity_id=target.id).order_by("operation")
        self.assertEqual(
            list(events.values_list("actor_user_id", "entity_type", "operation", "changed_fields")),
            [
                (self.admin.id, "COLLABORATOR", "PERMISSIONS_CHANGE", ["can_create_works"]),
                (self.admin.id, "COLLABORATOR", "UPDATE", ["display_name"]),
            ],
        )

    def test_audit_failure_rolls_back_mutation_and_reports_unavailable(self):
        target = self.make_user("audit-rollback@example.test", "COLLABORATOR")
        with patch.object(AdminAuditEvent.objects, "create", side_effect=DatabaseError), self.assertLogs(
            "apps.core.admin_audit", level="ERROR"
        ):
            response = self.request(
                "patch", f"/api/v1/admin/users/{target.id}", {"displayName": "Não persistir"}
            )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "audit_unavailable")
        previous_name = target.display_name
        target.refresh_from_db()
        self.assertEqual(target.display_name, previous_name)
        self.assertFalse(AdminAuditEvent.objects.exists())

    def test_admin_lists_users_without_sensitive_fields(self):
        response = self.client.get("/api/v1/admin/users")

        self.assertEqual(response.status_code, 200)
        item = response.json()["data"]["users"][0]
        self.assertEqual(item["email"], self.admin.email)
        self.assertNotIn("password", item)
        self.assertNotIn("passwordHash", item)
        self.assertNotIn("token", item)

    def test_create_persists_authenticatable_user_and_rejects_duplicate(self):
        body = {
            "email": "new.collaborator@example.test",
            "displayName": "New Collaborator",
            "password": PASSWORD,
            "role": "COLLABORATOR",
            "permissions": {"canCreateOrders": True, "canCreateWorks": False},
        }
        response = self.request("post", "/api/v1/admin/users", body)

        self.assertEqual(response.status_code, 201)
        created = PI4User.objects.get(email=body["email"])
        self.assertEqual(authenticate_credentials(body["email"], PASSWORD), created)
        self.assertTrue(created.collaborator_permissions.can_create_orders)
        self.assertEqual(
            self.request("post", "/api/v1/admin/users", body).status_code, 409
        )

    def test_update_role_permissions_and_membership_revokes_sessions(self):
        target = self.make_user("target@example.test", "COLLABORATOR")
        session, _ = create_session(target)
        body = {"role": "CLINIC", "clinicId": str(self.clinic.id)}

        response = self.request(
            "patch", f"/api/v1/admin/users/{target.id}", body
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(UserRole.objects.get(user=target).role_code, "CLINIC")
        self.assertEqual(ClinicMembership.objects.get(user=target).clinic, self.clinic)
        self.assertFalse(CollaboratorPermission.objects.filter(user=target).exists())
        session.refresh_from_db()
        self.assertIsNotNone(session.revoked_at)

    def reset_user_password(self, target):
        return self.request(
            "post",
            f"/api/v1/admin/users/{target.id}/password",
            {
                "password": NEW_PASSWORD,
                "confirmationPassword": NEW_PASSWORD,
                "adminPassword": PASSWORD,
                "reason": "Reposição solicitada pelo utilizador para teste sintético.",
            },
        )

    def test_password_reset_revokes_session_and_replaces_password(self):
        target = self.make_user("password@example.test", "CLINIC")
        web, _ = create_session(target)
        mobile, _ = create_session(target, mobile=True)

        response = self.reset_user_password(target)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"]["sessionsRevoked"], 2)
        self.assertIsNone(authenticate_credentials(target.email, PASSWORD))
        self.assertIsNotNone(authenticate_credentials(target.email, NEW_PASSWORD))
        for session in (web, mobile):
            session.refresh_from_db()
            self.assertIsNotNone(session.revoked_at)
        self.assertCountEqual(
            list(AdminAuditEvent.objects.values_list(
                "actor_user_id", "entity_type", "entity_id", "operation", "changed_fields"
            )),
            [(self.admin.pk, "USER", target.pk, op, [])
             for op in ("PASSWORD_RESET", "SESSIONS_REVOKE")],
        )

    def test_reset_without_sessions_only_records_password_reset(self):
        target = self.make_user("idle@example.test", "COLLABORATOR")
        response = self.reset_user_password(target)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"]["sessionsRevoked"], 0)
        event = AdminAuditEvent.objects.get()
        self.assertEqual((event.entity_id, event.operation, event.changed_fields),
                         (target.pk, "PASSWORD_RESET", []))

    def test_reset_rolls_back_password_sessions_and_first_event_if_second_event_fails(self):
        target = self.make_user("rollback@example.test", "CLINIC")
        original_hash = target.password_hash
        create_session(target)
        create_session(target, mobile=True)
        insert = AdminAuditEvent.objects.create

        def fail_revocation_audit(**values):
            if values["operation"] == "SESSIONS_REVOKE":
                self.assertEqual(AdminAuditEvent.objects.get().operation, "PASSWORD_RESET")
                self.assertFalse(AuthSession.objects.filter(user=target, revoked_at=None).exists())
                error = Exception("sensitive database detail")
                error.sqlstate = "23514"
                raise DatabaseError("sensitive query") from error
            return insert(**values)

        with patch.object(AdminAuditEvent.objects, "create", side_effect=fail_revocation_audit), \
                self.assertLogs("apps.core.admin_audit", level="ERROR") as logs:
            response = self.reset_user_password(target)

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "audit_unavailable")
        self.assertIn("23514", logs.output[0])
        self.assertNotIn("sensitive", str(logs.output))
        target.refresh_from_db()
        self.assertEqual(target.password_hash, original_hash)
        self.assertIsNotNone(authenticate_credentials(target.email, PASSWORD))
        self.assertIsNone(authenticate_credentials(target.email, NEW_PASSWORD))
        self.assertEqual(AuthSession.objects.filter(user=target, revoked_at=None).count(), 2)
        self.assertFalse(AdminAuditEvent.objects.exists())

    def test_password_reset_requires_current_admin_identity_and_reason(self):
        target = self.make_user("password-confirm@example.test", "COLLABORATOR")
        base = {
            "password": NEW_PASSWORD,
            "confirmationPassword": NEW_PASSWORD,
            "adminPassword": "Wrong!Password2026",
            "reason": "Reposição administrativa autorizada.",
        }
        response = self.request(
            "post", f"/api/v1/admin/users/{target.id}/password", base
        )
        self.assertEqual(response.status_code, 401)
        self.assertIsNotNone(authenticate_credentials(target.email, PASSWORD))

        base["adminPassword"] = PASSWORD
        base["confirmationPassword"] = "Different!Password2026"
        response = self.request(
            "post", f"/api/v1/admin/users/{target.id}/password", base
        )
        self.assertEqual(response.status_code, 400)

        base["confirmationPassword"] = NEW_PASSWORD
        base["reason"] = "curto"
        response = self.request(
            "post", f"/api/v1/admin/users/{target.id}/password", base
        )
        self.assertEqual(response.status_code, 400)

    def test_password_reset_rejects_current_password(self):
        target = self.make_user("password-same@example.test", "COLLABORATOR")
        response = self.request(
            "post",
            f"/api/v1/admin/users/{target.id}/password",
            {
                "password": PASSWORD,
                "confirmationPassword": PASSWORD,
                "adminPassword": PASSWORD,
                "reason": "Tentativa de manter a palavra-passe atual.",
            },
        )
        self.assertEqual(response.status_code, 400)

    def test_deactivate_blocks_login_and_reactivate_restores_it(self):
        target = self.make_user("state@example.test", "COLLABORATOR")
        path = f"/api/v1/admin/users/{target.id}"

        self.assertEqual(self.request("patch", path, {"active": False}).status_code, 200)
        self.assertIsNone(authenticate_credentials(target.email, PASSWORD))
        self.assertEqual(self.request("patch", path, {"active": True}).status_code, 200)
        self.assertIsNotNone(authenticate_credentials(target.email, PASSWORD))

    def test_last_active_admin_cannot_be_deactivated_or_demoted(self):
        path = f"/api/v1/admin/users/{self.admin.id}"

        self.assertEqual(self.request("patch", path, {"active": False}).status_code, 409)
        self.assertEqual(
            self.request("patch", path, {"role": "COLLABORATOR"}).status_code,
            409,
        )
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.active)
        self.assertEqual(UserRole.objects.get(user=self.admin).role_code, "ADMIN")

    def test_non_admin_is_forbidden_and_mutations_require_csrf(self):
        collaborator = self.make_user("collab@example.test", "COLLABORATOR")
        _, token = create_session(collaborator)
        self.client.cookies["pi4_session"] = token
        self.assertEqual(self.client.get("/api/v1/admin/users").status_code, 403)

        _, admin_token = create_session(self.admin)
        self.client.cookies["pi4_session"] = admin_token
        self.assertEqual(
            self.request(
                "post",
                "/api/v1/admin/users",
                {
                    "email": "csrf@example.test",
                    "displayName": "CSRF Test",
                    "password": PASSWORD,
                    "role": "ADMIN",
                },
                csrf=False,
            ).status_code,
            403,
        )

    def test_invalid_relation_and_weak_password_are_rejected(self):
        invalid_clinic = str(uuid.uuid4())
        clinic_response = self.request(
            "post",
            "/api/v1/admin/users",
            {
                "email": "clinic@example.test",
                "displayName": "Clinic Test",
                "password": PASSWORD,
                "role": "CLINIC",
                "clinicId": invalid_clinic,
            },
        )
        weak_response = self.request(
            "post",
            "/api/v1/admin/users",
            {
                "email": "weak@example.test",
                "displayName": "Weak Test",
                "password": "short",
                "role": "ADMIN",
            },
        )
        self.assertEqual(clinic_response.status_code, 400)
        self.assertEqual(weak_response.status_code, 400)
        self.assertFalse(PI4User.objects.filter(email__in=["clinic@example.test", "weak@example.test"]).exists())

    def test_explicit_session_revocation_reports_real_count(self):
        target = self.make_user("sessions@example.test", "COLLABORATOR")
        create_session(target)
        create_session(target)
        response = self.request(
            "post", f"/api/v1/admin/users/{target.id}/sessions/revoke", {}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"]["sessionsRevoked"], 2)
        self.assertFalse(
            AuthSession.objects.filter(user=target, revoked_at__isnull=True).exists()
        )

    def test_collaborator_crud_separates_account_and_profile(self):
        body = {
            "account": {
                "email": "professional@example.test",
                "displayName": "Professional Test",
                "password": PASSWORD,
            },
            "permissions": {"canCreateOrders": True, "canCreateWorks": False},
        }
        created = self.request("post", "/api/v1/admin/collaborators", body)

        self.assertEqual(created.status_code, 201)
        item = created.json()["data"]["collaborator"]
        self.assertEqual(item["account"]["email"], body["account"]["email"])
        self.assertTrue(item["profile"]["permissions"]["canCreateOrders"])
        self.assertNotIn("password", item["account"])
        user = PI4User.objects.get(email=body["account"]["email"])
        self.assertEqual(UserRole.objects.get(user=user).role_code, "COLLABORATOR")
        self.assertEqual(authenticate_credentials(user.email, PASSWORD), user)

        updated = self.request(
            "patch",
            f"/api/v1/admin/collaborators/{user.id}",
            {
                "account": {"displayName": "Updated Professional", "active": False},
                "permissions": {"canCreateWorks": True},
            },
        )
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json()["data"]["collaborator"]["account"]["displayName"], "Updated Professional")
        self.assertIsNone(authenticate_credentials(user.email, PASSWORD))

    def test_existing_account_can_be_associated_once_and_sessions_are_revoked(self):
        account = self.make_user("existing.clinic@example.test", "CLINIC")
        session, _ = create_session(account)
        body = {
            "account": {"userId": str(account.id)},
            "permissions": {"canCreateOrders": False, "canCreateWorks": True},
        }

        response = self.request("post", "/api/v1/admin/collaborators", body)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(UserRole.objects.get(user=account).role_code, "COLLABORATOR")
        self.assertFalse(ClinicMembership.objects.filter(user=account).exists())
        self.assertTrue(account.collaborator_permissions.can_create_works)
        session.refresh_from_db()
        self.assertIsNotNone(session.revoked_at)
        self.assertEqual(
            self.request("post", "/api/v1/admin/collaborators", body).status_code,
            409,
        )

    def test_collaborators_list_filters_and_rejects_non_admin_and_csrf(self):
        active = self.make_user("active.collab@example.test", "COLLABORATOR")
        active.collaborator_permissions.can_create_orders = True
        active.collaborator_permissions.save(update_fields=["can_create_orders"])
        self.make_user("inactive.collab@example.test", "COLLABORATOR", active=False)

        response = self.client.get(
            "/api/v1/admin/collaborators?active=true&permission=orders&q=active"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["data"]["collaborators"]), 1)

        self.assertEqual(
            self.request(
                "post",
                "/api/v1/admin/collaborators",
                {
                    "account": {
                        "email": "no.csrf@example.test",
                        "displayName": "No CSRF",
                        "password": PASSWORD,
                    }
                },
                csrf=False,
            ).status_code,
            403,
        )
        collaborator = self.make_user("actor.collab@example.test", "COLLABORATOR")
        _, token = create_session(collaborator)
        self.client.cookies["pi4_session"] = token
        self.assertEqual(self.client.get("/api/v1/admin/collaborators").status_code, 403)

    def test_collaborator_endpoint_does_not_update_other_roles(self):
        clinic = self.make_user("not.collab@example.test", "CLINIC")
        response = self.request(
            "patch",
            f"/api/v1/admin/collaborators/{clinic.id}",
            {"account": {"displayName": "Should Not Change"}},
        )
        self.assertEqual(response.status_code, 404)
        clinic.refresh_from_db()
        self.assertNotEqual(clinic.display_name, "Should Not Change")

    def test_doctor_crud_persists_profile_clinics_and_logical_deactivation(self):
        body = {
            "name": "Dra. Synthetic",
            "email": "doctor@example.test",
            "phone": "+351 210 000 000",
            "licenseNumber": "OMD-SYNTH-001",
            "specialty": "Prostodontia",
            "clinicIds": [str(self.clinic.id)],
        }
        created_response = self.request("post", "/api/v1/admin/doctors", body)

        self.assertEqual(created_response.status_code, 201)
        item = created_response.json()["data"]["doctor"]
        self.assertEqual(item["email"], body["email"])
        self.assertNotIn("password", item)
        doctor = Doctor.objects.get(id=item["id"])
        association = DoctorClinic.objects.get(doctor=doctor, clinic=self.clinic)
        self.assertTrue(association.active)
        self.assertEqual(
            self.client.get(f"/api/v1/admin/doctors/{doctor.id}").status_code, 200
        )

        updated_response = self.request(
            "patch",
            f"/api/v1/admin/doctors/{doctor.id}",
            {"specialty": "Cirurgia oral", "clinicIds": []},
        )
        self.assertEqual(updated_response.status_code, 200)
        doctor.refresh_from_db()
        association.refresh_from_db()
        self.assertEqual(doctor.specialty, "Cirurgia oral")
        self.assertFalse(association.active)
        self.assertTrue(DoctorClinic.objects.filter(id=association.id).exists())

        deactivated = self.request(
            "patch", f"/api/v1/admin/doctors/{doctor.id}", {"active": False}
        )
        self.assertEqual(deactivated.status_code, 200)
        doctor.refresh_from_db()
        self.assertFalse(doctor.active)

    def test_doctor_filters_and_relations_are_validated(self):
        other_clinic = Clinic.objects.create(id=uuid.uuid4(), name="Outra Clínica")
        valid = {
            "name": "Doctor Filter",
            "email": "filter@example.test",
            "phone": "210000001",
            "licenseNumber": "OMD-FILTER-001",
            "specialty": "Ortodontia",
            "clinicIds": [str(other_clinic.id)],
        }
        self.assertEqual(
            self.request("post", "/api/v1/admin/doctors", valid).status_code, 201
        )
        response = self.client.get(
            f"/api/v1/admin/doctors?q=filter&active=true&clinicId={other_clinic.id}"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["data"]["doctors"]), 1)

        duplicate_relation = {**valid, "licenseNumber": "OMD-FILTER-002", "email": "other@example.test", "clinicIds": [str(other_clinic.id), str(other_clinic.id)]}
        invalid_relation = {**valid, "licenseNumber": "OMD-FILTER-003", "email": "invalid@example.test", "clinicIds": [str(uuid.uuid4())]}
        self.assertEqual(
            self.request("post", "/api/v1/admin/doctors", duplicate_relation).status_code,
            409,
        )
        self.assertEqual(
            self.request("post", "/api/v1/admin/doctors", invalid_relation).status_code,
            400,
        )

    def test_duplicate_doctor_license_is_rejected(self):
        base = {
            "name": "Doctor One",
            "email": "one@example.test",
            "phone": "210000002",
            "licenseNumber": "OMD-DUPLICATE",
            "specialty": "Geral",
        }
        self.assertEqual(
            self.request("post", "/api/v1/admin/doctors", base).status_code, 201
        )
        duplicate = {**base, "name": "Doctor Two", "email": "two@example.test", "licenseNumber": "omd-duplicate"}
        self.assertEqual(
            self.request("post", "/api/v1/admin/doctors", duplicate).status_code, 409
        )

    def test_doctors_require_admin_and_csrf(self):
        body = {
            "name": "No CSRF",
            "email": "no.csrf.doctor@example.test",
            "phone": "210000003",
            "licenseNumber": "OMD-NO-CSRF",
            "specialty": "Geral",
        }
        self.assertEqual(
            self.request("post", "/api/v1/admin/doctors", body, csrf=False).status_code,
            403,
        )
        collaborator = self.make_user("doctor.actor@example.test", "COLLABORATOR")
        _, token = create_session(collaborator)
        self.client.cookies["pi4_session"] = token
        self.assertEqual(self.client.get("/api/v1/admin/doctors").status_code, 403)

        clinic_user = self.make_user("doctor.clinic@example.test", "CLINIC")
        _, clinic_token = create_session(clinic_user)
        self.client.cookies["pi4_session"] = clinic_token
        self.assertEqual(self.client.get("/api/v1/admin/doctors").status_code, 403)


class PostgreSqlConcurrencyGuardTests(SimpleTestCase):
    @patch("apps.accounts.management.commands.seed_neon_development.getpass.getpass")
    def test_seed_refuses_non_neon_target_before_prompting(self, prompt):
        with self.assertRaises(CommandError):
            call_command("seed_neon_development", confirm_branch="br-icy-hall-bjuudymk")
        prompt.assert_not_called()

    @patch("apps.accounts.admin_service.connection")
    def test_active_admin_rows_are_locked_in_stable_order(self, database):
        first = uuid.UUID("00000000-0000-0000-0000-000000000001")
        second = uuid.UUID("00000000-0000-0000-0000-000000000002")
        database.vendor = "postgresql"
        cursor = MagicMock()
        cursor.fetchall.return_value = [(first,), (second,)]
        database.cursor.return_value.__enter__.return_value = cursor

        self.assertEqual(_lock_active_administrators(), {first, second})
        sql = cursor.execute.call_args.args[0]
        self.assertIn("ORDER BY u.id", sql)
        self.assertIn("FOR UPDATE OF u, r", sql)
        self.assertEqual(cursor.execute.call_args.args[1], ["ADMIN"])
