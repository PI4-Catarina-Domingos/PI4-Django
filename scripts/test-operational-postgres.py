"""Run the operational HTTP scenarios on a fresh PostgreSQL DB-05 cluster."""

import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import psycopg


ROOT = Path(__file__).resolve().parents[1]
DATABASE_REPO = ROOT.parent / "PI4-Database"
DATABASE = "pi4_operational_test"
BOOTSTRAP_USER = "pi4test"
HOST = "127.0.0.1"


def install_existing_schema(port, password):
    credentials = {
        "host": HOST, "port": port, "user": BOOTSTRAP_USER,
        "password": password, "connect_timeout": 5,
    }
    with psycopg.connect(dbname="postgres", autocommit=True, **credentials) as client:
        client.execute("CREATE DATABASE pi4_operational_test")

    migrate(port, password, "010_abd_api.sql")


def migrate(port, password, target):
    subprocess.run(
        ["node", "scripts/migrate.mjs", "--to", target], cwd=DATABASE_REPO.resolve(), check=True,
        env={**os.environ, "DB_TARGET": "local", "MIGRATION_TARGET": target,
             "DATABASE_URL": f"postgresql://{BOOTSTRAP_USER}:{password}@{HOST}:{port}/{DATABASE}"},
    )


def install_isolated_workflow_schema(port, password):
    migrate(port, password, "013_operational_collaboration.sql")


def exercise_http(port, password, private_document_root):
    sys.path.insert(0, str(ROOT))
    os.environ.update({
        "DJANGO_SETTINGS_MODULE": "config.settings",
        "DJANGO_ALLOWED_HOSTS": "testserver",
        "PI4_DB_TARGET": "local",
        "PI4_DB_SCHEMA": "pi4",
        "PI4_DB_NAME": DATABASE,
        "PI4_DB_HOST": HOST,
        "PI4_DB_PORT": str(port),
        "PI4_DB_USER": BOOTSTRAP_USER,
        "PI4_DB_PASSWORD": password,
        "PI4_OPERATIONAL_WORKFLOW_ENABLED": "true",
        "PI4_PRIVATE_DOCUMENT_ROOT": str(private_document_root),
    })
    import django

    django.setup()

    from django.db import connections
    from api.v1.test_production import ProductionHttpScenarios

    class PostgreSQLCases(ProductionHttpScenarios, unittest.TestCase):
        pass

    try:
        with connections["default"].cursor() as cursor:
            cursor.execute("SELECT current_database(), current_schema(), inet_server_port()")
            if cursor.fetchone() != (DATABASE, "pi4", port):
                raise RuntimeError("Destino do ensaio PostgreSQL não confirmado.")
        cases = unittest.defaultTestLoader.loadTestsFromTestCase(PostgreSQLCases)
        base_ok = unittest.TextTestRunner(verbosity=2).run(cases).wasSuccessful()
        if not base_ok:
            return False
        install_isolated_workflow_schema(port, password)
        from api.v1.production_workflow_scenarios import ProductionWorkflowAcceptance

        workflow_case = unittest.TestSuite([
            ProductionWorkflowAcceptance(test_name)
            for test_name in (
                "test_full_persistent_workflow_and_guards",
                "test_persistent_notes_private_documents_and_notifications",
                "test_server_search_combined_filters_pagination_and_ordering",
            )
        ])
        return unittest.TextTestRunner(verbosity=2).run(workflow_case).wasSuccessful()
    finally:
        connections.close_all()


def main():
    if sys.argv[1:] == ["--android"]:
        # Exercise the actual runtime grants. Only fault-injection tests need the owner.
        return subprocess.call([sys.executable, str(ROOT / "scripts/test-core-postgres.py"), "--collaborator"])
    if sys.argv[1:]:
        raise SystemExit("Uso: python scripts/test-operational-postgres.py [--android]")
    for key in list(os.environ):
        if key.startswith(("PG", "NEON_")):
            del os.environ[key]
    cluster = runpy.run_path(str(ROOT / "scripts/test-abd-postgres.py"))["cluster"]
    with cluster() as (port, password), tempfile.TemporaryDirectory() as documents:
        install_existing_schema(port, password)
        return 0 if exercise_http(port, password, Path(documents)) else 1


if __name__ == "__main__":
    raise SystemExit(main())
