import json
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor

from django.test import Client
from django.db import connection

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
