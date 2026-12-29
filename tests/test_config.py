import os
import unittest
from unittest.mock import patch

from aniflix_userbot.config import Config


class ConfigTests(unittest.TestCase):
    def test_config_requires_login_control_values(self):
        env = {"API_ID": "", "API_HASH": "", "CONTROL_BOT_TOKEN": "", "OWNER_ID": ""}
        with patch.dict(os.environ, env, clear=False):
            with self.assertRaises(ValueError):
                Config.from_env()

    def test_config_parses_values(self):
        env = {
            "API_ID": "12345", "API_HASH": "hash",
            "CONTROL_BOT_TOKEN": "123:token", "OWNER_ID": "123456",
            "SESSION_NAME": "test-session", "MAX_FILES_PER_JOB": "300",
            "SESSION_DIR": "/tmp/sessions", "DATABASE_PATH": "/tmp/db.sqlite3",
        }
        with patch.dict(os.environ, env, clear=False):
            config = Config.from_env()
        self.assertEqual(config.api_id, 12345)
        self.assertEqual(config.owner_id, 123456)
        self.assertEqual(config.session_name, "test-session")
        self.assertEqual(config.max_files_per_job, 300)
        self.assertEqual(config.session_dir, "/tmp/sessions")
        self.assertEqual(config.database_path, "/tmp/db.sqlite3")

    def test_render_api_settings_must_be_provided_together(self):
        env = {
            "API_ID": "123", "API_HASH": "hash", "CONTROL_BOT_TOKEN": "123:token",
            "OWNER_ID": "123456", "RENDER_API_KEY": "api-key", "RENDER_SERVICE_ID": "",
        }
        with patch.dict(os.environ, env, clear=False):
            with self.assertRaisesRegex(ValueError, "both RENDER_API_KEY and RENDER_SERVICE_ID"):
                Config.from_env()

    def test_config_rejects_non_numeric_owner_id(self):
        env = {"API_ID": "123", "API_HASH": "hash", "CONTROL_BOT_TOKEN": "123:token", "OWNER_ID": "@name"}
        with patch.dict(os.environ, env, clear=False):
            with self.assertRaisesRegex(ValueError, "OWNER_ID"):
                Config.from_env()


if __name__ == "__main__":
    unittest.main()
