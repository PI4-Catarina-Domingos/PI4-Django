from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.test.runner import DiscoverRunner


class IsolatedTestRunner(DiscoverRunner):
    def setup_databases(self, **kwargs):
        if not settings.DATABASES or any(
            db["ENGINE"] != "django.db.backends.sqlite3" or db["NAME"] != ":memory:"
            for db in settings.DATABASES.values()
        ):
            raise ImproperlyConfigured("A suite Django exige o destino test em memória.")
        return super().setup_databases(**kwargs)
