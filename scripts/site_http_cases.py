"""Loaded only in the disposable 015 cluster by test-core-postgres.py."""
import io
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from uuid import uuid4

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connections, connection, transaction, DatabaseError
from django.test import Client
from PIL import Image

from core_http_cases import CoreCases, send


class SiteCases(unittest.TestCase):
    def test_editor_publication_and_conflict(self):
        fixture = CoreCases("test_clinics_reports_and_scope")
        fixture.setUp()
        admin = fixture.client
        _, clinic = fixture.account("CLINIC", fixture.a)
        _, employee = fixture.account("COLLABORATOR")
        visitor = Client()
        path = "admin/site"
        public = "public/site"
        self.assertIsNone(send(visitor, "get", public))
        self.assertEqual(send(admin, "get", path)["version"], 0)
        send(visitor, "get", path, expected=401)
        for denied in (clinic, employee):
            send(denied, "get", path, expected=403)
            send(denied, "post", path, {"action": "publish", "version": 1}, 403)
        strict = Client(enforce_csrf_checks=True)
        strict.cookies.update(admin.cookies)
        send(strict, "post", path, {"action": "publish", "version": 1}, 403)
        self.assertEqual(strict.post("/api/v1/admin/site/media", {}).status_code, 403)

        def upload(content, name="example.png"):
            return admin.post("/api/v1/admin/site/media", {"file": SimpleUploadedFile(name, content)})

        for name in ("script.svg", "wrong.png", "fake.glb", "fake.mp4"):
            self.assertEqual(upload(b"<script>alert(1)</script>", name).status_code, 422)
        self.assertEqual(upload(b"x" * (4 * 1024 * 1024 + 1)).status_code, 413)
        image = io.BytesIO()
        Image.new("RGB", (4, 2), "white").save(image, format="PNG")
        result = upload(image.getvalue())
        self.assertEqual(result.status_code, 201)
        url = result.json()["data"]["url"]
        preview = url.replace("/public/media/", "/admin/site/media/")
        self.assertEqual(visitor.get(url).status_code, 404)
        self.assertEqual(clinic.get(preview).status_code, 403)
        self.assertEqual(admin.get(preview).status_code, 200)
        section = {"kind": "home", "title": "Início", "text": "Teste", "visible": True, "items": []}
        item = {"title": "Imagem", "link": "https://example.test", "text": "", "alt": "Teste",
                "media": url, "mediaKind": "image"}
        doc = {"name": "Teste", "logo": "", "seoTitle": "", "seoDescription": "",
               "sections": [section, {**section, "visible": False, "text": "Oculto", "items": [item]}]}
        for invalid in ({"link": "javascript:alert(1)"}, {"title": "<svg>"}, {"text": None},
                        {"media": "/api/v1/works/example"}, {"media": "/api/v1/public/media/" + str(uuid4())},
                        {"mediaKind": "model"}, {"other": "field"}):
            bad = deepcopy(doc)
            bad["sections"][1]["items"][0].update(invalid)
            send(admin, "post", path, {"action": "save", "content": bad, "version": 0}, 422)

        def save(_):
            try:
                client = Client()
                client.cookies.update(admin.cookies)
                return client.post("/api/v1/admin/site", {"action": "save", "version": 0, "content": doc},
                                   content_type="application/json").status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(save, range(2))), [200, 409])
        self.assertIsNone(send(visitor, "get", public))
        current = send(admin, "post", path, {"version": 1, "action": "publish"})
        self.assertEqual(current["publishedVersion"], 2)
        self.assertEqual(send(visitor, "get", public), {**doc, "sections": [section]})
        self.assertEqual(visitor.get(url).status_code, 404)
        next_doc = {**doc, "name": "Versão 2", "logo": url}
        send(admin, "post", path, {"version": 2, "action": "save", "content": next_doc})
        self.assertEqual(visitor.get(url).status_code, 404)
        send(admin, "post", path, {"version": 3, "action": "publish"})
        response = visitor.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertTrue(b"".join(response.streaming_content).startswith(b"\x89PNG"))
        self.assertEqual(send(admin, "get", path + "/revisions/1"), doc)
        state = send(admin, "post", path, {"version": 4, "action": "restore", "sourceVersion": 1})
        self.assertEqual(state["content"], doc)
        self.assertEqual(len(state["history"]), 5)
        self.assertEqual(send(visitor, "get", public)["name"], "Versão 2")
        send(admin, "post", path, {"version": 5, "action": "publish"})
        self.assertEqual(visitor.get(url).status_code, 404)
        for sql in ("UPDATE pi4.site_revisions SET version=42", "DELETE FROM pi4.site_media",
                    "SELECT * FROM pi4.access_events", "DELETE FROM pi4.access_events"):
            with self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(sql)
