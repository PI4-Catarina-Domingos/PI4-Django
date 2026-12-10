import json
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from django.test import Client
from django.db import connection
from django.core.files.uploadedfile import SimpleUploadedFile
from django.conf import settings
from django.db import DatabaseError

from apps.accounts.auth_service import create_session
from apps.orders.models import WorkStage
from .test_production import ProductionHttpScenarios


class ProductionWorkflowAcceptance(ProductionHttpScenarios, unittest.TestCase):
    def test_full_persistent_workflow_and_guards(self):
        second = self.make_user("COLLABORATOR")
        not_eligible = self.make_user("COLLABORATOR")
        _, token_a = create_session(self.collaborator, mobile=True)
        _, token_b = create_session(second, mobile=True)
        auth_a = {"HTTP_AUTHORIZATION": f"Bearer {token_a}"}
        auth_b = {"HTTP_AUTHORIZATION": f"Bearer {token_b}"}
        stages = list(self.work.stages.order_by("position", "id"))
        execution_ids = [uuid.uuid4(), uuid.uuid4()]

        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO pi4.production_eligibilities (user_id) VALUES (%s), (%s)
                """,
                [self.collaborator.id, second.id],
            )
            cursor.execute(
                """
                INSERT INTO pi4.production_workflows (work_id, activated_by_user_id)
                VALUES (%s, %s)
                """,
                [self.work.id, self.admin.id],
            )
            for index, stage in enumerate(stages):
                cursor.execute(
                    """
                    INSERT INTO pi4.stage_executions
                      (id, work_id, work_stage_id, status)
                    VALUES (%s, %s, %s, %s)
                    """,
                    [
                        execution_ids[index],
                        self.work.id,
                        stage.id,
                        "AVAILABLE" if index == 0 else "BLOCKED",
                    ],
                )

        capabilities = self.client.get("/api/v1/works/capabilities", **auth_a)
        self.assertEqual(capabilities.status_code, 200)
        self.assertTrue(capabilities.json()["data"]["available"])
        available = self.client.get(
            "/api/v1/works?assignee=unassigned&status=AVAILABLE", **auth_a,
        )
        self.assertEqual(available.status_code, 200)
        self.assertEqual(available.json()["data"][0]["id"], str(self.work.id))
        self.assertNotIn("patientName", available.json()["data"][0])
        detail = self.client.get(f"/api/v1/works/{self.work.id}", **auth_a)
        self.assertEqual(detail.status_code, 200)
        self.assertNotIn("patientName", detail.json()["data"])
        stage_snapshots = self.client.get(
            f"/api/v1/works/{self.work.id}/stages", **auth_a,
        )
        self.assertEqual(
            [row["id"] for row in stage_snapshots.json()["data"]],
            [str(stage.id) for stage in stages],
        )
        executions = self.client.get(
            f"/api/v1/works/{self.work.id}/executions", **auth_a,
        )
        self.assertEqual(
            [row["status"] for row in executions.json()["data"]],
            ["AVAILABLE", "BLOCKED"],
        )

        invalid_start = self.client.post(
            f"/api/v1/works/{self.work.id}/execution-commands",
            data=json.dumps({
                "action": "START",
                "executionId": str(execution_ids[0]),
                "expectedRevision": 1,
            }),
            content_type="application/json",
            **auth_a,
        )
        self.assertEqual(invalid_start.status_code, 409)

        with connection.cursor() as cursor:
            cursor.execute(
                """
                CREATE FUNCTION pi4.fail_production_event_insert_for_test()
                RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                  RAISE EXCEPTION 'synthetic event failure';
                END;
                $$
                """
            )
            cursor.execute(
                """
                CREATE TRIGGER fail_production_event_insert_for_test
                BEFORE INSERT ON pi4.production_events
                FOR EACH ROW EXECUTE FUNCTION pi4.fail_production_event_insert_for_test()
                """
            )
        failed_claim = self.client.post(
            f"/api/v1/works/{self.work.id}/execution-commands",
            data=json.dumps({
                "action": "CLAIM",
                "executionId": str(execution_ids[0]),
                "expectedRevision": 1,
            }),
            content_type="application/json",
            **auth_a,
        )
        self.assertEqual(failed_claim.status_code, 503)
        with connection.cursor() as cursor:
            cursor.execute(
                "DROP TRIGGER fail_production_event_insert_for_test ON pi4.production_events"
            )
            cursor.execute("DROP FUNCTION pi4.fail_production_event_insert_for_test()")
            cursor.execute(
                """
                SELECT status, assigned_user_id, revision
                FROM pi4.stage_executions WHERE id = %s
                """,
                [execution_ids[0]],
            )
            self.assertEqual(cursor.fetchone(), ("AVAILABLE", None, 1))

        barrier = threading.Barrier(2)

        def claim(token):
            client = Client()
            barrier.wait(timeout=5)
            return client.post(
                f"/api/v1/works/{self.work.id}/execution-commands",
                data=json.dumps({
                    "action": "CLAIM",
                    "executionId": str(execution_ids[0]),
                    "expectedRevision": 1,
                }),
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {token}",
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(claim, (token_a, token_b)))
        self.assertEqual(sorted(response.status_code for response in results), [200, 409])
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT assigned_user_id FROM pi4.stage_executions WHERE id = %s",
                [execution_ids[0]],
            )
            assigned_user_id = cursor.fetchone()[0]
        owner_token = token_a if assigned_user_id == self.collaborator.id else token_b
        owner_auth = {"HTTP_AUTHORIZATION": f"Bearer {owner_token}"}

        def command(action, revision, **fields):
            return self.client.post(
                f"/api/v1/works/{self.work.id}/execution-commands",
                data=json.dumps({
                    "action": action,
                    "executionId": str(execution_ids[0]),
                    "expectedRevision": revision,
                    **fields,
                }),
                content_type="application/json",
                **owner_auth,
            )

        self.assertEqual(
            command("PAUSE", 2, reason="  ").status_code,
            422,
        )
        self.assertEqual(command("START", 2).status_code, 200)
        self.assertEqual(command("PAUSE", 3, reason="Aguardar material").status_code, 200)
        self.assertEqual(command("RESUME", 4).status_code, 200)
        self.assertEqual(
            command("COMPLETE", 5, nextStageId=str(uuid.uuid4())).status_code,
            409,
        )
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT status, revision FROM pi4.stage_executions WHERE id = %s",
                [execution_ids[0]],
            )
            self.assertEqual(cursor.fetchone(), ("IN_PROGRESS", 5))
        completed = command("COMPLETE", 5, nextStageId=str(stages[1].id))
        self.assertEqual(completed.status_code, 200)
        self.assertEqual(completed.json()["data"]["successor"]["status"], "AVAILABLE")
        detail = self.client.get(f"/api/v1/works/{self.work.id}", **owner_auth)
        self.assertEqual(detail.status_code, 200, detail.content)
        self.assertNotIn("patientName", detail.json()["data"])
        history = self.client.get(f"/api/v1/works/{self.work.id}/events", **owner_auth)
        self.assertEqual(history.status_code, 200)
        self.assertEqual(
            [row["operation"] for row in history.json()["data"][:4]],
            ["NEXT_AVAILABLE", "COMPLETE", "RESUME", "PAUSE"],
        )
        pause = next(row for row in history.json()["data"] if row["operation"] == "PAUSE")
        self.assertEqual(pause["reason"], "Aguardar material")

        recipient_token = token_b if owner_token == token_a else token_a

        def stage_command(token, execution_id, action, revision, **fields):
            return self.client.post(
                f"/api/v1/works/{self.work.id}/execution-commands",
                data=json.dumps({
                    "action": action,
                    "executionId": str(execution_id),
                    "expectedRevision": revision,
                    **fields,
                }),
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {token}",
            )

        self.assertEqual(
            stage_command(
                owner_token, execution_ids[1], "CLAIM", 2,
            ).status_code,
            200,
        )
        self.assertEqual(
            stage_command(
                owner_token,
                execution_ids[1],
                "FORWARD",
                3,
                assigneeId=str(not_eligible.id),
                reason="Transferir etapa",
            ).status_code,
            422,
        )
        forwarded = stage_command(
            owner_token,
            execution_ids[1],
            "FORWARD",
            3,
            assigneeId=str(self.collaborator.id if recipient_token == token_a else second.id),
            reason="Transferir etapa",
        )
        self.assertEqual(forwarded.status_code, 200)
        recipient_history = self.client.get(
            f"/api/v1/works/{self.work.id}/events",
            HTTP_AUTHORIZATION=f"Bearer {recipient_token}",
        )
        self.assertEqual(recipient_history.status_code, 200)
        self.assertEqual(recipient_history.json()["data"][0]["operation"], "FORWARD")
        self.assertEqual(recipient_history.json()["data"][0]["reason"], "Transferir etapa")
        self.assertEqual(
            self.client.get(
                f"/api/v1/works/{self.work.id}/events", **owner_auth,
            ).status_code,
            404,
        )

        _, denied_token = create_session(not_eligible, mobile=True)
        denied = {"HTTP_AUTHORIZATION": f"Bearer {denied_token}"}
        self.assertFalse(
            self.client.get("/api/v1/works/capabilities", **denied)
            .json()["data"]["available"]
        )
        self.assertEqual(
            self.client.get(
                f"/api/v1/works/{self.work.id}/events", **denied,
            ).status_code,
            404,
        )
        _, admin_token = create_session(self.admin, mobile=True)
        self.assertEqual(
            self.client.get(
                "/api/v1/works/capabilities",
                HTTP_AUTHORIZATION=f"Bearer {admin_token}",
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                "/api/v1/auth/mobile/logout", **owner_auth,
            ).status_code,
            204,
        )
        self.assertEqual(
            self.client.get(
                f"/api/v1/works/{self.work.id}/events", **owner_auth,
            ).status_code,
            401,
        )

    def test_persistent_notes_private_documents_and_notifications(self):
        second = self.make_user("COLLABORATOR")
        stages = list(self.work.stages.order_by("position", "id"))
        execution_ids = [uuid.uuid4(), uuid.uuid4()]
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO pi4.production_eligibilities (user_id) VALUES (%s), (%s)
                """,
                [self.collaborator.id, second.id],
            )
            cursor.execute(
                """
                INSERT INTO pi4.production_workflows (work_id, activated_by_user_id)
                VALUES (%s, %s)
                """,
                [self.work.id, self.admin.id],
            )
            for index, stage in enumerate(stages):
                cursor.execute(
                    """
                    INSERT INTO pi4.stage_executions
                      (id, work_id, work_stage_id, status)
                    VALUES (%s, %s, %s, %s)
                    """,
                    [
                        execution_ids[index],
                        self.work.id,
                        stage.id,
                        "AVAILABLE" if index == 0 else "BLOCKED",
                    ],
                )

        _, token = create_session(self.collaborator, mobile=True)
        _, other_token = create_session(second, mobile=True)
        auth = {"HTTP_AUTHORIZATION": f"Bearer {token}"}
        other_auth = {"HTTP_AUTHORIZATION": f"Bearer {other_token}"}
        claimed = self.client.post(
            f"/api/v1/works/{self.work.id}/execution-commands",
            data=json.dumps({
                "action": "CLAIM",
                "executionId": str(execution_ids[0]),
                "expectedRevision": 1,
            }),
            content_type="application/json",
            **auth,
        )
        self.assertEqual(claimed.status_code, 200)

        note_url = f"/api/v1/works/{self.work.id}/notes"
        created_note = self.client.post(
            note_url,
            data=json.dumps({
                "content": "Verificar acabamento.",
                "stageId": str(stages[0].id),
                "authorId": str(second.id),
            }),
            content_type="application/json",
            **auth,
        )
        self.assertEqual(created_note.status_code, 201)
        self.assertEqual(created_note.json()["data"]["authorId"], str(self.collaborator.id))
        self.assertEqual(created_note.json()["data"]["stageId"], str(stages[0].id))
        second_note = self.client.post(
            note_url,
            data=json.dumps({"content": "Confirmar tolerância."}),
            content_type="application/json",
            **auth,
        )
        self.assertEqual(second_note.status_code, 201)
        notes = self.client.get(note_url, **auth).json()["data"]
        self.assertEqual(
            [note["id"] for note in notes],
            [created_note.json()["data"]["id"], second_note.json()["data"]["id"]],
        )
        self.assertEqual(notes[0]["authorName"], self.collaborator.display_name)
        first_note_page = self.client.get(f"{note_url}?limit=1", **auth).json()
        self.assertEqual(len(first_note_page["data"]), 1)
        self.assertTrue(first_note_page["page"]["hasMore"])
        self.assertEqual(
            self.client.patch(
                note_url,
                data=json.dumps({"content": "Alteração histórica"}),
                content_type="application/json",
                **auth,
            ).status_code,
            405,
        )
        with connection.cursor() as cursor:
            with self.assertRaises(DatabaseError):
                cursor.execute(
                    "UPDATE pi4.production_notes SET content = 'edited' WHERE id = %s",
                    [created_note.json()["data"]["id"]],
                )
        invalid_content = self.client.post(
            note_url,
            data=json.dumps({"content": "   "}),
            content_type="application/json",
            **auth,
        )
        self.assertEqual(invalid_content.status_code, 422)
        invalid_stage_note = self.client.post(
            note_url,
            data=json.dumps({
                "content": "Etapa inválida",
                "stageId": str(uuid.uuid4()),
            }),
            content_type="application/json",
            **auth,
        )
        self.assertEqual(invalid_stage_note.status_code, 422)
        self.assertEqual(
            self.client.get(note_url, **other_auth).status_code,
            404,
        )

        document_url = f"/api/v1/works/{self.work.id}/documents"
        pdf = b"%PDF-1.4\nConteudo sintetico\n%%EOF\n"
        uploaded = self.client.post(
            document_url,
            {
                "stageId": str(stages[0].id),
                "file": SimpleUploadedFile("check.pdf", pdf, content_type="application/pdf"),
            },
            **auth,
        )
        self.assertEqual(uploaded.status_code, 201, uploaded.content)
        document = uploaded.json()["data"]
        self.assertEqual(document["authorId"], str(self.collaborator.id))
        self.assertNotIn("storageKey", document)
        self.assertNotIn("sha256", document)
        storage_path = Path(settings.PI4_PRIVATE_DOCUMENT_ROOT) / document["id"].replace("-", "")
        self.assertTrue(storage_path.is_file())
        listed_documents = self.client.get(document_url, **auth).json()["data"]
        self.assertEqual([item["id"] for item in listed_documents], [document["id"]])
        download = self.client.get(document["downloadUrl"], **auth)
        self.assertEqual(download.status_code, 200)
        self.assertEqual(b"".join(download.streaming_content), pdf)
        self.assertEqual(download["X-Content-Type-Options"], "nosniff")
        self.assertIn("attachment", download["Content-Disposition"])
        self.assertEqual(
            self.client.get(document["downloadUrl"], **other_auth).status_code,
            404,
        )
        document_paths_before_failure = {
            path.name for path in Path(settings.PI4_PRIVATE_DOCUMENT_ROOT).iterdir()
        }
        with connection.cursor() as cursor:
            cursor.execute(
                """
                CREATE FUNCTION pi4.fail_document_insert_for_test()
                RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                  RAISE EXCEPTION 'synthetic document metadata failure';
                END;
                $$
                """
            )
            cursor.execute(
                """
                CREATE TRIGGER fail_document_insert_for_test
                BEFORE INSERT ON pi4.production_documents
                FOR EACH ROW EXECUTE FUNCTION pi4.fail_document_insert_for_test()
                """
            )
        try:
            failed_upload = self.client.post(
                document_url,
                {"file": SimpleUploadedFile("rollback.pdf", pdf)},
                **auth,
            )
        finally:
            with connection.cursor() as cursor:
                cursor.execute(
                    "DROP TRIGGER fail_document_insert_for_test ON pi4.production_documents"
                )
                cursor.execute("DROP FUNCTION pi4.fail_document_insert_for_test()")
        self.assertEqual(failed_upload.status_code, 503)
        self.assertEqual(
            {
                path.name for path in Path(settings.PI4_PRIVATE_DOCUMENT_ROOT).iterdir()
            },
            document_paths_before_failure,
        )

        invalid_document = self.client.post(
            document_url,
            {"file": SimpleUploadedFile("wrong.pdf", b"not a PDF")},
            **auth,
        )
        self.assertEqual(invalid_document.status_code, 422)
        with patch("api.v1.collaboration.MAX_DOCUMENT_BYTES", 4):
            oversized_document = self.client.post(
                document_url,
                {"file": SimpleUploadedFile("large.pdf", pdf)},
                **auth,
            )
        self.assertEqual(oversized_document.status_code, 413)
        self.assertEqual(
            self.client.get(document_url, **other_auth).status_code,
            404,
        )

        notification_page = self.client.get("/api/v1/notifications", **auth)
        self.assertEqual(notification_page.status_code, 200)
        notifications = notification_page.json()["data"]
        self.assertEqual(
            {item["type"] for item in notifications},
            {"WORK_ASSIGNED", "NOTE_ADDED", "DOCUMENT_ADDED"},
        )
        self.assertGreaterEqual(notification_page.json()["unreadCount"], 4)
        self.assertNotIn("content", notifications[0])
        first_notification_page = self.client.get(
            "/api/v1/notifications?limit=1", **auth,
        ).json()
        self.assertEqual(len(first_notification_page["data"]), 1)
        self.assertTrue(first_notification_page["page"]["hasMore"])
        second_notification_page = self.client.get(
            "/api/v1/notifications?limit=1&cursor="
            f"{first_notification_page['page']['nextCursor']}",
            **auth,
        ).json()
        self.assertEqual(len(second_notification_page["data"]), 1)
        self.assertEqual(
            second_notification_page["unreadCount"],
            first_notification_page["unreadCount"],
        )

        foreign_notification_id = uuid.uuid4()
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT id FROM pi4.production_events
                WHERE work_id = %s AND operation = 'CLAIM'
                """,
                [self.work.id],
            )
            event_id = cursor.fetchone()[0]
            cursor.execute(
                """
                INSERT INTO pi4.production_notifications
                  (id, recipient_user_id, notification_type, work_id,
                   work_stage_id, source_key)
                VALUES (%s, %s, 'WORK_ASSIGNED', %s, %s, %s)
                ON CONFLICT (recipient_user_id, source_key) DO NOTHING
                """,
                [
                    uuid.uuid4(), self.collaborator.id, self.work.id, stages[0].id,
                    f"event:{event_id}",
                ],
            )
            self.assertEqual(cursor.rowcount, 0)
            cursor.execute(
                """
                INSERT INTO pi4.production_notifications
                  (id, recipient_user_id, notification_type, work_id, source_key)
                VALUES (%s, %s, 'WORK_ASSIGNED', %s, %s)
                """,
                [
                    foreign_notification_id, second.id, self.work.id,
                    f"other:{uuid.uuid4()}",
                ],
            )
        foreign_notification = self.client.post(
            f"/api/v1/notifications/{foreign_notification_id}/read",
            **auth,
        )
        self.assertEqual(foreign_notification.status_code, 404)
        other_notification_rows = self.client.get(
            "/api/v1/notifications", **other_auth,
        ).json()["data"]
        self.assertEqual(other_notification_rows, [])
        mark_one = self.client.post(
            f"/api/v1/notifications/{notifications[0]['id']}/read",
            **auth,
        )
        self.assertEqual(mark_one.status_code, 200)
        self.assertEqual(
            self.client.get("/api/v1/notifications", **auth).json()["unreadCount"],
            notification_page.json()["unreadCount"] - 1,
        )
        mark_all = self.client.post("/api/v1/notifications/read-all", **auth)
        self.assertEqual(mark_all.status_code, 200)
        self.assertGreaterEqual(mark_all.json()["data"]["updatedCount"], 3)
        refreshed = self.client.get("/api/v1/notifications", **auth)
        self.assertEqual(refreshed.json()["unreadCount"], 0)

    def test_server_search_combined_filters_pagination_and_ordering(self):
        second_work = self.make_work()
        works = [self.work, second_work]
        stages_by_work = {
            work.id: list(work.stages.order_by("position", "id"))
            for work in works
        }
        execution_ids = {
            work.id: [uuid.uuid4(), uuid.uuid4()]
            for work in works
        }
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO pi4.production_eligibilities (user_id) VALUES (%s)",
                [self.collaborator.id],
            )
            for work in works:
                cursor.execute(
                    """
                    INSERT INTO pi4.production_workflows (work_id, activated_by_user_id)
                    VALUES (%s, %s)
                    """,
                    [work.id, self.admin.id],
                )
                for index, stage in enumerate(stages_by_work[work.id]):
                    cursor.execute(
                        """
                        INSERT INTO pi4.stage_executions
                          (id, work_id, work_stage_id, status)
                        VALUES (%s, %s, %s, %s)
                        """,
                        [
                            execution_ids[work.id][index],
                            work.id,
                            stage.id,
                            "AVAILABLE" if index == 0 else "BLOCKED",
                        ],
                    )

        _, token = create_session(self.collaborator, mobile=True)
        auth = {"HTTP_AUTHORIZATION": f"Bearer {token}"}
        base = "/api/v1/works?assignee=unassigned&status=AVAILABLE"
        response = self.client.get(
            f"{base}&q=prep&type=Nome&stage=prepar", **auth,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["data"]), 2)
        first_page = self.client.get(f"{base}&q=prep&limit=1", **auth).json()
        self.assertEqual(len(first_page["data"]), 1)
        self.assertTrue(first_page["page"]["hasMore"])
        next_page = self.client.get(
            f"{base}&q=prep&limit=1&cursor={first_page['page']['nextCursor']}",
            **auth,
        ).json()
        self.assertEqual(len(next_page["data"]), 1)
        self.assertFalse(next_page["page"]["hasMore"])
        self.assertEqual(
            self.client.get(f"{base}&status=IN_PROGRESS", **auth).status_code,
            400,
        )
        self.assertEqual(
            self.client.get(f"{base}&sort=priority", **auth).status_code,
            400,
        )
        escaped = self.client.get(f"{base}&q=%27%20OR%201%3D1--", **auth)
        self.assertEqual(escaped.status_code, 200)
        self.assertEqual(escaped.json()["data"], [])

        claimed = self.client.post(
            f"/api/v1/works/{self.work.id}/execution-commands",
            data=json.dumps({
                "action": "CLAIM",
                "executionId": str(execution_ids[self.work.id][0]),
                "expectedRevision": 1,
            }),
            content_type="application/json",
            **auth,
        )
        self.assertEqual(claimed.status_code, 200)
        started = self.client.post(
            f"/api/v1/works/{self.work.id}/execution-commands",
            data=json.dumps({
                "action": "START",
                "executionId": str(execution_ids[self.work.id][0]),
                "expectedRevision": 2,
            }),
            content_type="application/json",
            **auth,
        )
        self.assertEqual(started.status_code, 200)
        assigned = self.client.get(
            "/api/v1/works?assignee=me&status=IN_PROGRESS&sort=updated",
            **auth,
        )
        self.assertEqual(assigned.status_code, 200, assigned.content)
        self.assertEqual(
            [row["id"] for row in assigned.json()["data"]],
            [str(self.work.id)],
        )
        self.assertIsNotNone(assigned.json()["data"][0]["updatedAt"])
