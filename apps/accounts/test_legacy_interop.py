import shutil
import subprocess

from django.conf import settings
from django.test import SimpleTestCase

from apps.accounts.auth_service import verify_stored_password


class LegacyNodeInteroperabilityTests(SimpleTestCase):
    def test_node_generated_scrypt_verifies_in_django(self):
        legacy_api = settings.BASE_DIR.parent / "PI4-API"
        node = shutil.which("node")
        if not node or not (legacy_api / "src" / "auth.ts").is_file() or not (
            legacy_api / "node_modules" / "tsx"
        ).is_dir():
            self.skipTest("Requires Node and the sibling PI4-API with tsx installed.")

        # Includes spaces around the password and a decomposed Unicode accent.
        password = " Ca\u0301liceSintético9! "
        result = subprocess.run(
            [
                node, "--import", "tsx", "--input-type=module", "-e",
                """
                import { readFileSync } from 'node:fs';
                import { hashPassword } from './src/auth.ts';
                process.stdout.write(await hashPassword(readFileSync(0, 'utf8')));
                """,
            ],
            cwd=legacy_api,
            input=password,
            encoding="utf-8",
            capture_output=True,
            check=True,
            timeout=20,
        )

        self.assertTrue(verify_stored_password(password, result.stdout))
        self.assertFalse(verify_stored_password(password.strip(), result.stdout))
        self.assertFalse(verify_stored_password("SintéticoIncorreto9!", result.stdout))
