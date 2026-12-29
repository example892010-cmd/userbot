import os
import unittest
from unittest.mock import patch

from aniflix_userbot.config import Config


class ConfigTests(unittest.TestCase):
    def test_config_requires_api_credentials(self):
        with patch.dict(os.environ, {"API_ID": "", "API_HASH": ""}, clear=False):
            with self.assertRaises(ValueError):
                Config.from_env()

    def test_config_parses_values(self):
        env = {
            "API_ID": "12345",
            "API_HASH": "hash",
            "SESSION_NAME": "test-session",
            "MAX_FILES_PER_JOB": "300",
        }
        with patch.dict(os.environ, env, clear=False):
            config = Config.from_env()
        self.assertEqual(config.api_id, 12345)
        self.assertEqual(config.session_name, "test-session")
        self.assertEqual(config.max_files_per_job, 300)


if __name__ == "__main__":
    unittest.main()
