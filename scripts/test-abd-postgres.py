"""Exercise the ABD proposals against a disposable, loopback-only PostgreSQL 18."""

import hashlib
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
from psycopg import sql as pg_sql


ROOT = Path(__file__).resolve().parents[1]
DATABASE_REPO = ROOT.parent / "PI4-Database"
DATABASE = "pi4_abd_test"
HOST = "127.0.0.1"
OWNER = "pi4test"
ADMIN, COLLABORATOR, CLINIC_USER, INACTIVE, NO_ROLE = map(UUID, [
    f"00000000-0000-0000-0000-{number:012d}" for number in range(1, 6)
])
USERS = "/api/v1/admin/users"
CALL = "CALL pi4.revoke_user_sessions_audited(%s, %s, NULL)"


def sql(directory, file):
    return (DATABASE_REPO / directory / file).read_text(encoding="utf-8")


def postgres(program, *arguments):
    default_bin = r"D:\PostgreSQL\18\bin" if os.name == "nt" else "/usr/local/pgsql/bin"
    executable = Path(os.environ.get("POSTGRES_BIN", default_bin)) / (
        f"{program}.exe" if os.name == "nt" else program
    )
    subprocess.run([str(executable), *map(str, arguments)], check=True, timeout=45)


@contextmanager
def cluster():
    with tempfile.TemporaryDirectory(prefix="pi4-abd-") as temporary:
        root = Path(temporary)
        data = root / "data"
        password = secrets.token_hex(32)
        password_file = root / "bootstrap-password.txt"
        password_file.write_text(password, encoding="ascii")
        with socket.socket() as listener:
            listener.bind((HOST, 0))
            port = listener.getsockname()[1]
        try:
            postgres("initdb", "--no-sync", "-D", data, "-U", OWNER, "--auth=scram-sha-256",
                     f"--pwfile={password_file}", "--encoding=UTF8", "--locale=C")
        finally:
            password_file.unlink()
        postgres("pg_ctl", "-D", data, "-l", root / "postgres.log",
                 "-o", f"-h {HOST} -p {port}", "-t", "20", "-w", "start")
        try:
            yield port, password
        finally:
            postgres("pg_ctl", "-D", data, "-m", "fast", "-w", "stop")


def connect(port, password, *, database=DATABASE, autocommit=False):
    return psycopg.connect(host=HOST, port=port, dbname=database, user=OWNER,
                           password=password, connect_timeout=5, autocommit=autocommit)


def create_roles(port, password, web_password):
    with connect(port, password, database="postgres", autocommit=True) as db:
        version = int(db.execute("SHOW server_version_num").fetchone()[0])
        if version // 10000 != 18:
            raise RuntimeError(f"O ensaio exige PostgreSQL 18. Encontrado: {version}")
        db.execute("CREATE ROLE abd_reader; CREATE ROLE abd_view_only; CREATE ROLE abd_command; CREATE ROLE abd_no_audit")
        db.execute(pg_sql.SQL("CREATE ROLE abd_web LOGIN PASSWORD {}").format(pg_sql.Literal(web_password)))


def install(port, password, database):
    with connect(port, password, database="postgres", autocommit=True) as db:
        db.execute(pg_sql.SQL("CREATE DATABASE {}").format(pg_sql.Identifier(database)))
    with connect(port, password, database=database) as db:
        db.execute("CREATE SCHEMA pi4")
        for file in ("001_order_capture.sql", "002_auth_sessions.sql"):
            db.execute(sql("migrations", file))
        db.execute(sql("proposals", "2026-12-02-abd-read-views.sql"))
        db.execute(sql("migrations", "003_doctors.sql"))
        for file in (
            "2026-12-02-abd-doctor-clinics-view.sql",
            "005_admin_audit.sql",
            "2026-12-02-abd-audited-session-revocation.sql",
        ):
            db.execute(sql("proposals", file))
        db.execute("""
            GRANT USAGE ON SCHEMA pi4 TO abd_reader, abd_view_only, abd_command, abd_no_audit;

            GRANT SELECT ON pi4.v_admin_users, pi4.v_collaborators, pi4.v_orders_summary,
              pi4.v_works_summary, pi4.v_work_stages, pi4.v_dashboard_statistics,
              pi4.v_doctors_clinics TO abd_reader;
            GRANT SELECT ON pi4.v_admin_users TO abd_view_only;
            GRANT SELECT (id, email, display_name, active, created_at) ON pi4.users TO abd_reader;
            GRANT SELECT (user_id, expires_at, revoked_at) ON pi4.auth_sessions TO abd_reader;
            GRANT SELECT (id, clinic_id, created_at) ON pi4.orders TO abd_reader;
            GRANT SELECT (id, name) ON pi4.doctors TO abd_reader;
            GRANT SELECT ON pi4.user_roles, pi4.clinic_memberships, pi4.clinics,
              pi4.collaborator_permissions, pi4.works, pi4.work_stages, pi4.doctor_clinics
              TO abd_reader;

            GRANT EXECUTE ON PROCEDURE pi4.revoke_user_sessions_audited(uuid, uuid)
              TO abd_command, abd_no_audit;
            GRANT SELECT (id, active), UPDATE (active) ON pi4.users TO abd_command, abd_no_audit;
            GRANT SELECT ON pi4.user_roles TO abd_command, abd_no_audit;
            GRANT SELECT (user_id, revoked_at), UPDATE (revoked_at) ON pi4.auth_sessions
              TO abd_command, abd_no_audit;
            GRANT INSERT (id, actor_user_id, entity_type, entity_id, operation, changed_fields)
              ON pi4.admin_audit_events TO abd_command;
            GRANT EXECUTE ON FUNCTION pi4.admin_audit_changed_fields_valid(text, text, jsonb)
              TO abd_command;

            GRANT USAGE ON SCHEMA pi4 TO abd_web;
            GRANT SELECT ON pi4.v_admin_users, pi4.users, pi4.user_roles,
              pi4.clinic_memberships, pi4.clinics, pi4.collaborator_permissions,
              pi4.auth_sessions TO abd_web;
            GRANT INSERT ON pi4.auth_sessions TO abd_web;
        """)


class AbdCases(unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(connect(self.port, self.password, database=self.database))
        self.addCleanup(self.db.rollback)

    def seed(self):
        with self.db.cursor() as cursor:
            self.clinic = UUID(int=10)
            self.work_type = UUID(int=11)
            self.order_a, self.order_b = UUID(int=20), UUID(int=21)
            self.work_a, self.work_b, self.work_c = UUID(int=30), UUID(int=31), UUID(int=32)
            self.doctor, self.unrelated_doctor = UUID(int=40), UUID(int=41)
            cursor.execute("INSERT INTO pi4.clinics (id, name) VALUES (%s, 'Clínica ABD')", (self.clinic,))
            cursor.executemany("""
                INSERT INTO pi4.users (id, email, display_name, password_hash, active)
                VALUES (%s, %s, %s, repeat('x', 48), %s)
            """, [
                (ADMIN, "admin@example.test", "Administrador", True),
                (COLLABORATOR, "staff@example.test", "Colaborador", True),
                (CLINIC_USER, "clinic@example.test", "Clínica", True),
                (INACTIVE, "inactive@example.test", "Inativo", False),
                (NO_ROLE, "no-role@example.test", "Sem perfil", True),
            ])
            cursor.executemany("INSERT INTO pi4.user_roles VALUES (%s, %s)", [
                (ADMIN, "ADMIN"), (COLLABORATOR, "COLLABORATOR"),
                (CLINIC_USER, "CLINIC"), (INACTIVE, "COLLABORATOR"),
            ])
            cursor.execute("INSERT INTO pi4.clinic_memberships VALUES (%s, %s)", (CLINIC_USER, self.clinic))
            cursor.execute("INSERT INTO pi4.collaborator_permissions VALUES (%s, true, false)", (COLLABORATOR,))
            cursor.execute("INSERT INTO pi4.work_types VALUES (%s, 'Catálogo', true)", (self.work_type,))
            cursor.executemany("""
                INSERT INTO pi4.orders (id, clinic_id, doctor_name, patient_name)
                VALUES (%s, %s, 'Médico sintético', 'Paciente sintético')
            """, [(self.order_a, self.clinic), (self.order_b, None)])
            cursor.executemany("INSERT INTO pi4.works VALUES (%s, %s, %s, %s, %s)", [
                (self.work_a, self.order_a, 1, self.work_type, "Tipo histórico"),
                (self.work_b, self.order_a, 2, self.work_type, "Outro tipo"),
                (self.work_c, self.order_b, 1, self.work_type, "Tipo histórico"),
            ])
            cursor.executemany("INSERT INTO pi4.work_stages VALUES (%s, %s, %s, %s)", [
                (UUID(int=50), self.work_a, 1, "Preparação"), (UUID(int=51), self.work_a, 2, "Revisão"),
                (UUID(int=52), self.work_b, 1, "Preparação"), (UUID(int=53), self.work_c, 1, "Revisão"),
            ])
            cursor.executemany("""
                INSERT INTO pi4.doctors (id, name, email, phone, license_number, specialty)
                VALUES (%s, %s, 'doctor@example.test', '000', %s, 'Especialidade sintética')
            """, [(self.doctor, "Médico associado", "ABD-1"), (self.unrelated_doctor, "Médico sem clínica", "ABD-2")])
            cursor.execute("""
                INSERT INTO pi4.doctor_clinics (id, doctor_id, clinic_id) VALUES (%s, %s, %s)
            """, (UUID(int=42), self.doctor, self.clinic))

    def session(self, user_id, *, duration="1 day", revoked=False, cookie=None):
        session_id = uuid4()
        hash_value = hashlib.sha256((cookie or str(session_id)).encode()).hexdigest()
        self.db.execute("""
            INSERT INTO pi4.auth_sessions (id, user_id, token_hash, created_at, expires_at, revoked_at)
            VALUES (%s, %s, %s, now() - interval '2 days', now() + %s::interval,
              CASE WHEN %s THEN now() END)
        """, (session_id, user_id, hash_value, duration, revoked))
        return session_id

    def denied(self, statement, params=None, code="42501"):
        with self.assertRaises(psycopg.Error) as error, self.db.transaction():
            self.db.execute(statement, params)
        self.assertEqual(error.exception.sqlstate, code)

    def test_views_match_sources_and_show_empty_states(self):
        self.assertEqual(self.db.execute("SELECT * FROM pi4.v_dashboard_statistics").fetchone(), (0, 0, 0, 0))
        for name in ("v_admin_users", "v_collaborators", "v_orders_summary", "v_works_summary", "v_work_stages", "v_doctors_clinics"):
            result = self.db.execute(pg_sql.SQL("SELECT count(*) FROM pi4.{}").format(pg_sql.Identifier(name)))
            self.assertEqual(result.fetchone(), (0,))
        self.seed()
        self.session(COLLABORATOR)
        self.session(COLLABORATOR, duration="-1 day")
        self.session(COLLABORATOR, revoked=True)
        self.db.execute("SET LOCAL ROLE abd_reader")
        self.assertEqual(self.db.execute("SELECT * FROM pi4.v_dashboard_statistics").fetchone(), (2, 3, 4, 1))
        self.assertEqual(self.db.execute("""
            SELECT id, role_code, clinic_id, clinic_name, can_create_orders, can_create_works, active_sessions
            FROM pi4.v_admin_users ORDER BY id
        """).fetchall(), [
            (ADMIN, "ADMIN", None, None, True, True, 0),
            (COLLABORATOR, "COLLABORATOR", None, None, True, False, 1),
            (CLINIC_USER, "CLINIC", self.clinic, "Clínica ABD", False, False, 0),
            (INACTIVE, "COLLABORATOR", None, None, False, False, 0),
            (NO_ROLE, None, None, None, False, False, 0),
        ])
        self.assertEqual(self.db.execute("SELECT id, active FROM pi4.v_collaborators ORDER BY id").fetchall(),
                         [(COLLABORATOR, True), (INACTIVE, False)])
        self.assertEqual(self.db.execute("SELECT id, clinic_id, work_count FROM pi4.v_orders_summary ORDER BY id").fetchall(),
                         [(self.order_a, self.clinic, 2), (self.order_b, None, 1)])
        self.assertEqual(self.db.execute("SELECT id, type_name_snapshot, stage_count FROM pi4.v_works_summary ORDER BY id").fetchall(),
                         [(self.work_a, "Tipo histórico", 2), (self.work_b, "Outro tipo", 1), (self.work_c, "Tipo histórico", 1)])
        self.assertEqual(self.db.execute("""
            SELECT order_id, position, name_snapshot FROM pi4.v_work_stages WHERE work_id = %s ORDER BY position
        """, (self.work_a,)).fetchall(), [(self.order_a, 1, "Preparação"), (self.order_a, 2, "Revisão")])
        self.assertEqual(self.db.execute("SELECT doctor_id, clinic_id FROM pi4.v_doctors_clinics ORDER BY doctor_id").fetchall(),
                         [(self.doctor, self.clinic), (self.unrelated_doctor, None)])

    def test_order_summary_preserves_empty_order_if_optional_migration_is_present(self):
        self.db.execute(sql("migrations", "007_order_optional_works.sql"))
        order = uuid4()
        self.db.execute("INSERT INTO pi4.orders (id, doctor_name, patient_name) VALUES (%s, 'Sintético', 'Sintético')", (order,))
        self.assertEqual(self.db.execute("SELECT work_count FROM pi4.v_orders_summary WHERE id = %s", (order,)).fetchone(), (0,))

    def test_catalog_privileges_and_read_plans(self):
        self.seed()
        self.db.execute("CREATE MATERIALIZED VIEW pi4.abd_catalog_fixture AS SELECT 1 AS test")
        self.db.execute("ANALYZE pi4.users, pi4.user_roles, pi4.auth_sessions, pi4.works, pi4.work_stages")
        objects = self.db.execute(sql("queries", "inventory_pi4_objects.sql")).fetchall()
        self.assertEqual(sum(kind == "view" for kind, *_ in objects), 7)
        self.assertEqual(sum(kind == "materialized view" for kind, *_ in objects), 1)
        self.assertEqual(sum(kind == "procedure" for kind, *_ in objects), 1)
        self.assertTrue(any(kind == "trigger" and internal for kind, _, _, internal, *_ in objects))
        self.assertTrue(all(not definer for kind, _, _, _, definer, *_ in objects if kind in {"function", "procedure"}))
        self.assertEqual(self.db.execute("""
            SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            CROSS JOIN LATERAL aclexplode(COALESCE(c.relacl, acldefault('r', c.relowner))) a
            WHERE n.nspname = 'pi4' AND c.relkind = 'v' AND a.grantee = 0
        """).fetchone(), (0,))
        self.db.execute("SET LOCAL ROLE abd_view_only")
        self.denied("SELECT * FROM pi4.v_admin_users")
        self.db.execute("SET LOCAL ROLE abd_reader")
        for statement in (
            "SELECT password_hash FROM pi4.users",
            "SELECT token_hash FROM pi4.auth_sessions",
            "SELECT patient_name FROM pi4.orders",
            "SELECT email FROM pi4.doctors",
            "INSERT INTO pi4.work_stages (id) VALUES (gen_random_uuid())",
        ):
            self.denied(statement)
        self.assertEqual(self.db.execute("""
            SELECT has_table_privilege(current_user, 'pi4.v_work_stages', 'INSERT,UPDATE,DELETE')
        """).fetchone(), (False,))
        self.denied("INSERT INTO pi4.v_work_stages (id) VALUES (gen_random_uuid())", code="55000")
        self.denied(CALL, (ADMIN, COLLABORATOR))

        for name, query, params in (
            ("admin", "SELECT * FROM pi4.v_admin_users ORDER BY display_name, email, id LIMIT 500", ()),
            ("etapas", "SELECT * FROM pi4.v_work_stages WHERE work_id = %s ORDER BY position", (self.work_a,)),
            ("dashboard", "SELECT * FROM pi4.v_dashboard_statistics", ()),
        ):
            plan = self.db.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + query, params).fetchone()[0][0]
            print(f"EXPLAIN {name}: {plan['Plan']['Actual Rows']} linha(s), {plan['Execution Time']} ms")

    def test_call_valid_invalid_and_audit_failure(self):
        self.seed()
        live = self.session(COLLABORATOR)
        expired = self.session(COLLABORATOR, duration="-1 day")
        other = self.session(CLINIC_USER)
        revoked = self.session(COLLABORATOR, revoked=True)
        self.db.execute("SET LOCAL ROLE abd_no_audit")
        self.denied(CALL, (ADMIN, COLLABORATOR))
        self.db.execute("RESET ROLE")
        before = dict(self.db.execute("SELECT id, revoked_at FROM pi4.auth_sessions").fetchall())
        self.assertIsNone(before[live])
        self.assertIsNone(before[expired])
        self.assertEqual(self.db.execute("SELECT count(*) FROM pi4.admin_audit_events").fetchone(), (0,))

        self.db.execute("SET LOCAL ROLE abd_command")
        self.denied(CALL, (COLLABORATOR, CLINIC_USER))
        self.denied(CALL, (ADMIN, uuid4()), "P0002")
        self.assertEqual(self.db.execute(CALL, (ADMIN, COLLABORATOR)).fetchone(), (2,))
        self.assertEqual(self.db.execute(CALL, (ADMIN, COLLABORATOR)).fetchone(), (0,))
        self.db.execute("RESET ROLE")
        after = dict(self.db.execute("SELECT id, revoked_at FROM pi4.auth_sessions").fetchall())
        self.assertIsNone(after[other])
        self.assertEqual(after[revoked], before[revoked])
        self.assertIsNotNone(after[live])
        self.assertEqual(after[live], after[expired])
        self.assertEqual(self.db.execute("""
            SELECT actor_user_id, entity_type, entity_id, operation, changed_fields
            FROM pi4.admin_audit_events ORDER BY occurred_at
        """).fetchall(), [(ADMIN, "USER", COLLABORATOR, "SESSIONS_REVOKE", [])] * 2)
        self.denied("DELETE FROM pi4.admin_audit_events", code="23514")

    def test_call_concurrent_and_outer_rollback(self):
        self.seed()
        self.session(COLLABORATOR)
        self.session(COLLABORATOR)
        self.db.commit()
        with (
            connect(self.port, self.password, database=self.database) as first,
            connect(self.port, self.password, database=self.database) as second,
        ):
            for connection in (first, second):
                connection.execute("SET LOCAL ROLE abd_command")
                connection.execute("SET LOCAL lock_timeout = '10s'")
            self.assertEqual(first.execute(CALL, (ADMIN, COLLABORATOR)).fetchone(), (2,))

            def wait_for_lock():
                return second.execute(CALL, (ADMIN, COLLABORATOR)).fetchone()

            with ThreadPoolExecutor(max_workers=1) as pool:
                result = pool.submit(wait_for_lock)
                try:
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        blockers = self.db.execute("SELECT pg_blocking_pids(%s)", (second.info.backend_pid,)).fetchone()[0]
                        if first.info.backend_pid in blockers:
                            break
                        time.sleep(0.02)
                    else:
                        self.fail("A segunda revogação não aguardou o bloqueio do utilizador.")
                finally:
                    first.rollback()
                self.assertEqual(result.result(timeout=12), (2,))
                second.commit()

        self.assertEqual(self.db.execute("SELECT count(*) FROM pi4.admin_audit_events").fetchone(), (1,))
        self.assertEqual(self.db.execute("SELECT count(*) FROM pi4.auth_sessions WHERE revoked_at IS NOT NULL").fetchone(), (2,))

    def test_django_list_equivalence_permissions_and_query_count(self):
        from django.db import connection
        from django.test import Client, override_settings
        from django.test.utils import CaptureQueriesContext

        self.seed()
        admin_token, collaborator_token = secrets.token_urlsafe(48), secrets.token_urlsafe(48)
        self.session(ADMIN, cookie=admin_token)
        self.session(COLLABORATOR, cookie=collaborator_token)
        self.session(COLLABORATOR, duration="-1 day")
        self.session(COLLABORATOR, revoked=True)
        self.db.commit()
        client = Client()
        client.cookies["pi4_session"] = admin_token
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_database(), current_user, current_schema(), inet_server_port()")
            self.assertEqual(cursor.fetchone(), (DATABASE, "abd_web", "pi4", self.port))

        for filters in ({}, {"q": "staff"}, {"role": "COLLABORATOR", "active": "false"}, {"q": "ausente"}):
            with self.subTest(filters=filters):
                with override_settings(PI4_ABD_ADMIN_USERS_VIEW=False), CaptureQueriesContext(connection) as old_queries:
                    old = client.get(USERS, filters)
                with override_settings(PI4_ABD_ADMIN_USERS_VIEW=True), CaptureQueriesContext(connection) as new_queries:
                    new = client.get(USERS, filters)
                self.assertEqual((old.status_code, new.status_code), (200, 200))
                self.assertEqual(new.json(), old.json())
                self.assertTrue(any('"v_admin_users"' in query["sql"] for query in new_queries))
                if not filters:
                    self.assertLess(len(new_queries), len(old_queries))
                    print(f"Django lista: {len(old_queries)} consultas ORM, {len(new_queries)} com a view")
        with override_settings(PI4_ABD_ADMIN_USERS_VIEW=True):
            self.assertEqual(Client().get(USERS).status_code, 401)
            self.assertEqual(client.get(USERS, {"role": "UNKNOWN"}).status_code, 400)
            client.cookies["pi4_session"] = collaborator_token
            self.assertEqual(client.get(USERS).status_code, 403)


def main():
    for key in list(os.environ):
        if key.startswith("PG"):
            del os.environ[key]
    with cluster() as (port, password):
        web_password = secrets.token_hex(32)
        create_roles(port, password, web_password)
        # A comparação HTTP e a concorrência confirmam fixtures em bases próprias.
        sql_database = f"{DATABASE}_sql"
        concurrent_database = f"{DATABASE}_concurrency"
        for database in (DATABASE, sql_database, concurrent_database):
            install(port, password, database)
        sys.path.insert(0, str(ROOT))
        os.environ.update({
            "DJANGO_SETTINGS_MODULE": "config.settings",
            "DJANGO_ALLOWED_HOSTS": "testserver",
            "PI4_DB_TARGET": "local",
            "PI4_DB_SCHEMA": "pi4",
            "PI4_DB_NAME": DATABASE,
            "PI4_DB_HOST": HOST,
            "PI4_DB_PORT": str(port),
            "PI4_DB_USER": "abd_web",
            "PI4_DB_PASSWORD": web_password,
            "PI4_ABD_ADMIN_USERS_VIEW": "false",
        })
        import django
        django.setup()
        from django.db import connections

        AbdCases.port = port
        AbdCases.password = password
        try:
            suite = unittest.defaultTestLoader.loadTestsFromTestCase(AbdCases)
            committed_cases = {
                "test_call_concurrent_and_outer_rollback": concurrent_database,
                "test_django_list_equivalence_permissions_and_query_count": DATABASE,
            }
            for case in suite:
                method = case.id().rsplit(".", 1)[-1]
                case.database = committed_cases.get(method, sql_database)
            result = unittest.TextTestRunner(verbosity=2).run(suite)
            return 0 if result.wasSuccessful() else 1
        finally:
            connections.close_all()


if __name__ == "__main__":
    raise SystemExit(main())
