import hashlib
import io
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
        client.get_object.return_value = {"ContentLength": len(data), "Body": io.BytesIO(data)}
        with store.verified(pk, len(data), digest) as stream:
            self.assertEqual(stream.read(), data)
        client.get_object.return_value = {"ContentLength": len(data), "Body": io.BytesIO(data[::-1])}
        with self.assertRaises(OSError):
            store.verified(pk, len(data), digest)
        site = ObjectStore("site")
        site.discard(pk)
        client.delete_object.assert_called_once_with(Bucket="pi4-site", Key=pk.hex)
        with self.settings(PI4_R2_ENDPOINT="http://example.test"), self.assertRaises(ImproperlyConfigured):
            validate_store()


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
