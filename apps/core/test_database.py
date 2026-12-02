from unittest.mock import MagicMock, patch

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import OperationalError
from django.test import SimpleTestCase, override_settings

from config.database import check_neon_connection, database_for_target
from config.test_runner import IsolatedTestRunner


class DatabaseTargetTests(SimpleTestCase):
    def setUp(self):
        self.env = {
            "NEON_DATABASE_URL": "postgresql://sample:fixture@ep-example.example.neon.tech/neondb?sslmode=require",
            "PI4_NEON_BRANCH_ID": "br-synthetic",
            "PI4_NEON_CA_FILE": "/ca/public.pem",
        }

    def test_test_command_uses_isolated_sqlite_and_ignores_neon_credentials(self):
        self.assertEqual(settings.PI4_DB_TARGET, "test")
        self.assertEqual(
            database_for_target(self.env, "test", "pi4"),
            {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"},
        )

    def test_local_rejects_remote_host(self):
        with self.assertRaises(ImproperlyConfigured):
            database_for_target({"PI4_DB_HOST": "example.test"}, "local", "pi4")

    def test_neon_enforces_certificate_verification_and_defaults_to_read_only(self):
        config = database_for_target(self.env, "neon", "pi4")

        self.assertEqual(config["NAME"], "neondb")
        self.assertEqual(config["OPTIONS"]["sslmode"], "verify-full")
        self.assertEqual(config["OPTIONS"]["sslrootcert"], "/ca/public.pem")
        self.assertEqual(config["OPTIONS"]["channel_binding"], "require")
        self.assertIn("default_transaction_read_only=on", config["OPTIONS"]["options"])

        config = database_for_target(
            {**self.env, "PI4_NEON_READ_ONLY": "false"}, "neon", "pi4"
        )
        self.assertEqual(config["OPTIONS"]["options"], "-c search_path=pi4,public")

    def test_neon_prefers_runtime_credential_over_owner_fallback(self):
        runtime = self.env["NEON_DATABASE_URL"].replace("sample:", "runtime:")
        config = database_for_target(
            {**self.env, "NEON_RUNTIME_DATABASE_URL": runtime}, "neon", "pi4"
        )
        self.assertEqual(config["USER"], "runtime")

    def test_neon_rejects_pooler_wrong_database_tls_downgrade_and_url_overrides(self):
        url = self.env["NEON_DATABASE_URL"]
        for invalid in (
            url.replace("ep-example.", "ep-example-pooler."),
            url.replace("/neondb?", "/other?"),
            url.replace("sslmode=require", "sslmode=disable"),
            url + "&options=unsafe-override",
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ImproperlyConfigured):
                database_for_target({**self.env, "NEON_DATABASE_URL": invalid}, "neon", "pi4")

    def test_neon_requires_explicit_branch_and_production_is_reserved(self):
        with self.assertRaises(ImproperlyConfigured):
            database_for_target({**self.env, "PI4_NEON_BRANCH_ID": ""}, "neon", "pi4")
        with self.assertRaises(ImproperlyConfigured):
            database_for_target(self.env, "production", "pi4")

    @override_settings(PI4_NEON_BRANCH_ID="br-synthetic")
    def test_branch_guard_rejects_another_branch_and_closes_connection(self):
        connection = MagicMock(alias="default")
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = ("neondb", "pi4", "br-other")

        with self.assertRaises(OperationalError):
            check_neon_connection(None, connection)
        connection.close.assert_called_once()

    def test_runner_refuses_a_postgres_database_before_django_sets_it_up(self):
        postgres = database_for_target(self.env, "neon", "pi4")
        with patch("config.test_runner.settings", DATABASES={"default": postgres}):
            with self.assertRaises(ImproperlyConfigured):
                IsolatedTestRunner().setup_databases()
