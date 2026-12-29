import json
import unittest
from unittest.mock import patch

from aniflix_userbot import render_api


class FakeResponse:
    status = 200

    def __init__(self, payload=None):
        self.payload = payload or {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps(self.payload).encode("utf-8")


class RenderAPITests(unittest.TestCase):
    @patch("aniflix_userbot.render_api.urlopen")
    def test_updates_only_session_string_env_var(self, mocked_urlopen):
        mocked_urlopen.return_value = FakeResponse()
        render_api.update_session_string("api-key", "srv-123", "session-secret")
        request = mocked_urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.render.com/v1/services/srv-123/env-vars/SESSION_STRING")
        self.assertEqual(request.method, "PUT")
        self.assertEqual(json.loads(request.data.decode()), {"value": "session-secret"})
        self.assertEqual(request.get_header("Authorization"), "Bearer api-key")

    @patch("aniflix_userbot.render_api.urlopen")
    def test_triggers_deploy_only(self, mocked_urlopen):
        mocked_urlopen.return_value = FakeResponse({"id": "dep-123"})
        result = render_api.trigger_deploy("api-key", "srv-123")
        request = mocked_urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.render.com/v1/services/srv-123/deploys")
        self.assertEqual(request.method, "POST")
        self.assertEqual(json.loads(request.data.decode()), {"deployMode": "deploy_only"})
        self.assertEqual(result, "dep-123")

    @patch("aniflix_userbot.render_api.urlopen")
    def test_environment_update_failure_never_triggers_deploy(self, mocked_urlopen):
        from urllib.error import HTTPError
        mocked_urlopen.side_effect = HTTPError("https://api.render.com", 403, "Forbidden", {}, None)
        with self.assertRaises(render_api.RenderAPIError):
            render_api.persist_session_and_deploy("api-key", "srv-123", "session-secret")
        self.assertEqual(mocked_urlopen.call_count, 1)

    @patch("aniflix_userbot.render_api.urlopen")
    def test_deploy_permission_failure_reports_that_session_was_already_saved(self, mocked_urlopen):
        from urllib.error import HTTPError

        mocked_urlopen.side_effect = [FakeResponse(), HTTPError(
            "https://api.render.com", 403, "Forbidden", {}, None
        )]
        with self.assertRaisesRegex(render_api.RenderAPIError, "session was saved in Render"):
            render_api.persist_session_and_deploy("api-key", "srv-123", "session-secret")
        self.assertEqual(mocked_urlopen.call_count, 2)

    def test_missing_credentials_are_rejected(self):
        with self.assertRaises(render_api.RenderAPIError):
            render_api.update_session_string("", "srv-123", "session-secret")
        with self.assertRaises(render_api.RenderAPIError):
            render_api.update_session_string("api-key", "", "session-secret")


if __name__ == "__main__":
    unittest.main()
