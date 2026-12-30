"""Only simulated S3 clients. No network or credential discovery."""
import hashlib
from datetime import datetime, timezone
from io import BytesIO
from unittest.mock import Mock, patch
from uuid import uuid4

from botocore.exceptions import ClientError, ReadTimeoutError
from django.test import SimpleTestCase, override_settings

from .storage import ObjectStore


@override_settings(
    PI4_STORAGE="r2", PI4_DB_TARGET="staging",
    PI4_R2_ENDPOINT="https://" + "a" * 32 + ".eu.r2.cloudflarestorage.com",
    PI4_R2={a: dict(bucket="demo-" + a, key=a, secret=a + "-fixture") for a in ("private", "site")},
)
class R2Tests(SimpleTestCase):
    def setUp(self):
        self.pk = uuid4()
        self.body = b"synthetic"
        self.sha = hashlib.sha256(self.body).hexdigest()
        self.private, self.site = Mock(), Mock()
        sdk = patch("boto3.client", side_effect=[self.private, self.site])
        self.sdk = sdk.start()
        self.addCleanup(sdk.stop)
        self.stores = [ObjectStore(a) for a in ("private", "site")]

    def test_same_uuid_uses_separate_clients_and_conditional_writes(self):
        for i, (store, client, area, mime) in enumerate(zip(
            self.stores, [self.private, self.site], ["private", "site"], ["application/pdf", "image/png"]
        )):
            cfg = self.sdk.call_args_list[i].kwargs
            self.assertEqual(cfg["aws_access_key_id"], area)
            self.assertEqual(cfg["aws_secret_access_key"], area + "-fixture")
            self.assertEqual(cfg["region_name"], "auto")
            self.assertTrue(cfg["endpoint_url"].endswith(".eu.r2.cloudflarestorage.com"))
            stream = BytesIO(self.body)
            stream.seek(3)
            store.put(self.pk, stream, len(self.body), self.sha, mime)
            self.assertEqual(stream.tell(), 0)
            target = dict(Bucket="demo-" + area, Key=self.pk.hex)
            client.put_object.assert_called_once_with(
                **target, Body=stream, ContentType=mime, ContentLength=len(self.body),
                Metadata={"sha256": self.sha}, IfNoneMatch="*")
            client.get_object.return_value = dict(Body=stream, ContentLength=len(self.body),
                                                   Metadata={"sha256": self.sha})
            with store.verified(self.pk, len(self.body), self.sha) as result:
                self.assertEqual(result.read(), self.body)
            self.assertTrue(stream.closed)
            client.get_object.assert_called_once_with(**target)
            store.discard(self.pk)
            client.delete_object.assert_called_once_with(**target)

    def test_invalid_objects_closed_before_delivery(self):
        size = len(self.body)
        for data, length, metadata in (
            (self.body, size, {}), (self.body, size, {"sha256": "0" * 64}),
            (self.body, size + 1, {"sha256": self.sha}), (self.body[:-1], size, {"sha256": self.sha}),
            (self.body + b"!", size, {"sha256": self.sha}), (self.body[::-1], size, {"sha256": self.sha}),
        ):
            stream = BytesIO(data)
            self.private.get_object.return_value = dict(Body=stream, ContentLength=length, Metadata=metadata)
            with self.subTest(length=length, data=data, metadata=metadata), self.assertRaises(OSError):
                self.stores[0].verified(self.pk, size, self.sha)
            self.assertTrue(stream.closed)

    def test_access_denied_collision_timeout_and_invalid_key_never_fall_back(self):
        store = self.stores[0]
        with self.assertRaises(ValueError):
            store.verified("../site", 1, self.sha)
        self.private.get_object.assert_not_called()
        for code in ("AccessDenied", "NoSuchKey"):
            self.private.get_object.side_effect = ClientError({"Error": {"Code": code}}, "GetObject")
            with self.assertRaisesRegex(OSError, "indisponível"):
                store.verified(self.pk, 1, self.sha)
        self.private.put_object.side_effect = ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        with self.assertRaises(OSError):
            store.put(self.pk, BytesIO(self.body), len(self.body), self.sha, "application/pdf")
        self.private.delete_object.assert_not_called()
        self.private.delete_object.side_effect = ReadTimeoutError(endpoint_url="https://invalid.test")
        with self.assertRaisesRegex(OSError, "indisponível"):
            store.discard(self.pk)
        self.assertFalse(self.site.mock_calls)

    def test_orphans_filter_by_age_uuid_and_area(self):
        pages = self.site.get_paginator.return_value.paginate
        pages.return_value = [{}, {"Contents": [
            dict(Key=key, LastModified=datetime.fromtimestamp(ts, timezone.utc))
            for key, ts in [(self.pk.hex, 1), (uuid4().hex, 2), ("other", 1)]
        ]}]
        self.assertEqual(list(self.stores[1].older_than(2)), [self.pk])
        pages.assert_called_once_with(Bucket="demo-site")
        self.assertFalse(self.private.mock_calls)
