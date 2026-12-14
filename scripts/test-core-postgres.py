"""DB-05 acceptance on disposable PostgreSQL. No service or Neon credentials."""
import os
import runpy
import secrets
import subprocess
import sys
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
clean, upgrade = "pi4_core_test", "pi4_upgrade_test"


def migrate(database, target=None):
    command = ["node", "scripts/migrate.mjs"]
    if target:
        command += ["--to", target]
    subprocess.run(command, cwd=repo, check=True, env={
        **os.environ, "DB_TARGET": "local",
        "DATABASE_URL": f"postgresql://pi4test:{password}@127.0.0.1:{port}/{database}",
    })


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
        migrate(name)
        migrate(name)
        with connect(port, password, database=name) as db:
            db.execute(grants)
            db.execute("GRANT EXECUTE ON FUNCTION pi4.admin_audit_changed_fields_valid(text,text,jsonb) TO pi4_runtime_development")
            db.execute((repo / "scripts/db05-runtime.sql").read_text(encoding="utf-8"))
            if name == clean:
                db.execute("GRANT UPDATE(status) ON pi4.orders TO pi4_runtime_development")
            assert db.execute("SELECT count(*) FROM pi4.schema_migrations").fetchone() == (10,)
            if name == upgrade:
                assert db.execute("SELECT status,work_count FROM pi4.v_orders_summary").fetchone() == ("Novo", 1)
                assert db.execute("SELECT name_snapshot FROM pi4.work_stages").fetchone() == ("Histórico",)
                print([row[:2] for row in db.execute((repo / "queries/inventory_pi4_objects.sql")
                                                      .read_text(encoding="utf-8")) if not row[3]])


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

    def test_denials_and_constraints(self):
        for statement in (
            "CREATE TABLE pi4.unauthorized(id int)", "SELECT * FROM pi4.schema_migrations",
            "DELETE FROM pi4.admin_audit_events", "UPDATE pi4.admin_audit_events SET outcome='x'",
            "TRUNCATE pi4.admin_audit_events", "DELETE FROM pi4.works",
            "INSERT INTO pi4.work_stages DEFAULT VALUES", "UPDATE pi4.works SET position=2",
        ):
            with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.db.transaction():
                self.db.execute(statement)
        for statement, error in (
            ("UPDATE pi4.orders SET status='Aceite' WHERE id=%s", psycopg.errors.CheckViolation),
            ("INSERT INTO pi4.orders(id,doctor_name,patient_name) VALUES(%s,'D','P')", psycopg.errors.UniqueViolation),
            ("INSERT INTO pi4.orders(id,doctor_name,patient_name) VALUES(gen_random_uuid(),' ','P')", psycopg.errors.CheckViolation),
            ("INSERT INTO pi4.works(id,order_id,work_type_id) VALUES(gen_random_uuid(),gen_random_uuid(),%s)", psycopg.errors.ForeignKeyViolation),
        ):
            with self.assertRaises(error), self.db.transaction():
                self.db.execute(statement, (self.kind if 'works' in statement else self.order,) if '%s' in statement else ())
        self.db.execute("UPDATE pi4.orders SET status='Por aceitar' WHERE id=%s", (self.order,))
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
    import tempfile
    from threading import Thread
    from wsgiref.simple_server import make_server
    from django.core.wsgi import get_wsgi_application
    from core_http_cases import CoreCases, send

    fixture = CoreCases("test_clinics_reports_and_scope")
    fixture.setUp()
    user, _ = fixture.account("CLINIC", fixture.a)
    for name, clinic in [("A", fixture.a), ("B", fixture.b)]:
        send(fixture.client, "post", "admin/doctors", {
            "name": f"Dra. Clínica {name}", "email": f"clinic-{name}@example.test",
            "licenseNumber": f"TEST-{name}", "specialty": "Teste", "phone": "912345678",
            "clinicIds": [clinic],
        }, 201)
        fixture.post("orders", {"clinicId": clinic, "doctor": {"name": "Teste"},
                                "patient": {"name": f"Paciente {name}"}})
    with make_server("127.0.0.1", 0, get_wsgi_application()) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            if "--web" in sys.argv:
                subprocess.run(["node", "--experimental-transform-types", "test/core-contract.mjs"],
                               cwd=repo.parent / "PI4-Web", check=True, timeout=90, env={
                                   **os.environ, "PI4_TEST_EMAIL": fixture.admin.email,
                                   "PI4_TEST_CLINIC": user.email,
                                   "PI4_TEST_PASSWORD": "Synthetic!Password2026",
                                   "PI4_TEST_ORIGIN": f"http://127.0.0.1:{server.server_port}"})
            if "--clinic" in sys.argv:
                with tempfile.TemporaryDirectory() as temp:
                    config = Path(temp) / "clinic.json"
                    config.write_text(json.dumps({
                        "PI4_API_BASE_URL": f"http://10.0.2.2:{server.server_port}/api/v1",
                        "PI4_TEST_EMAIL": user.email, "PI4_TEST_PASSWORD": "Synthetic!Password2026",
                    }), encoding="utf-8")
                    subprocess.run([shutil.which("flutter"), "test", "integration_test/clinic_acceptance_test.dart",
                                    "--flavor", "clinica", "-d", os.environ["PI4_ANDROID_DEVICE"],
                                    f"--dart-define-from-file={config}"], check=True, timeout=600,
                                   cwd=repo.parent / "PI4-Mobile-Clinica/mobile_colaborador")
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    for key in list(os.environ):
        if key.startswith(("PG", "NEON_")) or key == "MIGRATION_TARGET":
            del os.environ[key]
    with helpers["cluster"]() as (port, password):
        web_password = secrets.token_hex(32)
        install()
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(DatabaseCases)
        if "--sql-only" not in sys.argv:
            sys.path.insert(0, str(here.parent))
            os.environ.update(DJANGO_SETTINGS_MODULE="config.settings", DJANGO_ALLOWED_HOSTS="testserver,127.0.0.1,10.0.2.2",
                              PI4_DB_TARGET="local", PI4_DB_SCHEMA="pi4", PI4_DB_NAME=clean,
                              PI4_DB_HOST="127.0.0.1", PI4_DB_PORT=str(port), PI4_DB_USER=runtime,
                              PI4_DB_PASSWORD=web_password, PI4_ADMIN_AUDIT_ENABLED="true")
            import django
            django.setup()
            from core_http_cases import CoreCases
            suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(CoreCases))
        ok = unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()
        if "--sql-only" not in sys.argv:
            from django.db import connections
            try:
                if ok and {"--web", "--clinic"}.intersection(sys.argv):
                    exercise_clients()
            finally:
                connections.close_all()
        sys.exit(0 if ok else 1)
