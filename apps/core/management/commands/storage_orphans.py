import time

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from apps.core.storage import ObjectStore


class Command(BaseCommand):
    help = "Count old objects without metadata. No changes without --apply."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        days = settings.PI4_ORPHAN_DAYS
        if days < 1:
            raise CommandError("Defina um prazo aprovado em PI4_ORPHAN_DAYS (dias inteiros positivos).")
        if settings.PI4_DB_TARGET not in ("local", "staging") or connection.vendor != "postgresql":
            raise CommandError("Destino inválido.")
        if settings.PI4_STORAGE != "local" and settings.PI4_DB_TARGET != "staging":
            raise CommandError("A manutenção R2 requer a identidade de staging.")
        cutoff = time.time() - days * 86400
        # The buckets must be dedicated to this database. Never remove an object with metadata.
        with connection.cursor() as cursor:
            for area, query in (
                ("site", "SELECT 1 FROM pi4.site_media WHERE id=%s"),
                ("private", "SELECT 1 FROM pi4.production_documents WHERE storage_key=%s"),
            ):
                count = 0
                store = ObjectStore(area)
                for key in store.older_than(cutoff):
                    cursor.execute(query, [key])
                    if cursor.fetchone() is None:
                        count += 1
                        if options["apply"]:
                            store.discard(key)
                self.stdout.write(f"{area} {count} " + ("removidos" if options["apply"] else "candidatos"))
