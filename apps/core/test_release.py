import hashlib
import io
import os
import runpy
import tempfile
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings
from django.test.client import RequestFactory

from config.database import database_for_target, workflow_allowed, NEON_DEVELOPMENT_BRANCH
from config.guards import ApiGuards
from django.http import HttpResponse
from dotenv import dotenv_values

from .storage import ObjectStore, validate_store


class StorageTests(SimpleTestCase):
    def test_local_isolation_traversal_and_integrity(self):
        with tempfile.TemporaryDirectory() as temp, self.settings(
                PI4_PRIVATE_DOCUMENT_ROOT=Path(temp) / "private", PI4_SITE_ROOT=Path(temp) / "site"):
            data = b"synthetic"
            private, site = ObjectStore("private"), ObjectStore("site")
            pk = uuid4()
            digest = hashlib.sha256(data).hexdigest()
            private.put(pk, io.BytesIO(data), len(data), digest, "application/pdf")
            with private.verified(pk, len(data), digest) as content:
                self.assertEqual(content.read(), data)
            with self.assertRaises(OSError):
                private.verified(pk, len(data), "0" * 64)
            with self.assertRaises(OSError):
                site.verified(pk, len(data), digest)
            with self.assertRaises(ValueError):
                private.discard("../file")
            with self.settings(PI4_SITE_ROOT=private.root / "sub"), self.assertRaises(ImproperlyConfigured):
                validate_store()
            self.assertEqual(list(private.older_than(float("inf"))), [pk])
            private.discard(pk)
            self.assertEqual(list(private.older_than(float("inf"))), [])

    @override_settings(PI4_STORAGE="r2", PI4_R2_ENDPOINT="https://" + "a" * 32 + ".r2.cloudflarestorage.com",
                       PI4_R2={a: dict(key=a, secret="fixture", bucket="pi4-" + a) for a in ("site", "private")})
    @patch("boto3.client")
    def test_r2_contract(self, sdk):
        store = ObjectStore("private")
        client = sdk.return_value
        pk = uuid4()
        data = b"synthetic"
        digest = hashlib.sha256(data).hexdigest()
        store.put(pk, io.BytesIO(data), len(data), digest, "application/pdf")
        self.assertEqual(client.put_object.call_args.kwargs["Key"], pk.hex)
        self.assertEqual(client.put_object.call_args.kwargs["Bucket"], "pi4-private")
        self.assertEqual(client.put_object.call_args.kwargs["IfNoneMatch"], "*")
        client.get_object.return_value = {"ContentLength": len(data), "Body": io.BytesIO(data),
                                          "Metadata": {"sha256": digest}}
        with store.verified(pk, len(data), digest) as stream:
            self.assertEqual(stream.read(), data)
        client.get_object.return_value = {"ContentLength": len(data), "Body": io.BytesIO(data[::-1]),
                                          "Metadata": {"sha256": digest}}
        with self.assertRaises(OSError):
            store.verified(pk, len(data), digest)
        site = ObjectStore("site")
        site.discard(pk)
        client.delete_object.assert_called_once_with(Bucket="pi4-site", Key=pk.hex)
        with self.settings(PI4_R2_ENDPOINT="http://example.test"), self.assertRaises(ImproperlyConfigured):
            validate_store()


class RenderDeploymentTests(SimpleTestCase):
    root = Path(__file__).resolve().parents[2]

    def setUp(self):
        self.env = dict(dotenv_values(self.root / "staging.env.example", interpolate=False))
        self.env.update(
            RENDER="true",
            DJANGO_SECRET_KEY="synthetic-staging-test-0123456789-" * 2,
            PI4_STAGING_DATABASE_URL=(
                "postgresql://pi4_runtime_staging:fixture%40test@ep-example.test.neon.tech:5432/"
                "neondb?sslmode=verify-full&channel_binding=require"
            ),
            PI4_R2_ENDPOINT="https://" + "a" * 32 + ".eu.r2.cloudflarestorage.com",
            PI4_R2_PRIVATE_KEY="private-test", PI4_R2_PRIVATE_SECRET="private-fixture",
            PI4_R2_SITE_KEY="site-test", PI4_R2_SITE_SECRET="site-fixture",
        )

    def staging_settings(self, **changes):
        # Exercise the real startup checks without replacing the test runner's SQLite connection.
        with patch.dict(os.environ, {**self.env, **changes}, clear=True):
            return runpy.run_path(str(self.root / "config/settings.py"), run_name="config._staging_test")

    @patch("api.v1.health.connection")
    def test_https_proxy_redirect_and_hsts(self, connection):
        cfg = self.staging_settings()
        host = self.env["DJANGO_ALLOWED_HOSTS"]
        self.assertTrue(cfg["SESSION_COOKIE_SECURE"] and cfg["CSRF_COOKIE_SECURE"])
        self.assertTrue(cfg["CSRF_COOKIE_HTTPONLY"])
        self.assertFalse(cfg["PI4_ODONTOGRAM_WRITES_ENABLED"])
        self.assertFalse(cfg["PI4_OPERATIONAL_WORKFLOW_ENABLED"])
        with self.settings(**{k: v for k, v in cfg.items() if k.startswith("SECURE_")},
                           ALLOWED_HOSTS=cfg["ALLOWED_HOSTS"], PI4_DB_TARGET="staging"):
            for headers in ({}, {"HTTP_X_FORWARDED_PROTO": "http"}):
                response = self.client.get("/api/health", HTTP_HOST=host, **headers)
                self.assertEqual(response.status_code, 301)
                self.assertEqual(response["Location"], f"https://{host}/api/health")
            connection.cursor.assert_not_called()
            response = self.client.get("/api/health", HTTP_HOST=host, HTTP_X_FORWARDED_PROTO="https")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"status": "ok", "database": "up", "environment": "neon-staging"})
            self.assertEqual(response["Strict-Transport-Security"], "max-age=3600; includeSubDomains; preload")
            self.assertEqual(self.client.get("/api/health", HTTP_HOST="invalid.test",
                                             HTTP_X_FORWARDED_PROTO="https").status_code, 400)

    def test_render_rejects_unsafe_settings(self):
        for key, value in (
            ("PI4_DB_TARGET", "local"), ("DJANGO_DEBUG", "true"), ("DJANGO_SECRET_KEY", ""),
            ("DJANGO_ALLOWED_HOSTS", "*"), ("DJANGO_CSRF_TRUSTED_ORIGINS", "http://example.test"),
            ("PI4_ODONTOGRAM_WRITES_ENABLED", "true"), ("PI4_STORAGE", "local"),
        ):
            with self.subTest(key=key), self.assertRaisesRegex(ImproperlyConfigured, key):
                self.staging_settings(**{key: value})

    def test_staging_database_contract_and_safe_errors(self):
        db = self.staging_settings()["DATABASES"]["default"]
        self.assertEqual((db["USER"], db["NAME"], db["PORT"]), ("pi4_runtime_staging", "neondb", "5432"))
        self.assertEqual(db["OPTIONS"]["options"], "-c search_path=pg_catalog,pi4,pg_temp")
        self.assertEqual(db["OPTIONS"]["sslmode"], "verify-full")
        self.assertEqual(db["OPTIONS"]["channel_binding"], "require")
        uri = self.env["PI4_STAGING_DATABASE_URL"]
        for old, new in (("ep-example", "ep-example-pooler"), ("neondb", "postgres"),
                         ("pi4_runtime_staging", "neondb_owner"), ("verify-full", "disable"),
                         ("require", "disable"), ("%40", "%ZZ"), ("require", "require&options=unsafe")):
            with self.subTest(old=old), self.assertRaisesRegex(ImproperlyConfigured, "PI4_STAGING_DATABASE_URL") as err:
                self.staging_settings(PI4_STAGING_DATABASE_URL=uri.replace(old, new))
            self.assertNotIn("fixture", str(err.exception))

    def test_staging_r2_requires_eu_and_separate_credentials(self):
        def validate(**changes):
            cfg = self.staging_settings(**changes)
            with self.settings(PI4_DB_TARGET="staging", PI4_STORAGE=cfg["PI4_STORAGE"],
                               PI4_R2_ENDPOINT=cfg["PI4_R2_ENDPOINT"], PI4_R2=cfg["PI4_R2"]):
                validate_store()

        validate()
        for key in ("BUCKET", "KEY", "SECRET"):
            with self.subTest(key=key), self.assertRaises(ImproperlyConfigured):
                validate(**{f"PI4_R2_SITE_{key}": self.env[f"PI4_R2_PRIVATE_{key}"]})
        with self.assertRaises(ImproperlyConfigured):
            validate(PI4_R2_ENDPOINT=self.env["PI4_R2_ENDPOINT"].replace(".eu.", "."))


class StagingTests(SimpleTestCase):
    def test_staging_role_and_branch_are_explicit(self):
        branch = "br-isolated-test"
        env = dict(PI4_NEON_BRANCH_ID=branch, PI4_APPROVED_STAGING_BRANCH=branch,
                   PI4_OPERATIONAL_WORKFLOW_ENABLED="true", PI4_NEON_READ_ONLY="false",
                   PI4_STAGING_DATABASE_URL="postgresql://pi4_runtime_staging:fixture@ep-test.test.neon.tech/neondb")
        self.assertTrue(workflow_allowed(env, "staging"))
        self.assertEqual(database_for_target(env, "staging", "pi4")["OPTIONS"]["sslmode"], "verify-full")
        for changed in (dict(PI4_NEON_BRANCH_ID="br-other-test"),
                        dict(PI4_NEON_BRANCH_ID=NEON_DEVELOPMENT_BRANCH, PI4_APPROVED_STAGING_BRANCH=NEON_DEVELOPMENT_BRANCH),
                        dict(PI4_STAGING_DATABASE_URL=env["PI4_STAGING_DATABASE_URL"].replace("staging", "development"))):
            with self.assertRaises(ImproperlyConfigured):
                database_for_target({**env, **changed}, "staging", "pi4")

    @override_settings(PI4_LOGIN_LIMIT=2)
    def test_shared_login_budget(self):
        cache.clear()
        self.addCleanup(cache.clear)
        guarded = ApiGuards(lambda _: HttpResponse())
        for suffix, code in (("login", 200), ("mobile/login", 200), ("login", 429)):
            response = guarded(RequestFactory().post("/api/v1/auth/" + suffix, {"email": "Test@example.test"},
                                                     content_type="application/json"))
            self.assertEqual(response.status_code, code)
            self.assertIn("no-store", response.headers["Cache-Control"])
