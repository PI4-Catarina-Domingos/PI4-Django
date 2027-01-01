import json
import uuid
import time
from unittest.mock import patch

from django.core import mail
from django.core.cache import cache
from django.test import Client, TransactionTestCase, override_settings

from apps.accounts.auth_service import authenticate_credentials, create_session
from apps.accounts.models import AuthSession, UserRole
from apps.core.admin_audit import AdminAuditEvent, AdminAuditUnavailable
from .account import deliver
from .test_admin_users import UnmanagedTablesMixin, PASSWORD, NEW_PASSWORD
from . import test_admin_users as fixtures


@override_settings(PI4_RECOVERY_ENABLED=True, PI4_ADMIN_AUDIT_ENABLED=True,
                   EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class RecoveryTests(UnmanagedTablesMixin, TransactionTestCase):
    def setUp(self):
        cache.clear()
        for model in reversed(self.models):
            model.objects.all().delete()
        self.client = Client(enforce_csrf_checks=True)
        self.csrf = self.client.get("/api/v1/auth/csrf").json()["csrfToken"]
        self.user = fixtures.AdminUsersApiTests.make_user(self, "one@example.test", "COLLABORATOR")
        self.other = fixtures.AdminUsersApiTests.make_user(self, "other@example.test", "ADMIN")
        _, self.client.cookies["pi4_session"] = create_session(self.user)
        create_session(self.user, mobile=True)
        create_session(self.other)

    def tearDown(self):
        cache.clear()

    def post(self, action, **data):
        return self.client.post("/api/v1/auth/password/" + action, json.dumps(data),
                                content_type="application/json", HTTP_X_CSRFTOKEN=self.csrf)

    def link(self):
        with patch("api.v1.account.enqueue", side_effect=deliver):
            self.assertEqual(self.post("request", email=self.user.email).status_code, 202)
        msg = mail.outbox[-1]
        self.assertEqual(msg.to, [self.user.email])
        self.assertNotIn(PASSWORD, msg.body)
        self.assertIn("https://catarinadomingoslab.vercel.app/admin#recover=", msg.body)
        return msg.body.split("#recover=")[1].splitlines()[0]

    def rotated(self):
        self.assertTrue(authenticate_credentials(self.user.email, NEW_PASSWORD))
        self.assertFalse(authenticate_credentials(self.user.email, PASSWORD))
        self.assertTrue(authenticate_credentials(self.other.email, PASSWORD))
        self.assertFalse(AuthSession.objects.filter(user=self.user, revoked_at=None).exists())
        self.assertEqual(AuthSession.objects.filter(user=self.other, revoked_at=None).count(), 1)
        self.assertEqual(create_session(self.user), (None, None))
        self.assertEqual(UserRole.objects.get(user=self.user).role_code, "COLLABORATOR")
        self.assertCountEqual(AdminAuditEvent.objects.values_list("operation", flat=True),
                              ["PASSWORD_RESET", "SESSIONS_REVOKE"])
        self.assertEqual(self.client.get("/api/v1/auth/session").status_code, 401)

    def test_reset(self):
        a, b = self.link(), self.link()
        for token in ("bad", a+"x"):
            self.assertEqual(self.post("reset", token=token, newPassword=NEW_PASSWORD).status_code, 400)
        with patch("django.core.signing.time.time", return_value=time.time()+1802):
            self.assertEqual(self.post("reset", token=a, newPassword=NEW_PASSWORD).status_code, 400)
        with patch("apps.accounts.admin_service.record_admin_event", side_effect=AdminAuditUnavailable):
            self.assertEqual(self.post("reset", token=a, newPassword=NEW_PASSWORD).status_code, 503)
        self.assertEqual(self.post("reset", token=a, newPassword=NEW_PASSWORD).status_code, 200)
        for token in (a, b):
            self.assertEqual(self.post("reset", token=token, newPassword=PASSWORD).status_code, 400)
        self.rotated()

    def test_other_sessions(self):
        self.assertEqual(self.post("sessions", currentPassword="bad").status_code, 400)
        self.assertEqual(self.post("sessions", currentPassword=PASSWORD).json()["revoked"], 1)
        self.assertEqual(self.client.get("/api/v1/auth/session").status_code, 200)
        self.assertEqual(AuthSession.objects.filter(user=self.other, revoked_at=None).count(), 1)

    def test_change(self):
        self.assertEqual(self.client.post("/api/v1/auth/password/change", {}).status_code, 403)
        args = dict(currentPassword=PASSWORD, newPassword=NEW_PASSWORD)
        self.assertEqual(self.post("change", **args, role="ADMIN").status_code, 400)
        self.assertEqual(self.post("change", currentPassword="bad", newPassword=NEW_PASSWORD).status_code, 400)
        self.assertEqual(self.post("change", **args).status_code, 200)
        self.assertEqual(self.post("change", **args).status_code, 401)
        self.rotated()

    def test_generic_and_limits(self):
        with patch("api.v1.account.enqueue", side_effect=deliver):
            a = self.post("request", email="missing@example.test")
            self.assertFalse(mail.outbox)
            for _ in range(5):
                b = self.post("request", email=self.user.email.upper())
                self.assertEqual((a.content, a.status_code), (b.content, b.status_code))
            self.assertEqual(len(mail.outbox), 3)
            for _ in range(25):
                r = self.post("request", email="missing@example.test")
            self.assertEqual(r.status_code, 429)

    @override_settings(PI4_RECOVERY_ENABLED=False)
    def test_disabled(self):
        with patch("api.v1.account.enqueue") as queue:
            self.assertEqual(self.post("request", email=self.user.email).status_code, 503)
            queue.assert_not_called()

    def test_clinic_and_fixed_origin(self):
        self.clinic = fixtures.Clinic.objects.create(id=uuid.uuid4(), name="Fixture")
        user = fixtures.AdminUsersApiTests.make_user(self, "clinic@example.test", "CLINIC")
        self.assertEqual(self.post("request", email=user.email, next="https://example.test").status_code, 400)
        deliver(user.email)
        self.assertIn("https://catarinadomingoslab.vercel.app/clinic#recover=", mail.outbox[-1].body)

    def test_inactive(self):
        token = self.link()
        self.user.active = False
        self.user.save(update_fields=["active"])
        deliver(self.user.email)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(self.post("reset", token=token, newPassword=NEW_PASSWORD).status_code, 400)

