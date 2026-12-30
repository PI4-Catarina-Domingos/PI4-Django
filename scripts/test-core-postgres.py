"""DB-05 and OP-01 acceptance on disposable PostgreSQL. No service or Neon credentials."""
import os
import runpy
import secrets
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg import sql

here = Path(__file__).resolve().parent
helpers = runpy.run_path(str(here / "test-abd-postgres.py"))
repo = helpers["DATABASE_REPO"]
connect = helpers["connect"]
runtime = "pi4_runtime_development"
operational = "--db05" not in sys.argv
final = "--final" in sys.argv
if final and not operational:
    raise SystemExit("--final requires OP-01")
clean, upgrade = "pi4_core_test", "pi4_upgrade_test"


def migrate(database, target=None, *, expect_failure=False):
    command = ["node", "scripts/migrate.mjs"]
    if target:
        command += ["--to", target]
    # Node resolves the module URL through junctions before comparing it to argv[1].
    result = subprocess.run(command, cwd=repo.resolve(), check=not expect_failure, capture_output=expect_failure, env={
        **os.environ, "DB_TARGET": "local",
        "DATABASE_URL": f"postgresql://pi4test:{password}@127.0.0.1:{port}/{database}",
    })
    if expect_failure:
        assert result.returncode != 0 and b"MIGRATION_FAILED" in result.stderr


def verify_failed_upgrade():
    # A name collision in 013 must also undo 011 and 012 and their ledger records.
    with connect(port, password, database=upgrade) as owner:
        owner.execute("CREATE TABLE pi4.production_notes (collision boolean)")
    migrate(upgrade, "013_operational_collaboration.sql", expect_failure=True)
    with connect(port, password, database=upgrade) as owner:
        assert owner.execute("""SELECT count(*),to_regclass('pi4.patients'),
            to_regclass('pi4.stage_executions') FROM pi4.schema_migrations""").fetchone() == (10, None, None)
        assert owner.execute("SELECT status,patient_name FROM pi4.orders").fetchone() == ("Novo", "P")
        owner.execute("DROP TABLE pi4.production_notes")
        original = owner.execute("SELECT sha256 FROM pi4.schema_migrations WHERE name='010_abd_api.sql'").fetchone()[0]
        owner.execute("UPDATE pi4.schema_migrations SET sha256='invalid' WHERE name='010_abd_api.sql'")
    migrate(upgrade, "013_operational_collaboration.sql", expect_failure=True)
    with connect(port, password, database=upgrade) as owner:
        assert owner.execute("SELECT count(*) FROM pi4.schema_migrations").fetchone() == (10,)
        owner.execute("UPDATE pi4.schema_migrations SET sha256=%s WHERE name='010_abd_api.sql'", [original])
    print("OP-01 migration rollback and checksum rejection passed")


def install():
    with connect(port, password, database="postgres", autocommit=True) as db:
        for name in (clean, upgrade):
            db.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        db.execute(sql.SQL("CREATE ROLE pi4_runtime_development NOINHERIT LOGIN PASSWORD {}")
                   .format(sql.Literal(web_password)))
    migrate(upgrade, "005_admin_audit.sql")
    with connect(port, password, database=upgrade) as db:
        db.execute("""
            INSERT INTO pi4.clinics VALUES(gen_random_uuid(),'Teste');
            INSERT INTO pi4.work_types VALUES(gen_random_uuid(),'Histórico',true);
            INSERT INTO pi4.orders(id,doctor_name,patient_name) VALUES(gen_random_uuid(),'D','P');
            INSERT INTO pi4.works SELECT gen_random_uuid(),o.id,1,t.id,t.name
              FROM pi4.orders o CROSS JOIN pi4.work_types t;
            INSERT INTO pi4.work_stages SELECT gen_random_uuid(),id,1,'Histórico' FROM pi4.works;
        """)
    previous = next((repo / "proposals").glob("*neon-runtime-role.sql")).read_text(encoding="utf-8")
    grants = previous[previous.index("GRANT USAGE"):previous.index("-- Estes REVOKE")]
    for name in (clean, upgrade):
        if name == upgrade or not operational:
            migrate(name, "010_abd_api.sql")
        if name == upgrade and operational:
            verify_failed_upgrade()
        target = "013_operational_collaboration.sql" if operational else "010_abd_api.sql"
        if final:
            if name == upgrade:
                migrate(name, target)
                # Rollback check for 014 collision must leave schema at 13 intact.
                with connect(port, password, database=name) as owner:
                    owner.execute("CREATE TABLE pi4.patient_odontogram (collision boolean)")
                migrate(name, "014_patient_details_odontogram.sql", expect_failure=True)
                with connect(port, password, database=name) as owner:
                    assert owner.execute("""SELECT count(*),to_regclass('pi4.tooth_definitions'),
                        to_regclass('pi4.work_teeth') FROM pi4.schema_migrations""").fetchone() == (13, None, None)
                    owner.execute("DROP TABLE pi4.patient_odontogram")
                migrate(name, "014_patient_details_odontogram.sql")
                # Rollback check for 015-016 collision must leave schema at 14 intact.
                with connect(port, password, database=name) as owner:
                    owner.execute("CREATE TABLE pi4.access_events (collision boolean)")
                migrate(name, expect_failure=True)
                with connect(port, password, database=name) as owner:
                    assert owner.execute("""SELECT count(*),to_regclass('pi4.site_media'),
                        to_regclass('pi4.site_revisions') FROM pi4.schema_migrations""").fetchone() == (14, None, None)
                    owner.execute("DROP TABLE pi4.access_events")
            target = "016_access_events.sql"
        migrate(name, target)
        migrate(name, target)
        with connect(port, password, database=name) as db:
            db.execute(grants)
            db.execute("GRANT EXECUTE ON FUNCTION pi4.admin_audit_changed_fields_valid(text,text,jsonb) TO pi4_runtime_development")
            db.execute((repo / "scripts/db05-runtime.sql").read_text(encoding="utf-8"))
            if operational:
                db.execute((repo / "scripts/op01-runtime.sql").read_text(encoding="utf-8"))
                assert not db.execute("SELECT EXISTS(SELECT FROM pi4.production_workflows)").fetchone()[0]
            if final:
                db.execute((repo / "scripts/cms-test-runtime.sql").read_text(encoding="utf-8"))
                assert db.execute((repo / "queries/inventory_pi4_schema.sql").read_text(encoding="utf-8")).fetchall()
            assert db.execute("SELECT count(*) FROM pi4.schema_migrations").fetchone() == (
                16 if final else 13 if operational else 10,)
            if name == upgrade:
                assert db.execute("SELECT status,work_count FROM pi4.v_orders_summary").fetchone() == ("Novo", 1)
                assert db.execute("SELECT name_snapshot FROM pi4.work_stages").fetchone() == ("Histórico",)
                print([row[:2] for row in db.execute((repo / "queries/inventory_pi4_objects.sql")
                                                      .read_text(encoding="utf-8")) if not row[3]])


def restore_check():
    # Snapshot only the synthetic database. Never accept a caller-provided URI or filename.
    restored = "pi4_restore_test"
    with connect(port, password, database="postgres", autocommit=True) as db:
        db.execute("CREATE DATABASE pi4_restore_test")
    with tempfile.TemporaryDirectory() as tmp:
        file = Path(tmp) / "backup.dump"
        options = ["-h", "127.0.0.1", "-p", port, "-U", "pi4test", "-w"]
        os.environ["PGPASSWORD"] = password
        try:
            helpers["postgres"]("pg_dump", *options, "-Fc", "-f", file, clean)
            helpers["postgres"]("pg_restore", *options, "-e", "-d", restored, file)
        finally:
            del os.environ["PGPASSWORD"]
    with connect(port, password, database=clean) as original, connect(port, password, database=restored) as copy:
        for query in ("SELECT name,sha256 FROM pi4.schema_migrations ORDER BY name",
                      "SELECT version,content FROM pi4.site_revisions ORDER BY version",
                      "SELECT count(*) FROM pi4.access_events",
                      "SELECT count(*) FROM pi4.orders",
                      "SELECT id,sha256 FROM pi4.site_media ORDER BY id"):
            assert original.execute(query).fetchall() == copy.execute(query).fetchall()
        assert copy.execute("SELECT count(*) FROM pi4.access_events").fetchone()[0] > 0
        assert copy.execute("SELECT count(*) FROM pi4.site_revisions").fetchone()[0] > 0
    print("PostgreSQL backup and restore checks passed")


def restricted():
    return psycopg.connect(host="127.0.0.1", dbname=clean, port=port, user=runtime,
                           password=web_password, options="-c lock_timeout=5s")


class DatabaseCases(unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(restricted())
        self.addCleanup(self.db.rollback)
        self.order, self.kind = uuid4(), uuid4()
        self.db.execute("INSERT INTO pi4.orders(id,doctor_name,patient_name) VALUES(%s,'D','P')", (self.order,))
        self.db.execute("INSERT INTO pi4.work_types(id,name) VALUES(%s,'Tipo')", (self.kind,))
        self.db.execute("INSERT INTO pi4.work_type_stages VALUES(gen_random_uuid(),%s,1,'Etapa')", (self.kind,))

    @unittest.skipUnless(operational and "--sql-only" not in sys.argv, "Requires OP-01 and Django")
    def test_database_workflow_switch(self):
        from api.v1.production import _workflow_tables_ready

        with connect(port, password, database=clean, autocommit=True) as owner:
            # The development switch must refuse this disposable server.
            with self.assertRaises(psycopg.errors.RaiseException):
                owner.execute((repo / "scripts/op01-workflow.sql").read_text(encoding="utf-8"))
            self.assertTrue(_workflow_tables_ready())
            try:
                owner.execute("REVOKE EXECUTE ON PROCEDURE pi4.submit_order(uuid,uuid,text) "
                              "FROM pi4_runtime_development")
                self.assertFalse(_workflow_tables_ready())
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                    self.db.execute("CALL pi4.submit_order(NULL,NULL,NULL)")
            finally:
                owner.execute("GRANT EXECUTE ON PROCEDURE pi4.submit_order(uuid,uuid,text) "
                              "TO pi4_runtime_development")
            self.assertTrue(_workflow_tables_ready())

    @unittest.skipUnless(final and "--sql-only" not in sys.argv, "Requires 014 schema and Django")
    def test_odontogram_write_guard_and_clinic_isolation(self):
        from core_http_cases import CoreCases, send

        fixture = CoreCases("test_clinics_reports_and_scope")
        fixture.setUp()
        clinic_a_user, clinic_a_client = fixture.account("CLINIC", fixture.a)
        clinic_b_user, clinic_b_client = fixture.account("CLINIC", fixture.b)
        patient_a = fixture.post("patient-records", {"name": "Paciente A Odonto", "clinicId": fixture.a, "nif": "123456789"})
        patient_b = fixture.post("patient-records", {"name": "Paciente B Odonto", "clinicId": fixture.b, "nif": "987654321"})
        kind = fixture.post("work-types", {"name": "Coroa Odonto", "stages": ["Modelação"]})
        order_a = fixture.post("orders", {"clinicId": fixture.a, "doctor": {"name": "Dr A"},
                                          "patient": {"id": patient_a["id"]}, "works": [{"workTypeId": kind["id"]}]})
        work_a_id = order_a["works"][0]["id"]

        caps = send(fixture.client, "get", "odontogram/capabilities", expected=200)
        self.assertTrue(caps["odontogram"])
        self.assertFalse(caps["odontogramWritesEnabled"])

        # Writes must be blocked by default even though migration 014 schema is active.
        blocked_admin = send(fixture.client, "put", f"patient-records/{patient_a['id']}/odontogram",
                             {"teeth": [{"fdiCode": 11, "status": "PLANNED"}]}, expected=403)
        self.assertEqual(blocked_admin.json()["error"]["code"], "ODONTOGRAM_WRITES_DISABLED")
        blocked_admin_work = send(fixture.client, "put", f"works/{work_a_id}/odontogram",
                                  {"teeth": [11]}, expected=403)
        self.assertEqual(blocked_admin_work.json()["error"]["code"], "ODONTOGRAM_WRITES_DISABLED")
        blocked_clinic_work = send(clinic_a_client, "put", f"works/{work_a_id}/odontogram",
                                   {"teeth": [11]}, expected=403)
        self.assertEqual(blocked_clinic_work.json()["error"]["code"], "ODONTOGRAM_WRITES_DISABLED")

        # Cross-clinic isolation on patient details, odontogram and work odontogram.
        send(clinic_a_client, "get", f"patient-records/{patient_a['id']}", expected=200)
        send(clinic_a_client, "get", f"patient-records/{patient_b['id']}", expected=404)
        send(clinic_a_client, "get", f"patient-records/{patient_a['id']}/odontogram", expected=200)
        send(clinic_a_client, "get", f"patient-records/{patient_b['id']}/odontogram", expected=404)
        send(clinic_a_client, "get", f"works/{work_a_id}/odontogram", expected=200)
        send(clinic_b_client, "get", f"works/{work_a_id}/odontogram", expected=404)
        send(clinic_b_client, "get", f"patient-records/{patient_a['id']}/odontogram", expected=404)

        # Ensure zero odontogram rows were written while guard is disabled.
        with connect(port, password, database=clean) as owner:
            self.assertEqual(owner.execute("SELECT count(*) FROM pi4.tooth_definitions").fetchone(), (52,))
            self.assertEqual(owner.execute("SELECT count(*) FROM pi4.patient_odontogram").fetchone(), (0,))
            self.assertEqual(owner.execute("SELECT count(*) FROM pi4.work_teeth").fetchone(), (0,))

    def test_denials_and_constraints(self):
        for statement in (
            "CREATE TABLE pi4.unauthorized(id int)", "SELECT * FROM pi4.schema_migrations",
            "DELETE FROM pi4.admin_audit_events", "UPDATE pi4.admin_audit_events SET outcome='x'",
            "TRUNCATE pi4.admin_audit_events", "DELETE FROM pi4.works",
            "INSERT INTO pi4.work_stages DEFAULT VALUES", "UPDATE pi4.works SET position=2",
        ):
            with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.db.transaction():
                self.db.execute(statement)
        if operational:
            for statement in (
                "INSERT INTO pi4.production_workflows DEFAULT VALUES",
                "INSERT INTO pi4.stage_executions DEFAULT VALUES",
                "UPDATE pi4.production_events SET operation='START'",
                "DELETE FROM pi4.production_notes", "TRUNCATE pi4.production_documents",
                "INSERT INTO pi4.production_notifications DEFAULT VALUES",
                "UPDATE pi4.orders SET patient_id=NULL", "UPDATE pi4.patients SET clinic_id=NULL",
            ):
                with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.db.transaction():
                    self.db.execute(statement)
        for statement, error in (
            ("UPDATE pi4.orders SET status='Aceite' WHERE id=%s", psycopg.errors.InsufficientPrivilege),
            ("INSERT INTO pi4.orders(id,doctor_name,patient_name) VALUES(%s,'D','P')", psycopg.errors.UniqueViolation),
            ("INSERT INTO pi4.orders(id,doctor_name,patient_name) VALUES(gen_random_uuid(),' ','P')", psycopg.errors.CheckViolation),
            ("INSERT INTO pi4.works(id,order_id,work_type_id) VALUES(gen_random_uuid(),gen_random_uuid(),%s)", psycopg.errors.ForeignKeyViolation),
        ):
            with self.assertRaises(error), self.db.transaction():
                self.db.execute(statement, (self.kind if 'works' in statement else self.order,) if '%s' in statement else ())
        self.db.commit()
        with connect(port, password, database=clean) as owner:
            with self.assertRaises(psycopg.errors.CheckViolation), owner.transaction():
                owner.execute("UPDATE pi4.orders SET status='Aceite' WHERE id=%s", (self.order,))
            owner.execute("UPDATE pi4.orders SET status='Por aceitar' WHERE id=%s", (self.order,))
        self.assertEqual(self.db.execute("SELECT status FROM pi4.v_orders_summary WHERE id=%s", (self.order,)).fetchone(), ("Por aceitar",))

    def test_concurrent_append_and_immutable_history(self):
        self.db.commit()

        def append(_):
            with restricted() as other:
                return other.execute("""INSERT INTO pi4.works(id,order_id,work_type_id)
                    VALUES(gen_random_uuid(),%s,%s) RETURNING position""", (self.order, self.kind)).fetchone()[0]

        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sorted(pool.map(append, range(4))), [1, 2, 3, 4])
        self.db.execute("DELETE FROM pi4.work_type_stages WHERE work_type_id=%s", (self.kind,))
        self.assertEqual(self.db.execute("""SELECT count(*) FROM pi4.v_works_summary
            WHERE order_id=%s AND stage_count=1""", (self.order,)).fetchone(), (4,))
        with self.assertRaises(psycopg.errors.CheckViolation), self.db.transaction():
            self.db.execute("INSERT INTO pi4.works(id,order_id,work_type_id) VALUES(gen_random_uuid(),%s,%s)",
                            (self.order, self.kind))
        with connect(port, password, database=clean) as owner:
            with self.assertRaises(psycopg.errors.CheckViolation), owner.transaction():
                owner.execute("DELETE FROM pi4.work_stages")


def exercise_clients():
    import json
    import shutil
    from threading import Thread
    from wsgiref.simple_server import make_server
    from django.core.wsgi import get_wsgi_application
    from core_http_cases import CoreCases, send

    fixture = CoreCases("test_clinics_reports_and_scope")
    fixture.setUp()
    user, _ = fixture.account("CLINIC", fixture.a)
    other, _ = fixture.account("CLINIC", fixture.b)
    collaborator, _ = fixture.account("COLLABORATOR")
    for name, clinic in [("A", fixture.a), ("B", fixture.b)]:
        send(fixture.client, "post", "admin/doctors", {
            "name": f"Dra. Clínica {name}", "email": f"clinic-{name}@example.test",
            "licenseNumber": f"TEST-{name}", "specialty": "Teste", "phone": "912345678",
            "clinicIds": [clinic],
        }, 201)
        patient = {"name": f"Paciente {name}"}
        if operational:
            pk = fixture.post("patient-records", {**patient, "clinicId": clinic})["id"]
            patient = {"id": pk}
        kind = fixture.post("work-types", {"name": f"Trabalho {name}", "stages": ["Etapa interna"]})
        fixture.post("orders", {"clinicId": clinic, "doctor": {"name": "Teste"},
                                "patient": patient, "works": [{"workTypeId": kind["id"]}]})
    with make_server("127.0.0.1", 0, get_wsgi_application()) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            commands = []
            if "--chromium" in sys.argv:
                if not final:
                    raise RuntimeError("Chromium requires --final")
                commands.append(["node", "test/chromium.mjs"])
            if "--web" in sys.argv:
                commands.append(["node", "--experimental-transform-types", "test/core-contract.mjs"])
            for command in commands:
                subprocess.run(command,
                               cwd=(repo.parent / "PI4-Web").resolve(), check=True, timeout=90, env={
                                   **os.environ, "PI4_TEST_EMAIL": fixture.admin.email,
                                   "PI4_TEST_CLINIC": user.email,
                                   "PI4_TEST_PASSWORD": "Synthetic!Password2026",
                                   "PI4_TEST_ORIGIN": f"http://127.0.0.1:{server.server_port}"})
            def android(flavor, test, account, **extras):
                project = (repo.parent / "PI4-Mobile-Clinica/mobile_colaborador").resolve()
                with tempfile.TemporaryDirectory() as temp:
                    config = Path(temp) / "android.json"
                    config.write_text(json.dumps({
                        "PI4_API_BASE_URL": f"http://10.0.2.2:{server.server_port}/api/v1",
                        "PI4_TEST_EMAIL": account.email, "PI4_TEST_PASSWORD": "Synthetic!Password2026",
                        "PI4_CAPTURE_EVIDENCE": os.environ.get("PI4_CAPTURE_EVIDENCE") == "1",
                        **extras,
                    }), encoding="utf-8")
                    target = f"integration_test/{test}_acceptance_test.dart"
                    runner = (["drive", "--no-dds", "--driver=test_driver/acceptance.dart", "--target", target]
                              if "--drive" in sys.argv else ["test", target])
                    subprocess.run([shutil.which("flutter"), *runner,
                                    "--flavor", flavor, "-d", os.environ.get("PI4_ANDROID_DEVICE", "emulator-5554"),
                                    f"--dart-define-from-file={config}"], check=True, timeout=900,
                                   env={**os.environ, "PI4_TEST_PACKAGE": "1"},
                                   cwd=project)

            if "--clinic" in sys.argv:
                android("clinica", "clinic", user, PI4_TEST_REGISTRY=operational, PI4_TEST_OTHER=other.email)
            if "--collaborator" in sys.argv:
                recipient, _ = fixture.account("COLLABORATOR")
                for person in (collaborator, recipient):
                    send(fixture.client, "patch", f"admin/eligibilities/{person.id}", {"active": True})
                kind = fixture.post("work-types", {"name": "Nome na captura", "stages": ["Preparação", "Revisão"]})
                order = fixture.post("orders", {"doctor": {"name": "D"}, "patient": {"name": "P"},
                                                "works": [{"workTypeId": kind["id"]}]})
                for status in ("Por aceitar", "Aceite"):
                    send(fixture.client, "patch", "orders/" + order["id"] + "/status", {"status": status})
                android("colaborador", "operational", collaborator,
                        PI4_TEST_FORWARD_EMAIL=recipient.email, PI4_TEST_FORWARD_USER_ID=str(recipient.id))
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    if not operational and "--collaborator" in sys.argv:
        raise SystemExit("O teste do colaborador requer OP-01.")
    for key in list(os.environ):
        if key.startswith(("PG", "NEON_")) or key == "MIGRATION_TARGET":
            del os.environ[key]
    with helpers["cluster"]() as (port, password), tempfile.TemporaryDirectory() as documents:
        web_password = secrets.token_hex(32)
        install()
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(DatabaseCases)
        if "--sql-only" not in sys.argv:
            sys.path.insert(0, str(here.parent))
            os.environ.update(DJANGO_SETTINGS_MODULE="config.settings", DJANGO_ALLOWED_HOSTS="testserver,127.0.0.1,10.0.2.2",
                              PI4_DB_TARGET="local", PI4_DB_SCHEMA="pi4", PI4_DB_NAME=clean,
                              PI4_DB_HOST="127.0.0.1", PI4_DB_PORT=str(port), PI4_DB_USER=runtime,
                              PI4_DB_PASSWORD=web_password, PI4_ADMIN_AUDIT_ENABLED="true",
                              PI4_OPERATIONAL_WORKFLOW_ENABLED="true" if operational else "false",
                              PI4_PRIVATE_DOCUMENT_ROOT=str(Path(documents) / "private"),
                              PI4_SITE_ROOT=str(Path(documents) / "site"), PI4_STORAGE="local",
                              PI4_ACCESS_LOG_ENABLED="true" if final else "false")
            import django
            django.setup()
            from core_http_cases import CoreCases
            suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(CoreCases))
            if final:
                from site_http_cases import SiteCases
                suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(SiteCases))
        ok = unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()
        if "--sql-only" not in sys.argv:
            from django.db import connections
            try:
                if ok and {"--web", "--chromium", "--clinic", "--collaborator"}.intersection(sys.argv):
                    exercise_clients()
                if ok and final:
                    restore_check()
            finally:
                connections.close_all()
        sys.exit(0 if ok else 1)
