from unittest.mock import patch

from django.db import OperationalError
from django.test import SimpleTestCase


class HealthTests(SimpleTestCase):
    @patch("api.v1.health.connection")
    def test_browser_and_api_clients_receive_json_after_database_check(self, connection):
        accept_headers = (
            "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "text/html",
            "application/json",
        )
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = ("test", "main", None)

        for accept in accept_headers:
            with self.subTest(accept=accept):
                cursor.reset_mock()
                response = self.client.get("/api/health", HTTP_ACCEPT=accept)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["Content-Type"], "application/json")
                self.assertEqual(
                    response.json(),
                    {
                        "status": "ok",
                        "database": "up",
                        "environment": "isolated-test",
                    },
                )
                cursor.execute.assert_called_once_with(
                    "SELECT current_database(), current_schema(), "
                    "current_setting('neon.branch_id', true)"
                )
                cursor.fetchone.assert_called_once()

    @patch("api.v1.health.connection")
    def test_unavailable_database_remains_503_for_browser(self, connection):
        connection.cursor.side_effect = OperationalError("synthetic database failure")

        response = self.client.get("/api/health", HTTP_ACCEPT="text/html")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"status": "unavailable", "database": "down"})

    @patch("api.v1.health.connection")
    def test_post_is_rejected_without_opening_database_cursor(self, connection):
        self.assertEqual(self.client.post("/api/health").status_code, 405)
        connection.cursor.assert_not_called()
