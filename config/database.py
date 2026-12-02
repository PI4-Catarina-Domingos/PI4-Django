import re

from django.core.exceptions import ImproperlyConfigured
from django.db import OperationalError
from psycopg import ProgrammingError
from psycopg.conninfo import conninfo_to_dict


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

    if target != "neon":
        raise ImproperlyConfigured("PI4_DB_TARGET deve ser local, neon ou test.")

    if schema != "pi4" or not re.fullmatch(
        r"br-[a-z0-9-]+", env.get("PI4_NEON_BRANCH_ID", "")
    ):
        raise ImproperlyConfigured("Neon exige schema pi4 e PI4_NEON_BRANCH_ID explícito.")

    # O Django prefere a credencial mínima de runtime. NEON_DATABASE_URL fica
    # reservada ao owner/migrador e é apenas fallback durante a transição.
    dsn = env.get("NEON_RUNTIME_DATABASE_URL") or env.get("NEON_DATABASE_URL", "")
    if not dsn.startswith(("postgresql://", "postgres://")):
        raise ImproperlyConfigured(
            "Configure NEON_RUNTIME_DATABASE_URL com o URI direto da Neon."
        )
    try:
        parts = conninfo_to_dict(dsn)
    except ProgrammingError:
        raise ImproperlyConfigured("NEON_DATABASE_URL inválida.") from None

    host = parts.get("host", "")
    allowed = {"host", "port", "dbname", "user", "password", "sslmode", "channel_binding"}
    if (
        set(parts) - allowed
        or not re.fullmatch(r"ep-[a-z0-9-]+(?:\.[a-z0-9-]+)*\.neon\.tech", host)
        or host.split(".", 1)[0].endswith("-pooler")
        or parts.get("dbname") != "neondb"
        or parts.get("port", "5432") != "5432"
        or not parts.get("user")
        or not parts.get("password")
        or parts.get("sslmode", "require") not in {"require", "verify-full"}
        or parts.get("channel_binding", "require") != "require"
    ):
        raise ImproperlyConfigured(
            "Neon exige um URI direto e seguro para neondb, com credenciais."
        )

    read_only = env.get("PI4_NEON_READ_ONLY", "true").lower()
    if read_only not in {"true", "false"}:
        raise ImproperlyConfigured("PI4_NEON_READ_ONLY deve ser true ou false.")
    if read_only == "true":
        options["options"] += " -c default_transaction_read_only=on"

    options.update(
        sslmode="verify-full",
        sslrootcert=env.get("PI4_NEON_CA_FILE") or "system",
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
            "SELECT current_database(), current_schema(), current_setting('neon.branch_id', true)"
        )
        target = cursor.fetchone()
    if target != ("neondb", "pi4", settings.PI4_NEON_BRANCH_ID):
        connection.close()
        raise OperationalError("A ligação Neon não corresponde à branch esperada.")
