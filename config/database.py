import re
from pathlib import Path

import certifi

from django.core.exceptions import ImproperlyConfigured
from django.db import OperationalError
from psycopg import ProgrammingError
from psycopg.conninfo import conninfo_to_dict

NEON_DEVELOPMENT_BRANCH = "br-icy-hall-bjuudymk"
NEON_RUNTIME_ROLE = "pi4_runtime_development"
STAGING_ROLE = "pi4_runtime_staging"


def staging_identity(env):
    branch = env.get("PI4_NEON_BRANCH_ID", "")
    return (re.fullmatch(r"br-[a-z0-9-]{8,70}", branch) is not None
            and branch != NEON_DEVELOPMENT_BRANCH
            and env.get("PI4_APPROVED_STAGING_BRANCH") == branch)


def workflow_allowed(env, target):
    if target == "local":
        return (env.get("PI4_DB_NAME") in {"pi4_operational_test", "pi4_core_test"}
                and env.get("PI4_OPERATIONAL_WORKFLOW_ENABLED") == "true")
    if target == "staging":
        return (staging_identity(env) and env.get("PI4_NEON_READ_ONLY") == "false"
                and env.get("PI4_OPERATIONAL_WORKFLOW_ENABLED") == "true")
    # Whether the database has activated the workflow is checked with the runtime connection.
    return (target == "neon"
            and env.get("PI4_NEON_BRANCH_ID") == NEON_DEVELOPMENT_BRANCH
            and env.get("PI4_NEON_READ_ONLY", "true").lower() == "false"
            and env.get("PI4_OPERATIONAL_WORKFLOW_ENABLED", "true") == "true")


def database_for_target(env, target, schema):
    if target == "test":
        return {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": ":memory:",
        }

    options = {"options": f"-c search_path={schema},public"}
    if target == "local":
        name = env.get("PI4_DB_NAME", "pi4_dev")
        host = env.get("PI4_DB_HOST", "127.0.0.1")
        if host not in {"127.0.0.1", "::1", "localhost"} or not re.fullmatch(
            r"pi4_[a-z0-9_]+", name
        ):
            raise ImproperlyConfigured("O destino local exige loopback e uma base pi4_.")

        return {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": name,
            "USER": env.get("PI4_DB_USER", "pi4_runtime"),
            "PASSWORD": env.get("PI4_DB_PASSWORD", ""),
            "HOST": host,
            "PORT": env.get("PI4_DB_PORT", "5432"),
            "CONN_MAX_AGE": 0,
            "OPTIONS": options,
        }

    if target not in {"neon", "staging"}:
        raise ImproperlyConfigured("PI4_DB_TARGET deve ser local, neon, staging ou test.")

    staging = target == "staging"
    if staging:
        if schema != "pi4" or not staging_identity(env):
            raise ImproperlyConfigured("Confirme o ID aprovado da branch isolada de staging.")
    elif schema != "pi4" or env.get("PI4_NEON_BRANCH_ID") != NEON_DEVELOPMENT_BRANCH:
        raise ImproperlyConfigured("Neon exige schema pi4 e a branch development autorizada.")

    dsn_key = "PI4_STAGING_DATABASE_URL" if staging else "NEON_RUNTIME_DATABASE_URL"
    dsn = env.get(dsn_key, "")
    if not dsn.startswith(("postgresql://", "postgres://")):
        raise ImproperlyConfigured(f"Configure {dsn_key} com o URI direto da Neon.")
    try:
        parts = conninfo_to_dict(dsn)
    except ProgrammingError:
        raise ImproperlyConfigured(f"{dsn_key} inválida. Verifique a codificação da senha no URI.") from None

    host = parts.get("host", "")
    role = STAGING_ROLE if staging else NEON_RUNTIME_ROLE
    allowed = {"host", "port", "dbname", "user", "password", "sslmode", "channel_binding"}
    # Never include the URI, parsed values or libpq diagnostics in build logs.
    if set(parts) - allowed:
        raise ImproperlyConfigured(f"{dsn_key} contém opções de ligação não autorizadas.")
    if (not re.fullmatch(r"ep-[a-z0-9-]+(?:\.[a-z0-9-]+)*\.neon\.tech", host)
            or host.split(".", 1)[0].endswith("-pooler")):
        raise ImproperlyConfigured(f"{dsn_key} exige o endpoint Neon direto, sem -pooler.")
    if parts.get("dbname") != "neondb" or parts.get("port", "5432") != "5432":
        raise ImproperlyConfigured(f"{dsn_key} exige a base neondb na porta 5432.")
    if parts.get("user") != role or not parts.get("password"):
        raise ImproperlyConfigured(f"{dsn_key} exige a role {role} com senha.")
    if (parts.get("sslmode", "require") not in {"require", "verify-full"}
            or parts.get("channel_binding", "require") != "require"):
        raise ImproperlyConfigured(f"{dsn_key} exige TLS e channel_binding=require.")

    read_only = env.get("PI4_NEON_READ_ONLY", "true").lower()
    if read_only not in {"true", "false"}:
        raise ImproperlyConfigured("PI4_NEON_READ_ONLY deve ser true ou false.")
    options["options"] = "-c search_path=pg_catalog,pi4,pg_temp"
    if read_only == "true":
        options["options"] += " -c default_transaction_read_only=on"

    # Older Windows shells can retain the temporary bundle from the original preflight.
    ca_file = env.get("PI4_NEON_CA_FILE")
    if not ca_file or (
        Path(ca_file).name == "node-roots.pem"
        and Path(ca_file).parent.name.startswith("PI4-neon-audit-")
    ):
        ca_file = certifi.where()
    options.update(
        sslmode="verify-full",
        sslrootcert=ca_file,
        channel_binding="require",
        connect_timeout=8,
    )
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": parts["dbname"],
        "USER": parts["user"],
        "PASSWORD": parts["password"],
        "HOST": host,
        "PORT": "5432",
        "CONN_MAX_AGE": 0,
        "OPTIONS": options,
    }


def check_neon_connection(sender, connection, **kwargs):
    from django.conf import settings

    if connection.alias != "default":
        return

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT current_database(), current_setting('neon.branch_id', true), "
            "current_user, has_schema_privilege(to_regnamespace('pi4'), 'USAGE')"
        )
        target = cursor.fetchone()
        staging = settings.PI4_DB_TARGET == "staging"
        if staging:
            cursor.execute("""SELECT NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication
                        OR rolbypassrls OR rolinherit OR has_schema_privilege('pi4','CREATE')
                        OR has_schema_privilege('public','CREATE')
                        OR has_database_privilege(current_database(),'CREATE')
                        OR has_table_privilege('pi4.schema_migrations','SELECT,INSERT,UPDATE,DELETE,TRUNCATE')
                        OR has_table_privilege('pi4.access_events','SELECT,UPDATE,DELETE,TRUNCATE')
                        OR has_table_privilege('pi4.site_revisions','UPDATE,DELETE,TRUNCATE'))
                    AND has_column_privilege('pi4.access_events','resource','INSERT')
                    FROM pg_roles WHERE rolname=current_user""")
            least_privilege = cursor.fetchone() == (True,)
    role = STAGING_ROLE if staging else NEON_RUNTIME_ROLE
    if target != ("neondb", settings.PI4_NEON_BRANCH_ID, role, True) or (staging and not least_privilege):
        connection.close()
        raise OperationalError("A ligação Neon não corresponde à branch, schema e role esperados.")
