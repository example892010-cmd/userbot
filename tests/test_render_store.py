import json
import unittest
from unittest.mock import patch

from aniflix_userbot.render_store import RenderAPIError, RenderEnvStore


class FakeResponse:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return b'{"ok":true}'


class RenderStoreTests(unittest.TestCase):
    def test_session_is_saved_before_deploy_is_triggered(self):
        store = RenderEnvStore("secret-api-key", "srv-example")
        with patch("aniflix_userbot.render_store.urllib.request.urlopen", side_effect=[FakeResponse(), FakeResponse()]) as urlopen:
            store.save_session_and_deploy("secret-session-string")

        self.assertEqual(urlopen.call_count, 2)
        env_request = urlopen.call_args_list[0].args[0]
        deploy_request = urlopen.call_args_list[1].args[0]
        self.assertEqual(env_request.get_method(), "PUT")
        self.assertTrue(env_request.full_url.endswith("/services/srv-example/env-vars/SESSION_STRING"))
        self.assertEqual(json.loads(env_request.data), {"value": "secret-session-string"})
        self.assertEqual(deploy_request.get_method(), "POST")
        self.assertTrue(deploy_request.full_url.endswith("/services/srv-example/deploys"))
        self.assertEqual(json.loads(deploy_request.data)["deployMode"], "build_and_deploy")

    def test_http_errors_are_redacted(self):
        store = RenderEnvStore("secret-api-key", "srv-example")
        with patch("aniflix_userbot.render_store.urllib.request.urlopen", side_effect=__import__("urllib.error").error.HTTPError("url", 403, "forbidden", {}, None)):
            with self.assertRaisesRegex(RenderAPIError, "HTTP 403") as raised:
                store.set_env_var("SESSION_STRING", "secret-session-string")
        self.assertNotIn("secret-session-string", str(raised.exception))
        self.assertNotIn("secret-api-key", str(raised.exception))

    def test_logout_clears_session_before_deploy(self):
        store = RenderEnvStore("secret-api-key", "srv-example")
        with patch("aniflix_userbot.render_store.urllib.request.urlopen", side_effect=[FakeResponse(), FakeResponse()]) as urlopen:
            store.clear_session_and_deploy()
        env_request = urlopen.call_args_list[0].args[0]
        deploy_request = urlopen.call_args_list[1].args[0]
        self.assertEqual(json.loads(env_request.data), {"value": ""})
        self.assertEqual(deploy_request.get_method(), "POST")

    def test_requires_both_render_api_credentials(self):
        store = RenderEnvStore("", "srv-example")
        self.assertFalse(store.enabled)
        with self.assertRaises(RenderAPIError):
            store.set_env_var("SESSION_STRING", "value")


if __name__ == "__main__":
    unittest.main()
