from unittest.mock import MagicMock, patch

import certifi

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import OperationalError
from django.test import SimpleTestCase, override_settings

from config.database import NEON_DEVELOPMENT_BRANCH, NEON_RUNTIME_ROLE, check_neon_connection, database_for_target, workflow_allowed
from config.test_runner import IsolatedTestRunner


class DatabaseTargetTests(SimpleTestCase):
    def setUp(self):
        self.env = {
            "NEON_RUNTIME_DATABASE_URL": f"postgresql://{NEON_RUNTIME_ROLE}:fixture@ep-example.example.neon.tech/neondb?sslmode=require",
            "PI4_NEON_BRANCH_ID": NEON_DEVELOPMENT_BRANCH,
            "PI4_NEON_CA_FILE": "/ca/public.pem",
        }

    def test_workflow_requires_development_and_write_access(self):
        writable = {**self.env, "PI4_NEON_READ_ONLY": "false"}
        self.assertTrue(workflow_allowed(writable, "neon"))
        self.assertFalse(workflow_allowed(self.env, "neon"))
        self.assertFalse(workflow_allowed({**writable, "PI4_NEON_BRANCH_ID": "other"}, "neon"))
        self.assertFalse(workflow_allowed({**writable, "PI4_OPERATIONAL_WORKFLOW_ENABLED": "false"}, "neon"))
        self.assertFalse(workflow_allowed(writable, "test"))
        local = {"PI4_DB_NAME": "pi4_core_test", "PI4_OPERATIONAL_WORKFLOW_ENABLED": "true"}
        self.assertTrue(workflow_allowed(local, "local"))
        self.assertFalse(workflow_allowed({**local, "PI4_DB_NAME": "pi4_dev"}, "local"))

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
        self.assertEqual(config["OPTIONS"]["options"], "-c search_path=pg_catalog,pi4,pg_temp")

    def test_neon_persistent_ca_and_retired_preflight_path(self):
        for path in ("", "/tmp/PI4-neon-audit-test/node-roots.pem"):
            options = database_for_target({**self.env, "PI4_NEON_CA_FILE": path}, "neon", "pi4")["OPTIONS"]
            self.assertEqual(options["sslrootcert"], certifi.where())
            self.assertEqual(options["sslmode"], "verify-full")
            self.assertEqual(options["channel_binding"], "require")

    def test_neon_never_falls_back_to_owner(self):
        runtime = self.env["NEON_RUNTIME_DATABASE_URL"]
        owner = runtime.replace(f"{NEON_RUNTIME_ROLE}:", "neondb_owner:")
        for invalid in ("", owner):
            with self.subTest(runtime_present=bool(invalid)), self.assertRaises(ImproperlyConfigured):
                database_for_target(
                    {**self.env, "NEON_DATABASE_URL": owner, "NEON_RUNTIME_DATABASE_URL": invalid},
                    "neon",
                    "pi4",
                )
        self.assertEqual(database_for_target(self.env, "neon", "pi4")["USER"], NEON_RUNTIME_ROLE)

    def test_neon_rejects_pooler_wrong_database_tls_downgrade_and_url_overrides(self):
        url = self.env["NEON_RUNTIME_DATABASE_URL"]
        for invalid in (
            url.replace("ep-example.", "ep-example-pooler."),
            url.replace("/neondb?", "/other?"),
            url.replace("sslmode=require", "sslmode=disable"),
            url + "&options=unsafe-override",
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ImproperlyConfigured):
                database_for_target({**self.env, "NEON_RUNTIME_DATABASE_URL": invalid}, "neon", "pi4")

    def test_neon_requires_explicit_branch_and_production_is_reserved(self):
        with self.assertRaises(ImproperlyConfigured):
            database_for_target({**self.env, "PI4_NEON_BRANCH_ID": ""}, "neon", "pi4")
        with self.assertRaises(ImproperlyConfigured):
            database_for_target(self.env, "production", "pi4")

    @override_settings(PI4_NEON_BRANCH_ID=NEON_DEVELOPMENT_BRANCH)
    def test_connection_guard_requires_branch_schema_and_runtime_identity(self):
        for branch, role, schema in (
            ("br-other", NEON_RUNTIME_ROLE, True),
            (NEON_DEVELOPMENT_BRANCH, "neondb_owner", True),
            (NEON_DEVELOPMENT_BRANCH, NEON_RUNTIME_ROLE, False),
        ):
            connection = MagicMock(alias="default")
            cursor = connection.cursor.return_value.__enter__.return_value
            cursor.fetchone.return_value = ("neondb", branch, role, schema)
            with self.assertRaises(OperationalError):
                check_neon_connection(None, connection)
            connection.close.assert_called_once()

    def test_runner_refuses_a_postgres_database_before_django_sets_it_up(self):
        postgres = database_for_target(self.env, "neon", "pi4")
        with patch("config.test_runner.settings", DATABASES={"default": postgres}):
            with self.assertRaises(ImproperlyConfigured):
                IsolatedTestRunner().setup_databases()
