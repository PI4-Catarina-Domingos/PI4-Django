"""Run the operational HTTP scenarios on a fresh PostgreSQL 001/002 cluster."""

import os
import secrets
import socket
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


def postgres_program(name):
    default = r"D:\PostgreSQL\18\bin" if os.name == "nt" else "/usr/local/pgsql/bin"
    location = Path(os.environ.get("POSTGRES_BIN", default))
    return location / (f"{name}.exe" if os.name == "nt" else name)


def run_postgres(program, *arguments):
    subprocess.run(
        [str(postgres_program(program)), *map(str, arguments)],
        check=True,
        timeout=45,
    )


def open_port():
    with socket.socket() as listener:
        listener.bind((HOST, 0))
        return listener.getsockname()[1]


def install_existing_schema(port, password):
    credentials = {
        "host": HOST, "port": port, "user": BOOTSTRAP_USER,
        "password": password, "connect_timeout": 5,
    }
    with psycopg.connect(dbname="postgres", autocommit=True, **credentials) as client:
        client.execute("CREATE DATABASE pi4_operational_test")
    with psycopg.connect(dbname=DATABASE, **credentials) as client:
        client.execute("CREATE SCHEMA pi4")
        for name in ("001_order_capture.sql", "002_auth_sessions.sql"):
            client.execute((DATABASE_REPO / "migrations" / name).read_text(encoding="utf-8"))


def install_isolated_workflow_schema(port, password):
    credentials = {
        "host": HOST, "port": port, "user": BOOTSTRAP_USER,
        "password": password, "connect_timeout": 5,
    }
    with psycopg.connect(dbname=DATABASE, **credentials) as client:
        client.execute(
            (DATABASE_REPO / "proposals" / "2026-12-02-operational-executions.sql")
            .read_text(encoding="utf-8")
        )
        client.execute(
            (DATABASE_REPO / "scripts" / "operational-workflow-isolated-test.sql")
            .read_text(encoding="utf-8")
        )


def exercise_http(port, password):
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
            ProductionWorkflowAcceptance("test_full_persistent_workflow_and_guards")
        ])
        return unittest.TextTestRunner(verbosity=2).run(workflow_case).wasSuccessful()
    finally:
        connections.close_all()


def main():
    for key in list(os.environ):
        if key.startswith("PG"):
            del os.environ[key]

    run_parent = DATABASE_REPO / ".test-postgres"
    run_parent.mkdir(exist_ok=True)
    run_root = Path(tempfile.mkdtemp(prefix="operational-", dir=run_parent))
    data_directory = run_root / "data"
    password_file = run_root / "bootstrap-password.txt"
    password = secrets.token_hex(32)
    port = open_port()

    with password_file.open("x", encoding="ascii") as output:
        output.write(password)
    try:
        run_postgres(
            "initdb", "-D", data_directory, "-U", BOOTSTRAP_USER,
            "--auth=scram-sha-256", f"--pwfile={password_file}", "--encoding=UTF8", "--locale=C",
        )
    finally:
        password_file.unlink()

    run_postgres(
        "pg_ctl", "-D", data_directory, "-l", run_root / "postgres.log",
        "-o", f"-h {HOST} -p {port}", "-t", "20", "-w", "start",
    )
    try:
        install_existing_schema(port, password)
        return 0 if exercise_http(port, password) else 1
    finally:
        run_postgres("pg_ctl", "-D", data_directory, "-m", "fast", "-w", "stop")
        print(f"Cluster isolado parado. Artefactos ignorados em {run_root}")


if __name__ == "__main__":
    raise SystemExit(main())
