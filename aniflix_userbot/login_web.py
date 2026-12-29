from __future__ import annotations

import asyncio
import html
import logging
import os
import secrets
import time
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlparse

from aiohttp import web
try:
    from pyrogram.errors import SessionPasswordNeeded
except ImportError:  # Allows isolated unit tests without the Telegram dependency installed.
    class SessionPasswordNeeded(Exception):
        pass

from .login_flow import normalize_code, normalize_phone
from .render_api import RenderAPIError, persist_session_and_deploy

log = logging.getLogger(__name__)


class WebLoginManager:
    """Owner-issued, expiring HTTPS login page; credentials stay out of Telegram chat."""

    TOKEN_TTL_SECONDS = 15 * 60
    MAX_ATTEMPTS = 5
    MAX_PHONE_REQUESTS = 3

    def __init__(self, config: Any, notify_owner: Callable[[str], Awaitable[None]]) -> None:
        self.config = config
        self.notify_owner = notify_owner
        self.client: Client | None = None
        self.stage = "idle"
        self.phone: str | None = None
        self.phone_code_hash: str | None = None
        self.token: str | None = None
        self.csrf: str | None = None
        self.expires_at = 0.0
        self.attempts = 0
        self.phone_requests = 0
        self.lock = asyncio.Lock()
        self.runner: web.AppRunner | None = None
        self.site: web.TCPSite | None = None

    @property
    def active(self) -> bool:
        return self.client is not None and self.stage != "idle" and time.time() < self.expires_at

    async def start_server(self) -> None:
        app = web.Application(client_max_size=4096)
        app.router.add_get("/health", self.health)
        app.router.add_get("/login/{token}", self.login_page)
        app.router.add_post("/login/{token}", self.submit)
        self.runner = web.AppRunner(app, access_log=None, shutdown_timeout=5)
        await self.runner.setup()
        port_raw = os.getenv("PORT", "").strip()
        if not port_raw:
            raise RuntimeError("Render PORT is missing; deploy this project as a Render Web Service")
        try:
            port = int(port_raw)
        except ValueError as exc:
            raise RuntimeError("Render PORT must be a valid integer") from exc
        self.site = web.TCPSite(self.runner, "0.0.0.0", port)
        await self.site.start()
        log.info("HTTPS login and health routes are ready on Render's assigned port")

    async def stop_server(self) -> None:
        await self.reset()
        if self.runner:
            await self.runner.cleanup()
            self.runner = None
            self.site = None

    async def health(self, request: web.Request) -> web.Response:
        return self.response(web.json_response({"status": "ok", "service": "aniflix-userbot"}))

    def public_base_url(self) -> str:
        value = (
            os.getenv("RENDER_EXTERNAL_URL", "").strip()
            or os.getenv("PUBLIC_BASE_URL", "").strip()
        ).rstrip("/")
        parsed = urlparse(value)
        if parsed.scheme != "https" or not parsed.netloc:
            raise RuntimeError(
                "Render's public HTTPS URL was not detected. Set PUBLIC_BASE_URL to "
                "https://YOUR-SERVICE.onrender.com"
            )
        return value

    async def create_login_link(self) -> str:
        async with self.lock:
            if self.active:
                raise RuntimeError("A login page is already active. Continue it or send /cancel.")
            base_url = self.public_base_url()
            await self.reset_unlocked()
            from pyrogram import Client

            candidate = Client(
                "aniflix_web_pending_login",
                api_id=self.config.api_id,
                api_hash=self.config.api_hash,
                in_memory=True,
                no_updates=True,
            )
            try:
                already_authorized = await candidate.connect()
                if already_authorized:
                    await candidate.disconnect()
                    raise RuntimeError("This temporary login session is already authorized. Restart /login.")
            except RuntimeError:
                if candidate.is_connected:
                    await candidate.disconnect()
                raise
            except Exception:
                if candidate.is_connected:
                    await candidate.disconnect()
                raise RuntimeError("Could not connect to Telegram. Please try /login again.") from None

            self.client = candidate
            self.stage = "phone"
            self.token = secrets.token_urlsafe(32)
            self.csrf = secrets.token_urlsafe(24)
            self.expires_at = time.time() + self.TOKEN_TTL_SECONDS
            self.attempts = 0
            self.phone_requests = 0
            return f"{base_url}/login/{self.token}"

    async def reset_unlocked(self) -> None:
        if self.client is not None:
            try:
                if self.client.is_connected:
                    await self.client.disconnect()
            except Exception:
                log.warning("Could not cleanly close temporary web-login session")
        self.client = None
        self.stage = "idle"
        self.phone = None
        self.phone_code_hash = None
        self.token = None
        self.csrf = None
        self.expires_at = 0.0
        self.attempts = 0
        self.phone_requests = 0

    async def reset(self) -> None:
        async with self.lock:
            await self.reset_unlocked()

    def response(self, response: web.Response) -> web.Response:
        response.headers.update({
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
        })
        return response

    def secure_request(self, request: web.Request) -> bool:
        # Render terminates TLS and forwards this header to the application.
        forwarded = request.headers.get("X-Forwarded-Proto", "").split(",", 1)[0].strip().lower()
        if forwarded:
            return forwarded == "https"
        return request.url.scheme == "https" or request.remote in {"127.0.0.1", "::1"}

    def valid_token(self, request: web.Request) -> bool:
        return bool(
            self.token
            and secrets.compare_digest(request.match_info.get("token", ""), self.token)
            and time.time() < self.expires_at
            and self.client is not None
        )

    def page(self, request: web.Request, message: str = "", error: bool = False) -> web.Response:
        labels = {
            "phone": ("Your Telegram phone number", "tel", "+919876543210", "Continue"),
            "code": ("Telegram login code", "text", "Enter the code from Telegram", "Verify code"),
            "password": ("Telegram two-step verification password", "password", "2FA password", "Verify password"),
        }
        label, input_type, placeholder, button = labels[self.stage]
        safe_message = f'<p class="{"error" if error else "notice"}">{html.escape(message)}</p>' if message else ""
        body = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer"><title>ANIFLIX Secure Telegram Login</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;background:#10131b;color:#f5f6fa;font:16px system-ui,-apple-system,sans-serif;min-height:100vh;display:grid;place-items:center;padding:20px}}
main{{width:min(100%,420px);background:#1b2130;border:1px solid #30394d;border-radius:18px;padding:26px;box-shadow:0 16px 50px #0006}}
h1{{font-size:23px;margin:0 0 8px}}p{{line-height:1.5;color:#c5ccda}}label{{display:block;margin:22px 0 8px;font-weight:600}}
input{{width:100%;padding:15px;border-radius:10px;border:1px solid #59647b;background:#101722;color:white;font-size:18px}}
button{{width:100%;margin-top:18px;padding:14px;border:0;border-radius:10px;background:#477ff0;color:white;font-size:16px;font-weight:700}}
.small{{font-size:13px;color:#9ca8bd}}.notice{{color:#9fcbff}}.error{{color:#ff9e9e}}
</style></head><body><main><h1>ANIFLIX Secure Login</h1>
<p>Enter your details only on this HTTPS page that belongs to your own Render service.</p>
{safe_message}<form method="post" autocomplete="off">
<input type="hidden" name="csrf" value="{html.escape(self.csrf or '', quote=True)}">
<label for="value">{label}</label>
<input id="value" name="value" type="{input_type}" placeholder="{placeholder}" required
autocomplete="off" autofocus>
<button type="submit">{button}</button></form>
<p class="small">This private link expires in 15 minutes. Your code and password are not sent to the Telegram control bot or stored in the database.</p>
</main></body></html>"""
        response = web.Response(text=body, content_type="text/html")
        response.set_cookie(
            "aniflix_login_csrf",
            self.csrf or "",
            secure=True,
            httponly=True,
            samesite="Strict",
            max_age=self.TOKEN_TTL_SECONDS,
        )
        return self.response(response)

    async def login_page(self, request: web.Request) -> web.Response:
        if not self.secure_request(request):
            return self.response(web.Response(status=403, text="HTTPS is required."))
        if not self.valid_token(request):
            return self.response(web.Response(status=410, text="This login link is invalid or expired. Send /login to create a new one."))
        return self.page(request)

    async def submit(self, request: web.Request) -> web.Response:
        if not self.secure_request(request):
            return self.response(web.Response(status=403, text="HTTPS is required."))
        async with self.lock:
            if not self.valid_token(request):
                return self.response(web.Response(status=410, text="This login link is invalid or expired. Send /login to create a new one."))
            try:
                form = await request.post()
                posted_csrf = str(form.get("csrf", ""))
                cookie_csrf = request.cookies.get("aniflix_login_csrf", "")
                if not posted_csrf or not cookie_csrf or not secrets.compare_digest(posted_csrf, self.csrf or "") or not secrets.compare_digest(cookie_csrf, self.csrf or ""):
                    return self.response(web.Response(status=403, text="Security check failed. Reopen your private login link."))
                value = str(form.get("value", ""))
                if not value or len(value) > 512:
                    return self.page(request, "Please enter the requested information.", True)

                if self.stage == "phone":
                    try:
                        phone = normalize_phone(value)
                    except ValueError as exc:
                        return self.page(request, str(exc), True)
                    self.phone_requests += 1
                    if self.phone_requests > self.MAX_PHONE_REQUESTS:
                        await self.reset_unlocked()
                        return self.response(web.Response(status=429, text="Too many code requests. Start again with /login later."))
                    try:
                        sent = await self.client.send_code(phone)  # type: ignore[union-attr]
                    except Exception:
                        log.warning("Telegram rejected or could not send the login code")
                        await self.reset_unlocked()
                        return self.response(web.Response(status=400, text="Telegram could not send a code. Start again with /login."))
                    self.phone = phone
                    self.phone_code_hash = sent.phone_code_hash
                    self.stage = "code"
                    return self.page(request, "Telegram sent a login code. Enter it here; spaces are accepted.")

                if self.stage == "code":
                    try:
                        code = normalize_code(value)
                    except ValueError as exc:
                        return self.page(request, str(exc), True)
                    try:
                        result = await self.client.sign_in(self.phone, self.phone_code_hash, code)  # type: ignore[union-attr]
                        if not hasattr(result, "is_bot"):
                            await self.reset_unlocked()
                            return self.response(web.Response(status=400, text="Telegram did not authorize an existing account. Start again with /login."))
                    except SessionPasswordNeeded:
                        self.stage = "password"
                        return self.page(request, "Two-step verification is enabled. Enter your Telegram 2FA password.")
                    except Exception:
                        self.attempts += 1
                        if self.attempts >= self.MAX_ATTEMPTS:
                            await self.reset_unlocked()
                            return self.response(web.Response(status=429, text="Too many attempts. Start again with /login."))
                        return self.page(request, "Telegram did not accept that code. Check it and try again, or restart with /login.", True)
                    return await self.finish_login()

                if self.stage == "password":
                    try:
                        await self.client.check_password(value)  # type: ignore[union-attr]
                    except Exception:
                        self.attempts += 1
                        if self.attempts >= self.MAX_ATTEMPTS:
                            await self.reset_unlocked()
                            return self.response(web.Response(status=429, text="Too many attempts. Start again with /login."))
                        return self.page(request, "The password was not accepted. Try again.", True)
                    return await self.finish_login()

                return self.response(web.Response(status=410, text="Login is no longer active."))
            except web.HTTPException:
                raise
            except Exception:
                log.exception("Unexpected error in web login handler")
                return self.response(web.Response(status=500, text="Login could not be completed. Start again with /login."))

    async def finish_login(self) -> web.Response:
        assert self.client is not None
        try:
            session_string = await self.client.export_session_string()
        except Exception:
            await self.reset_unlocked()
            return self.response(web.Response(status=500, text="Telegram authorized, but the session could not be exported. Start again with /login."))
        await self.reset_unlocked()
        try:
            deploy_id = await asyncio.to_thread(
                persist_session_and_deploy,
                self.config.render_api_key,
                self.config.render_service_id,
                session_string,
            )
        except RenderAPIError as exc:
            error = str(exc)
            log.error("Render session persistence failed: %s", error)
            if "session was saved in Render" in error:
                await self.notify_owner(
                    "⚠️ Telegram login succeeded and the session was saved in Render, "
                    "but automatic redeployment was blocked. Give the Render API key Deploys → Run permission, "
                    "then manually deploy the service."
                )
                return self.response(web.Response(
                    status=503,
                    text="Your session was saved in Render, but automatic redeployment was blocked. "
                         "Open Render and manually deploy the service.",
                ))
            await self.notify_owner(
                "❌ Telegram login succeeded, but Render could not save the session. "
                "Check RENDER_API_KEY, RENDER_SERVICE_ID, and Environment variables → Write permission."
            )
            return self.response(web.Response(status=500, text="Saving the session in Render failed. Check the control bot for instructions."))
        suffix = f" Deployment ID: {deploy_id}." if deploy_id else ""
        await self.notify_owner(
            "✅ Telegram login verified. Session saved in Render and redeployment started. "
            "The userbot will start when the new deployment becomes Live.\n\n"
            "Never share your OTP, 2FA password, or SESSION_STRING." + suffix
        )
        return self.response(web.Response(
            text="<!doctype html><html><head><meta name='viewport' content='width=device-width,initial-scale=1'><title>Login complete</title></head>"
                 "<body style='font:16px system-ui;background:#10131b;color:#fff;padding:30px'>"
                 "<h2>Telegram login completed</h2><p>Your session was saved in Render. You can close this page.</p></body></html>",
            content_type="text/html",
        ))
