from django.db import connection


def installed():
    if connection.vendor != "postgresql":
        return False
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT coalesce(has_table_privilege(to_regclass('pi4.v_dashboard_statistics'), 'SELECT'), false)
               AND to_regprocedure('pi4.revoke_user_sessions_audited(uuid,uuid)') IS NOT NULL
        """)
        return cursor.fetchone()[0]
