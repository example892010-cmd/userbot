import unittest

from aniflix_userbot.login_flow import LoginState, normalize_code, normalize_phone


class LoginFlowTests(unittest.TestCase):
    def test_normalizes_international_phone(self):
        self.assertEqual(normalize_phone("+91 98765-43210"), "+919876543210")
        self.assertEqual(normalize_phone("0091 98765 43210"), "+919876543210")

    def test_rejects_phone_without_country_code(self):
        with self.assertRaises(ValueError):
            normalize_phone("9876543210")

    def test_normalizes_code(self):
        self.assertEqual(normalize_code("12 345"), "12345")

    def test_rejects_non_numeric_code(self):
        with self.assertRaises(ValueError):
            normalize_code("12ab")

    def test_state_reset_clears_sensitive_flow_values(self):
        state = LoginState(stage="code", phone="+919876543210", phone_code_hash="secret-hash")
        state.reset()
        self.assertEqual(state.stage, "idle")
        self.assertIsNone(state.phone)
        self.assertIsNone(state.phone_code_hash)


if __name__ == "__main__":
    unittest.main()
