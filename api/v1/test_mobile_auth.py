from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import patch

from django.test import Client, SimpleTestCase
from rest_framework.exceptions import AuthenticationFailed


MOBILE_ROOT = "/api/v1/auth/mobile"
TOKEN = "m_" + "x" * 43
PROFILE = {"role": "COLLABORATOR", "permissions": {"canCreateWorks": True}}


class MobileAuthenticationTests(SimpleTestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.credentials = {"email": "mobile@example.test", "password": "Synthetic1!"}

    def login(self):
        return self.client.post(
            f"{MOBILE_ROOT}/login", self.credentials, content_type="application/json",
        )

    def test_browser_get_to_mobile_login_reports_method_not_allowed_as_json(self):
        response = self.client.get(
            f"{MOBILE_ROOT}/login",
            HTTP_ACCEPT="text/html,application/xhtml+xml,*/*;q=0.8",
        )

        self.assertEqual(response.status_code, 405)
        self.assertEqual(response.headers["Content-Type"], "application/json")

    @patch("api.v1.mobile_auth.create_session")
    @patch("api.v1.mobile_auth.serialize_user", return_value=PROFILE)
    @patch("api.v1.mobile_auth.authenticate_credentials")
    def test_login_returns_expiring_bearer_and_no_cookie(self, authenticate, profile, create):
        expires_at = datetime(2026, 11, 30, 12, 30, tzinfo=UTC)
        create.return_value = (SimpleNamespace(expires_at=expires_at), TOKEN)

        response = self.login()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"]["expiresAt"], expires_at.isoformat())
        self.assertEqual(response.json()["data"]["user"], PROFILE)
        self.assertEqual(response.json()["data"]["token"], TOKEN)
        self.assertFalse(response.cookies)
        self.assertIn("no-store", response.headers["Cache-Control"])
        create.assert_called_once_with(authenticate.return_value, mobile=True)

    @patch("api.v1.mobile_auth.create_session")
    @patch("api.v1.mobile_auth.serialize_user", return_value={"role": "ADMIN"})
    @patch("api.v1.mobile_auth.authenticate_credentials")
    def test_admin_cannot_create_collaborator_session(self, authenticate, profile, create):
        self.assertEqual(self.login().status_code, 403)
        create.assert_not_called()

    @patch("api.v1.mobile_auth.create_session")
    @patch("api.v1.mobile_auth.serialize_user", return_value={"role": "CLINIC", "clinicId": "clinic-id"})
    @patch("api.v1.mobile_auth.authenticate_credentials")
    def test_clinic_can_create_mobile_session(self, authenticate, profile, create):
        expires_at = datetime(2026, 11, 30, 12, 30, tzinfo=UTC)
        create.return_value = (SimpleNamespace(expires_at=expires_at), TOKEN)
        response = self.login()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"]["user"]["role"], "CLINIC")

    @patch("api.v1.mobile_auth.authenticate_credentials", return_value=None)
    def test_invalid_credentials_return_401(self, authenticate):
        response = self.login()
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["error"]["code"], "INVALID_CREDENTIALS")

    @patch("api.v1.mobile_auth.serialize_user", return_value=PROFILE)
    @patch("api.v1.mobile_auth.PI4TokenAuthentication.authenticate")
    def test_session_lookup_and_expiry(self, authenticate, profile):
        authenticate.return_value = (SimpleNamespace(user=object()), TOKEN)
        url = f"{MOBILE_ROOT}/session"
        auth = {"HTTP_AUTHORIZATION": f"Bearer {TOKEN}"}

        self.assertEqual(self.client.get(url, **auth).json()["data"]["user"], PROFILE)
        authenticate.side_effect = AuthenticationFailed
        self.assertEqual(self.client.get(url, **auth).status_code, 401)

    @patch("api.v1.mobile_auth.revoke_session")
    def test_logout_revokes_only_a_mobile_bearer(self, revoke):
        url = f"{MOBILE_ROOT}/logout"
        self.assertEqual(self.client.post(url, HTTP_AUTHORIZATION="Bearer " + "x" * 64).status_code, 401)
        self.assertEqual(self.client.post(url, HTTP_AUTHORIZATION=f"Bearer {TOKEN}").status_code, 204)
        revoke.assert_called_once_with(TOKEN)

    @patch("api.v1.mobile_auth.authenticate_credentials")
    def test_mobile_rejects_web_cookies_and_web_rejects_mobile_tokens(self, authenticate):
        self.client.cookies["pi4_session"] = TOKEN
        self.assertEqual(self.login().status_code, 403)
        self.assertEqual(self.client.get("/api/v1/auth/session").status_code, 401)
        authenticate.assert_not_called()
