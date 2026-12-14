"""Run the operational HTTP scenarios on a fresh PostgreSQL DB-05 cluster."""

import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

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
        for path in sorted((DATABASE_REPO / "migrations").glob("[0-9][0-9][0-9]_*.sql")):
            client.execute(path.read_text(encoding="utf-8"))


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
        client.execute(
            (DATABASE_REPO / "scripts" / "operational-collaboration-isolated-test.sql")
            .read_text(encoding="utf-8")
        )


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


def run_android_acceptance(port, password, run_root):
    private_document_root = run_root / "private-documents"
    install_isolated_workflow_schema(port, password)
    sys.path.insert(0, str(ROOT))
    os.environ.update({
        "DJANGO_SETTINGS_MODULE": "config.settings",
        "DJANGO_ALLOWED_HOSTS": "127.0.0.1,localhost,10.0.2.2",
        "DJANGO_DEBUG": "false",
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
    from django.db import connection, connections
    from api.v1.production_workflow_scenarios import ProductionWorkflowAcceptance
    from api.v1.test_production import PASSWORD

    fixture = ProductionWorkflowAcceptance("test_full_persistent_workflow_and_guards")
    fixture.setUp()
    forward_recipient = fixture.make_user("COLLABORATOR")
    stages = list(fixture.work.stages.order_by("position", "id"))
    execution_ids = [uuid.uuid4() for _ in stages]
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO pi4.production_eligibilities (user_id) VALUES (%s), (%s)
            """,
            [fixture.collaborator.id, forward_recipient.id],
        )
        cursor.execute(
            """
            INSERT INTO pi4.production_workflows (work_id, activated_by_user_id)
            VALUES (%s, %s)
            """,
            [fixture.work.id, fixture.admin.id],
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
                    fixture.work.id,
                    stage.id,
                    "AVAILABLE" if index == 0 else "BLOCKED",
                ],
            )
    email = fixture.collaborator.email
    forward_email = forward_recipient.email
    work_id = fixture.work.id
    connections.close_all()

    mobile_root = ROOT.parent / "PI4-Mobile-Clinica" / "mobile_colaborador"
    flutter = shutil.which("flutter")
    if flutter is None:
        raise RuntimeError("Flutter não está disponível no PATH.")
    api_port = open_port()
    define_file = run_root / "android-test-defines.json"
    define_file.write_text(
        json.dumps({
            "PI4_API_BASE_URL": f"http://10.0.2.2:{api_port}/api/v1",
            "PI4_TEST_EMAIL": email,
            "PI4_TEST_PASSWORD": PASSWORD,
            "PI4_TEST_FORWARD_EMAIL": forward_email,
            "PI4_TEST_FORWARD_USER_ID": str(forward_recipient.id),
        }),
        encoding="utf-8",
    )
    log_file = (run_root / "django-server.log").open("w", encoding="utf-8")
    server = subprocess.Popen(
        [
            sys.executable,
            str(ROOT / "manage.py"),
            "runserver",
            f"127.0.0.1:{api_port}",
            "--noreload",
        ],
        cwd=ROOT,
        env=os.environ.copy(),
        stdout=log_file,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        health_url = f"http://127.0.0.1:{api_port}/api/health"
        for _ in range(60):
            if server.poll() is not None:
                raise RuntimeError("O servidor Django isolado terminou ao arrancar.")
            try:
                with urlopen(health_url, timeout=1) as response:
                    if response.status == 200:
                        break
            except (OSError, URLError):
                time.sleep(0.5)
        else:
            raise RuntimeError("O servidor Django isolado não ficou disponível.")

        device = os.environ.get("PI4_ANDROID_DEVICE", "emulator-5554")
        command = [
            flutter,
            "test",
            "integration_test/operational_acceptance_test.dart",
            "--flavor", "colaborador",
            "-d",
            device,
            f"--dart-define-from-file={define_file}",
        ]
        print(
            f"Ensaio Android isolado: API http://10.0.2.2:{api_port}/api/v1; "
            f"conta sintética {email}; trabalho {work_id}."
        )
        if os.name == "nt":
            result = subprocess.run(
                subprocess.list2cmdline(command),
                shell=True,
                cwd=mobile_root,
                env=os.environ.copy(),
                check=False,
            )
        else:
            result = subprocess.run(
                command,
                cwd=mobile_root,
                env=os.environ.copy(),
                check=False,
            )
        return result.returncode == 0
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=10)
        log_file.close()
        connections.close_all()


def main():
    android_acceptance = sys.argv[1:] == ["--android"]
    if sys.argv[1:] not in ([], ["--android"]):
        raise SystemExit("Uso: python scripts/test-operational-postgres.py [--android]")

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
            "initdb", "--no-sync", "-D", data_directory, "-U", BOOTSTRAP_USER,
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
        if android_acceptance:
            return 0 if run_android_acceptance(port, password, run_root) else 1
        return 0 if exercise_http(port, password, run_root / "private-documents") else 1
    finally:
        run_postgres("pg_ctl", "-D", data_directory, "-m", "fast", "-w", "stop")
        if android_acceptance:
            shutil.rmtree(run_root)
            print("Cluster e artefactos do ensaio Android isolado removidos.")
        else:
            print(f"Cluster isolado parado. Artefactos ignorados em {run_root}")


if __name__ == "__main__":
    raise SystemExit(main())
