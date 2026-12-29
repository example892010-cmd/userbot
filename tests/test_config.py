import os
import unittest
from unittest.mock import patch

from aniflix_userbot.config import Config


class ConfigTests(unittest.TestCase):
    def test_config_requires_api_credentials(self):
        with patch.dict(os.environ, {"API_ID": "", "API_HASH": ""}, clear=False):
            with self.assertRaises(ValueError):
                Config.from_env()

    def test_config_parses_existing_and_new_values(self):
        env = {
            "API_ID": "12345",
            "API_HASH": "hash",
            "SESSION_NAME": "test-session",
            "MAX_FILES_PER_JOB": "300",
            "CONTROL_BOT_TOKEN": "123:bot-token",
            "OWNER_ID": "777000",
            "RENDER_API_KEY": "render-key",
            "RENDER_SERVICE_ID": "srv-123",
            "DATABASE_PATH": "data/custom.sqlite3",
            "MANUAL_FILES_TIMEOUT": "2400",
            "MANUAL_FILES_IDLE_SECONDS": "45",
        }
        with patch.dict(os.environ, env, clear=False):
            config = Config.from_env()
        self.assertEqual(config.api_id, 12345)
        self.assertEqual(config.session_name, "test-session")
        self.assertEqual(config.max_files_per_job, 300)
        self.assertEqual(config.control_bot_token, "123:bot-token")
        self.assertEqual(config.owner_id, 777000)
        self.assertEqual(config.render_api_key, "render-key")
        self.assertEqual(config.render_service_id, "srv-123")
        self.assertEqual(config.database_path, "data/custom.sqlite3")
        self.assertEqual(config.manual_files_timeout, 2400)
        self.assertEqual(config.manual_files_idle_seconds, 45)

    def test_owner_id_must_be_numeric(self):
        env = {"API_ID": "12345", "API_HASH": "hash", "OWNER_ID": "not-a-number"}
        with patch.dict(os.environ, env, clear=False):
            with self.assertRaisesRegex(ValueError, "OWNER_ID"):
                Config.from_env()


if __name__ == "__main__":
    unittest.main()
