from django.test import SimpleTestCase

from apps.accounts.auth_service import verify_stored_password


class LegacyNodeInteroperabilityTests(SimpleTestCase):
    def test_node_generated_scrypt_verifies_in_django(self):
        # Synthetic Node crypto.scrypt vector with the former backend's parameters.
        password = " Ca\u0301liceSintético9! "
        encoded = (
            "scrypt$16384$8$1$0102030405060708090a0b0c0d0e0f10$"
            "746a02e5c4185fca712cff4710cf4d01dc45c883822feaa3cb4f47e0b905722a"
        )
        self.assertTrue(verify_stored_password(password, encoded))
        self.assertFalse(verify_stored_password(password.strip(), encoded))
        self.assertFalse(verify_stored_password("SintéticoIncorreto9!", encoded))
