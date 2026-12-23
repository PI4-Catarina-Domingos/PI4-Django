"""Only loaded by test-core-postgres.py after checking the disposable database."""
import unittest
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from django.conf import settings
from django.db import connection, connections
from django.test import Client
from django.utils import timezone

from apps.accounts.auth_service import create_session, hash_legacy_password
from apps.accounts.models import ClinicMembership, PI4User, UserRole
from apps.collaborators.models import CollaboratorPermission

BASE = "/api/v1/"
ORDER = {"doctor": {"name": "Dra. Teste"}, "patient": {"name": "Teste A"}}


def send(client, verb, path, body=None, expected=200, **headers):
    response = getattr(client, verb)(BASE + path, body, content_type="application/json", **headers)
    assert response.status_code == expected, (path, response.status_code, response.content[:200])
    return response.json().get("data") if expected < 400 else response


class CoreCases(unittest.TestCase):
    def account(self, role, clinic=None):
        user = PI4User.objects.create(id=uuid4(), display_name="Sintético", email=f"{uuid4()}@example.test",
                                     active=True, created_at=timezone.now(), password_hash=self.password)
        UserRole.objects.create(user=user, role_code=role)
        if clinic:
            ClinicMembership.objects.create(user=user, clinic_id=clinic)
        client = Client()
        client.cookies["pi4_session"] = create_session(user)[1]
        return user, client

    def setUp(self):
        self.password = hash_legacy_password("Synthetic!Password2026")
        self.admin, self.client = self.account("ADMIN")
        self.a, self.b = [self.post("clinics", {"name": name})["id"] for name in ("Alfa", "Beta")]

    def post(self, path, body, expected=201):
        return send(self.client, "post", path, body, expected)

    def test_clinics_reports_and_scope(self):
        user, other = self.account("CLINIC", self.a)
        self.account("CLINIC", self.a)
        send(self.client, "patch", "clinics/" + self.a, {"address": "Rua A", "nif": "123456789"})
        self.post("clinics", {"name": "Duplicada", "nif": "123456789"}, 409)
        self.post("clinics", {"name": "  "}, 422)
        kind = self.post("work-types", {"name": "Coroa", "stages": ["Etapa"]})
        order = self.post("orders", {**ORDER, "clinicId": self.a, "works": [{"workTypeId": kind["id"]}]})
        foreign = self.post("orders", {**ORDER, "clinicId": self.b})
        self.assertEqual(len(send(other, "get", "clinics")), 1)
        for url in ("clinics/" + self.b, "clinics/reports?clinicId=" + self.b, "orders/" + foreign["id"],
                    "orders?clinicId=" + self.b, "patients/" + foreign["id"]):
            send(other, "get", url, expected=404)
        for url in ("admin/audit", "dashboard", "work-types", "admin/works"):
            send(other, "get", url, expected=403)
        send(other, "post", "orders", ORDER, 403)
        for index in range(2):
            self.post("admin/doctors", {
                "name": f"Médico associado {index}",
                "email": f"doctor-{index}@example.test",
                "phone": "210000000",
                "licenseNumber": f"LICENSE-{index}",
                "specialty": "Teste",
                "clinicIds": [self.a],
            })
        path = "clinic/doctors"
        _, clinic_b = self.account("CLINIC", self.b)
        self.assertEqual(send(clinic_b, "get", path), [])
        directory = send(other, "get", path + "?q=teste&limit=1&cursor=1")
        self.assertEqual(len(directory), 1)
        self.assertEqual(set(directory[0]), {"id", "name", "specialty", "active"})
        self.assertEqual(directory[0]["name"], "Médico associado 1")
        send(other, "get", path + "?clinicId=" + self.b, expected=422)
        send(self.client, "get", path, expected=403)
        send(other, "post", path, {}, 405)
        send(other, "patch", "clinics/" + self.a, {"active": False}, 403)
        report = send(other, "get", "clinics/reports?from=2020-01-01")
        self.assertEqual(len(report["summary"]), 1)
        self.assertEqual(report["summary"][0]["totalWorks"], 1)
        self.assertEqual(report["summary"][0]["distinctDoctors"], 2)
        self.assertEqual(report["byWorkType"][0]["workType"], "Coroa")
        self.assertEqual(report["monthly"][0]["totalOrders"], 1)
        self.assertEqual(len(send(other, "get", "patients")), 1)
        self.assertEqual(send(other, "get", "patients/" + order["id"])["orderId"], order["id"])
        self.assertNotIn("stages", send(other, "get", "orders/" + order["id"])["works"][0])
        bearer = {"HTTP_AUTHORIZATION": "Bearer " + create_session(user, mobile=True)[1]}
        legacy = f"clinics/{self.a}/orders"
        self.assertEqual(send(other, "get", legacy)[0]["id"], order["id"])
        send(other, "get", f"clinics/{self.b}/orders", expected=403)
        send(other, "get", legacy, expected=403, **bearer)
        send(other, "get", "orders", expected=403, **bearer)
        self.assertEqual(len(send(Client(), "get", "orders", **bearer)), 1)
        send(Client(), "get", path, expected=403, **bearer)
        send(self.client, "patch", "admin/doctors/" + directory[0]["id"], {"active": False})
        self.assertEqual(len(send(other, "get", path)), 1)
        send(self.client, "patch", "clinics/" + self.a, {"active": False})
        send(other, "get", "orders", expected=403)
        send(other, "get", legacy, expected=403)
        send(other, "get", path, expected=403)
        send(Client(), "get", "mobile/clinic/patients", expected=403, **bearer)

    def test_catalog_snapshots_pagination_and_order_commands(self):
        kind = self.post("work-types", {"name": "Original", "stages": ["A", "B"]})
        path = "work-types/" + kind["id"]
        self.assertEqual(send(self.client, "get", path)["name"], "Original")
        order = self.post("orders", ORDER)
        url = "orders/" + order["id"]
        send(self.client, "patch", url, {"clinicId": self.a})
        send(self.client, "patch", url, {"clinicId": self.b}, 409)
        work = self.post(url + "/works", {"workTypeId": kind["id"]})
        send(self.client, "patch", path, {"name": "Nova", "stages": ["Outra"], "active": False})
        self.post(url + "/works", {"workTypeId": kind["id"]}, 422)
        self.assertEqual(send(self.client, "get", url)["works"], [work])
        self.assertEqual(send(self.client, "get", "admin/works?orderId=" + order["id"])[0]["stageCount"], 2)
        enabled = settings.PI4_OPERATIONAL_WORKFLOW_ENABLED
        send(self.client, "patch", url + "/status", {"status": "Aceite"}, 409 if enabled else 503)
        if enabled:
            for status in ("Por aceitar", "Aceite"):
                send(self.client, "patch", url + "/status", {"status": status})
            send(self.client, "patch", url + "/status", {"status": "Em processamento"}, 409)
            self.assertEqual(send(self.client, "get", url)["status"], "Aceite")
        self.assertGreater(send(self.client, "get", "dashboard")["orders"], 0)
        send(self.client, "get", "orders?limit=-1", expected=422)
        self.assertEqual(len(send(self.client, "get", "orders?q=Teste&limit=1&sort=-createdAt")), 1)
        response = self.client.get(BASE + "clinics?limit=1").json()
        self.assertEqual(response["page"]["nextCursor"], "1")
        self.assertNotEqual(response["data"], send(self.client, "get", "clinics?limit=1&cursor=1"))

    def test_permissions_rollback_and_sessions(self):
        user, collaborator = self.account("COLLABORATOR")
        perm = CollaboratorPermission.objects.create(user=user, can_create_orders=True, can_create_works=False)
        kind = self.post("work-types", {"name": "Catálogo", "stages": ["Uma"]})
        ref = {"workTypeId": kind["id"]}
        send(collaborator, "get", "orders", expected=403)
        send(collaborator, "post", "orders", {**ORDER, "works": [ref]}, 403)
        order = send(collaborator, "post", "orders", ORDER, 201)
        url = "orders/" + order["id"] + "/works"
        send(collaborator, "post", url, ref, 403)
        perm.can_create_orders, perm.can_create_works = False, True
        perm.save()
        send(collaborator, "post", "orders", ORDER, 403)
        send(collaborator, "post", url, ref, 201)
        token = create_session(user, mobile=True)[1]
        send(self.client, "post", f"admin/users/{user.pk}/sessions/revoke", {})
        send(collaborator, "get", "work-types", expected=401)
        send(Client(), "get", "auth/mobile/session", expected=401, HTTP_AUTHORIZATION="Bearer " + token)
        events = send(self.client, "get", f"admin/audit?entityId={user.id}&operation=SESSIONS_REVOKE")
        self.assertEqual(len(events), 1)
        self.assertEqual(send(self.client, "get", "admin/audit/" + events[0]["id"]), events[0])
        with connection.cursor() as cur:
            cur.execute("INSERT INTO pi4.work_types(id,name) VALUES(gen_random_uuid(),'Inválido') RETURNING id")
            invalid = str(cur.fetchone()[0])
        before = send(self.client, "get", "dashboard")
        self.post("orders", {**ORDER, "works": [ref, {"workTypeId": invalid}]}, 409)
        self.assertEqual(before, send(self.client, "get", "dashboard"))

    def test_mobile_sync_scope_delta_and_pagination(self):
        from unittest.mock import patch
        actor, _ = self.account("CLINIC", self.a)
        headers = {"HTTP_AUTHORIZATION": "Bearer " + create_session(actor, mobile=True)[1]}
        client = Client(enforce_csrf_checks=True)

        def sync(payload, status=200):
            return send(client, "post", "mobile/sync", payload, status, **headers)

        send(self.client, "post", "mobile/sync", {}, 403)
        self.post("orders", {**ORDER, "clinicId": self.b})
        self.assertEqual(sync({})["ids"], [])
        pk = self.post("orders", {**ORDER, "clinicId": self.a})["id"]
        result = sync({})
        self.assertEqual(result["ids"], [pk])
        self.assertEqual(set(result["changes"][0]), {"id", "status", "createdAt", "workCount"})
        self.assertTrue(sync({"since": result["cursor"]})["unchanged"])
        with patch("api.v1.mobile_sync.PAGE", 1):
            self.post("orders", {**ORDER, "clinicId": self.a})
            first = sync({})
            self.assertEqual(first["next"], 1)
            sync({"offset": 1, "snapshot": result["cursor"]}, 409)
            page = sync({"offset": 1, "snapshot": first["cursor"], "known": result["versions"]})
            self.assertEqual(page["ids"], [pk])
            self.assertEqual(page["changes"], [])
        sync({"clinicId": self.b}, 422)
        send(client, "get", f"mobile/receipts/{uuid4()}", expected=403, **headers)

        collaborator, _ = self.account("COLLABORATOR")
        bearer = {"HTTP_AUTHORIZATION": "Bearer " + create_session(collaborator, mobile=True)[1]}
        # A fresh account has no eligibility. Schema 010 also lacks the workflow tables.
        self.assertEqual(send(client, "post", "mobile/sync", {}, **bearer)["ids"], [])
        send(client, "get", f"mobile/receipts/{uuid4()}",
             expected=403 if settings.PI4_OPERATIONAL_WORKFLOW_ENABLED else 503, **bearer)

    def test_auth_clinic_compatibility_and_reports(self):
        user, clinic = self.account("CLINIC", self.a)
        admin_path = "auth/clinics/"
        mobile_path = "auth/mobile/clinics/"
        bearer = {"HTTP_AUTHORIZATION": "Bearer " + create_session(user, mobile=True)[1]}
        for client, path, headers in ((clinic, admin_path, {}), (Client(), mobile_path, bearer)):
            self.assertEqual(send(client, "get", path + self.a, **headers), {"id": self.a, "name": "Alfa"})
            send(client, "get", path + self.b, expected=404, **headers)
        send(clinic, "get", mobile_path + self.a, expected=401)
        send(Client(), "get", admin_path + self.a, expected=401, **bearer)
        send(self.client, "get", "clinics/reports?from=2020-03-20T14:00:00Z&to=2031-04-04")
        send(self.client, "get", "clinics/reports?to=2025-01-01&from=2026-01-01", expected=422)
        send(self.client, "get", "orders?limit=2&limit=1", expected=422)

    def test_disabled_module_and_audit_failure(self):
        from unittest.mock import patch
        from django.db import DatabaseError
        with patch("api.v1.core_http.installed", return_value=False):
            for path in ("orders", "dashboard", "work-types", "admin/works"):
                send(self.client, "get", path, expected=503)
        before = send(self.client, "get", "dashboard")
        with patch("api.v1.core_http.AdminAuditEvent.objects.create", side_effect=DatabaseError):
            self.post("orders", ORDER, 503)
        self.assertEqual(before, send(self.client, "get", "dashboard"))

    def test_csrf_and_concurrent_association(self):
        client = Client(enforce_csrf_checks=True)
        client.cookies = self.client.cookies
        send(client, "post", "orders", ORDER, 403)
        csrf = client.get(BASE + "auth/csrf").json()["csrfToken"]
        pk = send(client, "post", "orders", ORDER, 201, HTTP_X_CSRFTOKEN=csrf)["id"]
        self.post("orders", {"doctor": {"name": ""}}, 422)
        self.post("orders", {**ORDER, "status": "Aceite"}, 422)
        send(Client(), "get", "orders", expected=401)

        def associate(clinic):
            try:
                local = Client()
                local.cookies = self.client.cookies.copy()
                return local.patch(BASE + "orders/" + pk, {"clinicId": clinic},
                                   content_type="application/json").status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(associate, (self.a, self.b))), [200, 409])


    def test_operational_guards_and_patient_history(self):
        enabled = settings.PI4_OPERATIONAL_WORKFLOW_ENABLED
        _, clinic = self.account("CLINIC", self.a)
        _, other = self.account("CLINIC", self.b)
        self.assertEqual(send(self.client, "get", "operations/capabilities"),
                         {"patientRecords": enabled, "workflow": enabled})
        self.assertFalse(send(clinic, "get", "operations/capabilities")["workflow"])
        send(clinic, "get", "admin/eligibilities", expected=403)
        body = {"name": "Homónimo", "clinicId": self.a}
        send(clinic, "post", "patient-records", body, 403)
        if not enabled:
            self.post("patient-records", body, 503)
            send(self.client, "get", "admin/eligibilities", expected=503)
            return
        first, second = [self.post("patient-records", body) for _ in range(2)]
        self.assertNotEqual(first["id"], second["id"])
        path = "patient-records/" + first["id"]
        send(other, "get", path, expected=404)
        send(other, "get", "patient-records?clinicId=" + self.a, expected=404)
        send(clinic, "patch", path, {"active": False, "expectedRevision": 1}, 403)
        data = {**ORDER, "clinicId": self.a, "patient": {"id": first["id"]}}
        self.post("orders", {**data, "clinicId": self.b}, 404)
        order = self.post("orders", data)
        self.assertEqual(order["patient"], {"name": "Homónimo", "id": first["id"]})
        update = {"name": "Retificado", "expectedRevision": 1}
        send(self.client, "patch", path, update)
        send(self.client, "patch", path, update, 409)
        self.assertEqual(send(clinic, "get", path)["name"], "Retificado")
        self.assertEqual(send(clinic, "get", "orders/" + order["id"])["patient"]["name"], "Homónimo")
        self.assertEqual(send(clinic, "get", "orders?patientId=" + second["id"]), [])
        self.assertEqual(len(send(clinic, "get", "orders?patientId=" + first["id"])), 1)
        send(self.client, "patch", path, {"active": False, "expectedRevision": 2})
        self.post("orders", data, 404)
        self.assertEqual(len(send(clinic, "get", "patient-records?active=true&q=Hom")), 1)

    def test_runtime_acceptance_collaboration_and_concurrent_completion(self):
        if not settings.PI4_OPERATIONAL_WORKFLOW_ENABLED:
            self.assertFalse(send(self.client, "get", "operations/capabilities")["workflow"])
            return
        from django.core.files.uploadedfile import SimpleUploadedFile
        from pathlib import Path
        from threading import Barrier
        from unittest.mock import patch
        from django.db import DatabaseError

        user, _ = self.account("COLLABORATOR")
        recipient, _ = self.account("COLLABORATOR")
        _, clinic = self.account("CLINIC", self.a)
        auth = {"HTTP_AUTHORIZATION": "Bearer " + create_session(user, mobile=True)[1]}
        mobile = Client(enforce_csrf_checks=True)
        self.assertFalse(send(mobile, "get", "works/capabilities", **auth)["available"])
        for person in (user, recipient):
            send(self.client, "patch", f"admin/eligibilities/{person.id}", {"active": True})
        page = self.client.get(BASE + "admin/eligibilities?eligible=true&limit=1&q=Sint").json()
        self.assertTrue(page["page"]["hasMore"])
        self.assertTrue(page["data"][0]["eligible"])
        send(self.client, "get", "admin/eligibilities?eligible=0", expected=422)
        send(self.client, "post", "admin/eligibilities", {}, 405)
        self.assertTrue(send(mobile, "get", "works/capabilities", **auth)["available"])
        send(self.client, "patch", f"admin/eligibilities/{self.admin.id}", {"active": True}, 404)
        kind = self.post("work-types", {"name": "Tipo", "stages": ["Única"]})
        order = self.post("orders", {**ORDER, "clinicId": self.a})
        url = "orders/" + order["id"]
        send(self.client, "patch", url + "/status", {"status": "Por aceitar"})
        accept = {"status": "Aceite"}
        send(self.client, "patch", url + "/status", accept, 409)
        self.assertEqual(send(self.client, "get", url)["status"], "Por aceitar")
        works = [self.post(url + "/works", {"workTypeId": kind["id"]}) for _ in range(2)]
        with patch("api.v1.orders.audit", side_effect=DatabaseError):
            send(self.client, "patch", url + "/status", accept, 503)
        self.assertEqual(send(self.client, "get", url)["status"], "Por aceitar")
        send(self.client, "patch", url + "/status", accept)
        send(self.client, "patch", url + "/status", accept, 409)
        self.post(url + "/works", {"workTypeId": kind["id"]}, 409)
        commands = []
        for work in works:
            base = "works/" + work["id"]
            for suffix in ("", "/stages", "/executions", "/events", "/notes", "/documents"):
                send(clinic, "get", base + suffix, expected=403)
            execution, = send(self.client, "get", base + "/executions")
            path = base + "/execution-commands"
            cmd = {"action": "CLAIM", "executionId": execution["id"], "expectedRevision": 1}
            send(mobile, "post", path, {**cmd, "action": []}, 422, **auth)
            key = str(uuid4())
            send(mobile, "post", path, cmd, HTTP_IDEMPOTENCY_KEY=key, **auth)
            send(mobile, "post", path, cmd, 409, HTTP_IDEMPOTENCY_KEY=key, **auth)
            receipt = send(mobile, "get", "mobile/receipts/" + key, **auth)
            self.assertEqual(receipt, {"action": "CLAIM", "workId": base.split("/")[1]})
            other_auth = {"HTTP_AUTHORIZATION": "Bearer " + create_session(recipient, mobile=True)[1]}
            self.assertIsNone(send(mobile, "get", "mobile/receipts/" + key, **other_auth))
            rows = send(mobile, "post", "mobile/sync", {}, **auth)["changes"]
            self.assertTrue(any(r["id"] == receipt["workId"] and r["mine"] for r in rows))
            send(mobile, "post", path, cmd, 409, **auth)
            people = send(mobile, "get", base, **auth)["recipients"]
            self.assertIn(str(recipient.id), {p["id"] for p in people})
            self.assertNotIn(str(user.id), {p["id"] for p in people})
            send(mobile, "post", path, {**cmd, "action": "START", "expectedRevision": 2}, **auth)
            send(mobile, "post", path, {**cmd, "action": "COMPLETE", "expectedRevision": 3}, 422, **auth)
            commands.append((path, {**cmd, "action": "COMPLETE", "expectedRevision": 3, "nextStageId": None}))

        send(self.client, "patch", f"admin/eligibilities/{user.id}", {"active": False}, 409)
        send(self.client, "patch", f"admin/users/{user.id}", {"active": False}, 409)
        self.assertEqual(send(clinic, "get", url)["status"], "Em processamento")
        admin = Client(enforce_csrf_checks=True)
        admin.cookies = self.client.cookies.copy()
        token = admin.get(BASE + "auth/csrf").json()["csrfToken"]
        send(admin, "post", base + "/notes", {"content": "Teste"}, 403)
        send(admin, "post", base + "/notes", {"content": "Interna"}, 201, HTTP_X_CSRFTOKEN=token)
        self.assertEqual(send(mobile, "get", base + "/notes", **auth)[0]["content"], "Interna")
        key = str(uuid4())
        for code in (201, 409):
            send(mobile, "post", base + "/notes", {"content": "Nota única"}, code,
                 HTTP_IDEMPOTENCY_KEY=key, **auth)
        self.assertEqual(send(mobile, "get", "mobile/receipts/" + key, **auth)["action"], "NOTE")
        self.assertIsInstance(send(mobile, "get", base + "/executions", **auth)[0]["activeSeconds"], int)
        key = str(uuid4())
        for code in (201, 409):
            result = mobile.post(BASE + base + "/documents", {
                "file": SimpleUploadedFile("unico.pdf", b"%PDF-1.4 test %%EOF"),
            }, HTTP_IDEMPOTENCY_KEY=key, **auth)
            self.assertEqual(result.status_code, code)
        self.assertEqual(send(mobile, "get", "mobile/receipts/" + key, **auth)["action"], "DOCUMENT")
        upload = admin.post(BASE + base + "/documents", {
            "file": SimpleUploadedFile("teste.pdf", b"%PDF-1.4 test %%EOF"),
        }, HTTP_X_CSRFTOKEN=token)
        self.assertEqual(upload.status_code, 201, upload.content)
        document = upload.json()["data"]
        doc_url = document["downloadUrl"]
        self.assertEqual(clinic.get(doc_url).status_code, 403)
        response = mobile.get(doc_url, **auth)
        self.assertEqual(b"".join(response.streaming_content), b"%PDF-1.4 test %%EOF")
        (Path(settings.PI4_PRIVATE_DOCUMENT_ROOT) / document["id"].replace("-", "")).write_bytes(b"damaged")
        self.assertEqual(mobile.get(doc_url, **auth).status_code, 503)
        alerts = send(mobile, "get", "notifications", **auth)
        self.assertTrue({"NOTE_ADDED", "DOCUMENT_ADDED"} <= {row["type"] for row in alerts})
        send(mobile, "post", "notifications/read-all", {}, **auth)
        self.assertEqual(mobile.get(BASE + "notifications", **auth).json()["unreadCount"], 0)

        barrier = Barrier(2)

        def finish(args):
            try:
                barrier.wait(timeout=5)
                return send(Client(), "post", *args, **auth)["status"]
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(finish, commands)), ["COMPLETED", "COMPLETED"])
        self.assertEqual(send(clinic, "get", url)["status"], "Concluído")
        self.assertEqual([e["operation"] for e in send(self.client, "get", base + "/events")],
                         ["COMPLETE", "START", "CLAIM"])
        send(self.client, "patch", f"admin/eligibilities/{user.id}", {"active": False})
        send(mobile, "get", base + "/notes", expected=404, **auth)
        send(mobile, "get", "notifications", expected=403, **auth)
