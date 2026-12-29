import time
import unittest
from types import SimpleNamespace
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from aniflix_userbot.login_web import SessionPasswordNeeded, WebLoginManager


class FakeTelegramClient:
    def __init__(self):
        self.is_connected = True
        self.sent_phone = None
        self.signed_code = None
        self.password = None
        self.needs_password = False

    async def send_code(self, phone):
        self.sent_phone = phone
        return SimpleNamespace(phone_code_hash="hash")

    async def sign_in(self, phone, code_hash, code):
        self.signed_code = code
        if self.needs_password:
            raise SessionPasswordNeeded()
        return SimpleNamespace(is_bot=False)

    async def check_password(self, password):
        self.password = password

    async def export_session_string(self):
        return "session-secret"

    async def disconnect(self):
        self.is_connected = False


class WebLoginTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.notices = []

        async def notify(message):
            self.notices.append(message)

        config = SimpleNamespace(
            api_id=12345,
            api_hash="api-hash",
            render_api_key="render-key",
            render_service_id="srv-test",
        )
        self.manager = WebLoginManager(config, notify)
        self.telegram_client = FakeTelegramClient()
        self.manager.client = self.telegram_client
        self.manager.stage = "phone"
        self.manager.token = "test-token"
        self.manager.csrf = "csrf-secret"
        self.manager.expires_at = time.time() + 60
        app = web.Application()
        app.router.add_get("/health", self.manager.health)
        app.router.add_get("/login/{token}", self.manager.login_page)
        app.router.add_post("/login/{token}", self.manager.submit)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    def headers(self):
        return {
            "X-Forwarded-Proto": "https",
            "Cookie": "aniflix_login_csrf=csrf-secret",
        }

    async def test_private_page_has_security_headers_and_csrf(self):
        response = await self.client.get("/login/test-token", headers={"X-Forwarded-Proto": "https"})
        body = await response.text()
        self.assertEqual(response.status, 200)
        self.assertIn('name="csrf" value="csrf-secret"', body)
        self.assertEqual(response.headers.get("Cache-Control"), "no-store, no-cache, must-revalidate, max-age=0")
        self.assertEqual(response.headers.get("Referrer-Policy"), "no-referrer")
        self.assertIn("Secure", response.headers.get("Set-Cookie", ""))

    async def test_requires_https_for_public_requests(self):
        request = SimpleNamespace(
            headers={},
            url=SimpleNamespace(scheme="http"),
            remote="198.51.100.20",
        )
        self.assertFalse(self.manager.secure_request(request))

    async def test_expired_or_wrong_token_is_rejected(self):
        response = await self.client.get("/login/not-the-token", headers={"X-Forwarded-Proto": "https"})
        self.assertEqual(response.status, 410)
        self.manager.expires_at = time.time() - 1
        response = await self.client.get("/login/test-token", headers={"X-Forwarded-Proto": "https"})
        self.assertEqual(response.status, 410)

    async def test_phone_and_spaced_otp_flow(self):
        phone_response = await self.client.post(
            "/login/test-token",
            headers=self.headers(),
            data={"csrf": "csrf-secret", "value": "+91 98765 43210"},
        )
        self.assertEqual(phone_response.status, 200)
        self.assertEqual(self.manager.client.sent_phone, "+919876543210")
        self.assertEqual(self.manager.stage, "code")

        with patch("aniflix_userbot.login_web.persist_session_and_deploy", return_value="deploy-123"):
            code_response = await self.client.post(
                "/login/test-token",
                headers=self.headers(),
                data={"csrf": "csrf-secret", "value": "8 9 0 3 5"},
            )
        self.assertEqual(code_response.status, 200)
        self.assertIn("Telegram login completed", await code_response.text())
        self.assertEqual(self.telegram_client.signed_code, "89035")
        self.assertIsNone(self.manager.client)
        self.assertEqual(len(self.notices), 1)
        self.assertIn("redeployment started", self.notices[0])

    async def test_two_step_password_is_submitted_on_webpage(self):
        self.telegram_client.needs_password = True
        await self.client.post(
            "/login/test-token",
            headers=self.headers(),
            data={"csrf": "csrf-secret", "value": "+919876543210"},
        )
        code_response = await self.client.post(
            "/login/test-token",
            headers=self.headers(),
            data={"csrf": "csrf-secret", "value": "12345"},
        )
        self.assertEqual(code_response.status, 200)
        self.assertEqual(self.manager.stage, "password")
        with patch("aniflix_userbot.login_web.persist_session_and_deploy", return_value="deploy-456"):
            password_response = await self.client.post(
                "/login/test-token",
                headers=self.headers(),
                data={"csrf": "csrf-secret", "value": "not-a-real-password"},
            )
        self.assertEqual(password_response.status, 200)
        self.assertEqual(self.telegram_client.password, "not-a-real-password")
        self.assertIsNone(self.manager.client)

    async def test_csrf_is_required(self):
        response = await self.client.post(
            "/login/test-token",
            headers={"X-Forwarded-Proto": "https"},
            data={"csrf": "csrf-secret", "value": "+919876543210"},
        )
        self.assertEqual(response.status, 403)


if __name__ == "__main__":
    unittest.main()
