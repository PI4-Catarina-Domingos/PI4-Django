import hashlib
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.contrib.auth.hashers import ScryptPasswordHasher, make_password
from django.test import SimpleTestCase, TestCase
from rest_framework.exceptions import AuthenticationFailed

from apps.accounts.auth_service import (
    LEGACY_SCRYPT_BLOCK_SIZE,
    LEGACY_SCRYPT_KEY_BYTES,
    LEGACY_SCRYPT_MAX_MEMORY,
    LEGACY_SCRYPT_PARALLELISM,
    LEGACY_SCRYPT_WORK_FACTOR,
    SESSION_DURATION,
    authenticate_credentials,
    create_session,
    revoke_session,
    verify_stored_password,
)
from apps.accounts.authentication import PI4TokenAuthentication
from apps.accounts.models import AuthSession, PI4User, UserRole


def make_legacy_hash(password):
    salt = bytes.fromhex("00112233445566778899aabbccddeeff")
    digest = hashlib.scrypt(
        password=password.encode("utf-8"),
        salt=salt,
        n=LEGACY_SCRYPT_WORK_FACTOR,
        r=LEGACY_SCRYPT_BLOCK_SIZE,
        p=LEGACY_SCRYPT_PARALLELISM,
        maxmem=LEGACY_SCRYPT_MAX_MEMORY,
        dklen=LEGACY_SCRYPT_KEY_BYTES,
    )
    return (
        f"scrypt${LEGACY_SCRYPT_WORK_FACTOR}"
        f"${LEGACY_SCRYPT_BLOCK_SIZE}"
        f"${LEGACY_SCRYPT_PARALLELISM}"
        f"${salt.hex()}${digest.hex()}"
    )


class PasswordVerificationTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.password = "Synthetic1!"
        cls.legacy_hash = make_legacy_hash(cls.password)

    def test_correct_password_with_legacy_hash(self):
        self.assertTrue(verify_stored_password(self.password, self.legacy_hash))

    def test_incorrect_password_with_legacy_hash(self):
        self.assertFalse(verify_stored_password("Wrong1!", self.legacy_hash))

    def test_native_django_scrypt_hash(self):
        encoded = ScryptPasswordHasher().encode(
            self.password,
            "synthetic-django-salt",
        )

        self.assertTrue(verify_stored_password(self.password, encoded))
        self.assertFalse(verify_stored_password("Wrong1!", encoded))

    def test_native_django_default_hash(self):
        encoded = make_password(self.password)

        self.assertTrue(verify_stored_password(self.password, encoded))
        self.assertFalse(verify_stored_password("Wrong1!", encoded))

    def test_invalid_or_malformed_hashes_are_rejected(self):
        malformed = (
            None,
            "",
            "unknown$hash",
            "scrypt$16384$8$1$bad$bad",
            "scrypt$16384$salt$8$not-an-integer$digest",
            "pbkdf2_sha256$not-an-integer$salt$digest",
        )

        for encoded in malformed:
            with self.subTest(encoded=encoded):
                self.assertFalse(verify_stored_password(self.password, encoded))

    @patch("apps.accounts.auth_service.hashlib.scrypt")
    def test_excessive_django_scrypt_parameters_are_rejected_before_kdf(
        self,
        scrypt,
    ):
        digest = "A" * 86 + "=="
        encoded = f"scrypt${2**20}$salt$8$1${digest}"

        self.assertFalse(verify_stored_password(self.password, encoded))
        scrypt.assert_not_called()


class CredentialAuthenticationTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.password = "Synthetic1!"
        cls.legacy_hash = make_legacy_hash(cls.password)

    @patch("apps.accounts.auth_service.PI4User.objects.get")
    def test_existing_active_user_authenticates(self, get_user):
        user = SimpleNamespace(active=True, password_hash=self.legacy_hash)
        get_user.return_value = user

        result = authenticate_credentials("  USER@EXAMPLE.TEST ", self.password)

        self.assertIs(result, user)
        get_user.assert_called_once_with(email="user@example.test")

    @patch("apps.accounts.auth_service.verify_stored_password")
    @patch("apps.accounts.auth_service.PI4User.objects.get")
    def test_nonexistent_user_is_rejected_with_dummy_verification(
        self,
        get_user,
        verify_password,
    ):
        get_user.side_effect = PI4User.DoesNotExist
        verify_password.return_value = False

        self.assertIsNone(
            authenticate_credentials("missing@example.test", self.password)
        )
        verify_password.assert_called_once()

    @patch("apps.accounts.auth_service.PI4User.objects.get")
    def test_inactive_user_is_rejected_even_with_correct_password(self, get_user):
        get_user.return_value = SimpleNamespace(
            active=False,
            password_hash=self.legacy_hash,
        )

        self.assertIsNone(
            authenticate_credentials("inactive@example.test", self.password)
        )


class SessionServiceTests(TestCase):
    @patch("apps.accounts.auth_service.AuthSession.objects.create")
    @patch("apps.accounts.auth_service.secrets.token_urlsafe")
    @patch("apps.accounts.auth_service.timezone.now")
    def test_create_session_stores_only_token_digest(
        self,
        now,
        token_urlsafe,
        create,
    ):
        instant = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
        raw_token = "synthetic-session-token"
        user = SimpleNamespace(pk="synthetic-user", active=True, password_hash="fixture")
        session = SimpleNamespace(id="synthetic-session")
        now.return_value = instant
        token_urlsafe.return_value = raw_token
        create.return_value = session

        with patch("apps.accounts.auth_service.PI4User.objects.select_for_update") as locked:
            locked.return_value.get.return_value = user
            result = create_session(user)

        self.assertEqual(result, (session, raw_token))
        values = create.call_args.kwargs
        self.assertEqual(
            values["token_hash"],
            hashlib.sha256(raw_token.encode("utf-8")).hexdigest(),
        )
        self.assertNotEqual(values["token_hash"], raw_token)
        self.assertEqual(values["expires_at"], instant + SESSION_DURATION)

    @patch("apps.accounts.auth_service.AuthSession.objects.filter")
    def test_logout_revokes_the_matching_session(self, session_filter):
        session_filter.return_value.update.return_value = 1
        raw_token = "synthetic-session-token"

        self.assertTrue(revoke_session(raw_token))
        session_filter.assert_called_once_with(
            token_hash=hashlib.sha256(raw_token.encode("utf-8")).hexdigest(),
            revoked_at__isnull=True,
        )


class TokenAuthenticationTests(SimpleTestCase):
    def setUp(self):
        self.backend = PI4TokenAuthentication()
        self.raw_token = "x" * 64
        self.request = SimpleNamespace(
            headers={"Authorization": f"Bearer {self.raw_token}"}
        )

    @patch("apps.accounts.authentication.UserRole.objects.get")
    @patch("apps.accounts.authentication.AuthSession.objects.select_related")
    def test_active_unexpired_session_is_authenticated(
        self,
        select_related,
        get_role,
    ):
        user = SimpleNamespace(
            id="synthetic-user",
            email="user@example.test",
            display_name="Synthetic User",
        )
        session = SimpleNamespace(user=user)
        queryset = MagicMock()
        queryset.filter.return_value.first.return_value = session
        select_related.return_value = queryset
        get_role.return_value = SimpleNamespace(role_code="ADMIN")

        authenticated_user, token = self.backend.authenticate(self.request)

        self.assertEqual(token, self.raw_token)
        self.assertIs(authenticated_user.user, user)
        filters = queryset.filter.call_args.kwargs
        self.assertTrue(filters["user__active"])
        self.assertTrue(filters["revoked_at__isnull"])
        self.assertIn("expires_at__gt", filters)

    @patch("apps.accounts.authentication.AuthSession.objects.select_related")
    def test_expired_or_revoked_session_is_rejected(self, select_related):
        queryset = MagicMock()
        queryset.filter.return_value.first.return_value = None
        select_related.return_value = queryset

        with self.assertRaises(AuthenticationFailed):
            self.backend.authenticate(self.request)

    @patch("apps.accounts.authentication.UserRole.objects.get")
    @patch("apps.accounts.authentication.AuthSession.objects.select_related")
    def test_session_without_role_is_rejected(self, select_related, get_role):
        queryset = MagicMock()
        queryset.filter.return_value.first.return_value = SimpleNamespace(
            user=SimpleNamespace()
        )
        select_related.return_value = queryset
        get_role.side_effect = UserRole.DoesNotExist

        with self.assertRaises(AuthenticationFailed):
            self.backend.authenticate(self.request)
