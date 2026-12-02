import json
import uuid
from types import SimpleNamespace
from unittest.mock import patch

from django.test import Client, SimpleTestCase
from rest_framework.exceptions import AuthenticationFailed

from api.v1.auth import serialize_user
from apps.accounts.models import ClinicMembership, UserRole
from apps.collaborators.models import CollaboratorPermission


def synthetic_user():
    return SimpleNamespace(
        id=uuid.UUID("00000000-0000-0000-0000-000000000001"),
        email="synthetic@example.test",
        display_name="Synthetic User",
    )


def synthetic_profile(role="ADMIN", clinic_id=None, permissions=None):
    return {
        "id": "00000000-0000-0000-0000-000000000001",
        "email": "synthetic@example.test",
        "displayName": "Synthetic User",
        "role": role,
        "clinicId": clinic_id,
        "permissions": permissions
        or {"canCreateOrders": True, "canCreateWorks": True},
    }


class AuthenticationEndpointTests(SimpleTestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)

    def csrf_token(self):
        response = self.client.get("/api/v1/auth/csrf")
        self.assertEqual(response.status_code, 200)
        self.assertIn("csrftoken", response.cookies)
        return response.json()["csrfToken"]

    @patch("api.v1.auth.authenticate_credentials")
    def test_login_requires_csrf(self, authenticate):
        response = self.client.post(
            "/api/v1/auth/login",
            data=json.dumps(
                {"email": "user@example.test", "password": "Synthetic1!"}
            ),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 403)
        authenticate.assert_not_called()

    @patch("api.v1.auth.create_session")
    @patch("api.v1.auth.serialize_user")
    @patch("api.v1.auth.authenticate_credentials")
    def test_login_creates_httponly_session_cookie(
        self,
        authenticate,
        serialize,
        create_session,
    ):
        user = synthetic_user()
        raw_token = "synthetic-session-token"
        authenticate.return_value = user
        serialize.return_value = synthetic_profile()
        create_session.return_value = (SimpleNamespace(), raw_token)
        csrf_token = self.csrf_token()

        response = self.client.post(
            "/api/v1/auth/login",
            data=json.dumps(
                {"email": "user@example.test", "password": "Synthetic1!"}
            ),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"]["user"], synthetic_profile())
        self.assertNotIn(raw_token, response.content.decode("utf-8"))
        cookie = response.cookies["pi4_session"]
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["samesite"], "Lax")
        self.assertEqual(cookie["path"], "/")
        self.assertEqual(cookie["max-age"], 43200)

    @patch("api.v1.auth.create_session")
    @patch("api.v1.auth.authenticate_credentials", return_value=None)
    def test_incorrect_credentials_do_not_create_session(
        self,
        authenticate,
        create_session,
    ):
        csrf_token = self.csrf_token()

        response = self.client.post(
            "/api/v1/auth/login",
            data=json.dumps(
                {"email": "user@example.test", "password": "Wrong1!"}
            ),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )

        self.assertEqual(response.status_code, 401)
        create_session.assert_not_called()

    @patch("api.v1.auth.create_session")
    @patch("api.v1.auth.serialize_user", return_value=None)
    @patch("api.v1.auth.authenticate_credentials", return_value=synthetic_user())
    def test_user_without_valid_profile_is_forbidden(
        self,
        authenticate,
        serialize,
        create_session,
    ):
        csrf_token = self.csrf_token()

        response = self.client.post(
            "/api/v1/auth/login",
            data=json.dumps(
                {"email": "user@example.test", "password": "Synthetic1!"}
            ),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )

        self.assertEqual(response.status_code, 403)
        create_session.assert_not_called()

    def test_non_object_json_is_rejected(self):
        csrf_token = self.csrf_token()

        response = self.client.post(
            "/api/v1/auth/login",
            data=json.dumps([]),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )

        self.assertEqual(response.status_code, 400)

    @patch("api.v1.auth.serialize_user")
    @patch("api.v1.auth.PI4TokenAuthentication.authenticate")
    def test_current_session_recovers_authenticated_user(
        self,
        authenticate,
        serialize,
    ):
        user = synthetic_user()
        authenticate.return_value = (SimpleNamespace(user=user), "raw-token")
        serialize.return_value = synthetic_profile()
        self.client.cookies["pi4_session"] = "synthetic-session-token"

        response = self.client.get("/api/v1/auth/session")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"]["user"], synthetic_profile())

    @patch(
        "api.v1.auth.PI4TokenAuthentication.authenticate",
        side_effect=AuthenticationFailed,
    )
    def test_expired_session_returns_unauthorized(self, authenticate):
        self.client.cookies["pi4_session"] = "expired-session-token"

        response = self.client.get("/api/v1/auth/session")

        self.assertEqual(response.status_code, 401)

    @patch("api.v1.auth.revoke_session")
    def test_logout_revokes_session_and_expires_cookie(self, revoke_session):
        csrf_token = self.csrf_token()
        raw_token = "synthetic-session-token"
        self.client.cookies["pi4_session"] = raw_token

        response = self.client.post(
            "/api/v1/auth/logout",
            HTTP_X_CSRFTOKEN=csrf_token,
        )

        self.assertEqual(response.status_code, 200)
        revoke_session.assert_called_once_with(raw_token)
        self.assertEqual(response.cookies["pi4_session"]["max-age"], 0)

    @patch("api.v1.auth.revoke_session")
    def test_logout_requires_csrf(self, revoke_session):
        self.client.cookies["pi4_session"] = "synthetic-session-token"

        response = self.client.post("/api/v1/auth/logout")

        self.assertEqual(response.status_code, 403)
        revoke_session.assert_not_called()


class UserSerializationTests(SimpleTestCase):
    @patch("api.v1.auth.CollaboratorPermission.objects.get")
    @patch("api.v1.auth.ClinicMembership.objects.get")
    @patch("api.v1.auth.UserRole.objects.get")
    def test_admin_has_full_backoffice_permissions(
        self,
        get_role,
        get_membership,
        get_permissions,
    ):
        get_role.return_value = SimpleNamespace(role_code="ADMIN")
        get_membership.side_effect = ClinicMembership.DoesNotExist

        result = serialize_user(synthetic_user())

        self.assertEqual(
            result["permissions"],
            {"canCreateOrders": True, "canCreateWorks": True},
        )
        get_permissions.assert_not_called()

    @patch("api.v1.auth.CollaboratorPermission.objects.get")
    @patch("api.v1.auth.ClinicMembership.objects.get")
    @patch("api.v1.auth.UserRole.objects.get")
    def test_collaborator_permissions_come_from_database(
        self,
        get_role,
        get_membership,
        get_permissions,
    ):
        get_role.return_value = SimpleNamespace(role_code="COLLABORATOR")
        get_membership.side_effect = ClinicMembership.DoesNotExist
        get_permissions.return_value = SimpleNamespace(
            can_create_orders=True,
            can_create_works=False,
        )

        result = serialize_user(synthetic_user())

        self.assertEqual(
            result["permissions"],
            {"canCreateOrders": True, "canCreateWorks": False},
        )

    @patch("api.v1.auth.ClinicMembership.objects.get")
    @patch("api.v1.auth.UserRole.objects.get")
    def test_clinic_without_membership_is_rejected(
        self,
        get_role,
        get_membership,
    ):
        get_role.return_value = SimpleNamespace(role_code="CLINIC")
        get_membership.side_effect = ClinicMembership.DoesNotExist

        self.assertIsNone(serialize_user(synthetic_user()))

    @patch("api.v1.auth.UserRole.objects.get")
    def test_unknown_role_is_rejected(self, get_role):
        get_role.return_value = SimpleNamespace(role_code="UNKNOWN")

        self.assertIsNone(serialize_user(synthetic_user()))
