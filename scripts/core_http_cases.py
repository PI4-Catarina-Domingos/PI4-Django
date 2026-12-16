"""Only loaded by test-core-postgres.py after checking the disposable database."""
import unittest
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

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
        send(other, "get", "orders", expected=403, **bearer)
        self.assertEqual(len(send(Client(), "get", "orders", **bearer)), 1)
        send(self.client, "patch", "clinics/" + self.a, {"active": False})
        send(other, "get", "orders", expected=403)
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
        send(self.client, "patch", url + "/status", {"status": "Aceite"}, 409)
        for status in ("Por aceitar", "Aceite", "Em processamento", "Concluído"):
            send(self.client, "patch", url + "/status", {"status": status})
        self.assertEqual(send(self.client, "get", url)["status"], "Concluído")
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
