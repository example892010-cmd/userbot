ANIFLIX Userbot — secure webpage login update

Changed files:
- requirements.txt — adds aiohttp for the Render HTTPS login page.
- aniflix_userbot/app.py — replaces Telegram-chat OTP entry with an owner-only private webpage link; retains the existing Saved Messages automation handlers.
- aniflix_userbot/login_web.py (new) — short-lived random login URL, HTTPS enforcement, CSRF cookie/token validation, phone/OTP/2FA handling, attempt limits, and Render session persistence.
- .env.example — documents the optional PUBLIC_BASE_URL fallback.
- README.md — documents the iPhone Safari webpage login.

New test:
- tests/test_login_web.py — checks HTTPS enforcement, token expiry, CSRF validation, spaced OTP normalization, 2FA webpage submission, security headers, and successful mocked Render persistence.

Render:
- Build command: pip install -r requirements.txt
- Start command: python main.py
- Required login settings: API_ID, API_HASH, CONTROL_BOT_TOKEN, OWNER_ID, RENDER_API_KEY, RENDER_SERVICE_ID.
- Render supplies PORT and normally RENDER_EXTERNAL_URL. If not, set PUBLIC_BASE_URL=https://YOUR-SERVICE.onrender.com.

Use /login in the private control bot chat, then open the generated HTTPS link in Safari. Do not enter OTPs or 2FA passwords into Telegram chat. The webpage is custom-hosted by this Render service, not an official Telegram website. Telegram's own authorization/security checks still apply.
