# Update notes — phone-based Render login and Free Web Service support

## Edited files

- `aniflix_userbot/app.py` — removes the personal-account terminal prompt from Render startup; adds owner-only control-bot `/login`, `/status`, and `/cancel`; `/login` issues a private HTTPS webpage link instead of collecting OTP/password in Telegram chat; preserves the existing Saved Messages automation handlers.
- `aniflix_userbot/config.py` — adds control-bot token, numeric owner ID, Render API credentials, session directory, database path and persistent-storage preparation.
- `.env.example` — documents login control bot and both Free/paid persistence settings.
- `README.md` — adds Render Free Web Service setup, UptimeRobot health monitoring, Render API persistence, phone-only login and security notes.
- `tests/test_config.py` — tests new required configuration and Render API pairing validation.

## New files

- `.python-version` — pins Render to Python 3.11.11 for Pyrogram 2.0.106.
- `aniflix_userbot/login_flow.py` — validates phone numbers and OTP input and stores only transient login-flow state.
- `aniflix_userbot/login_web.py` — serves the short-lived HTTPS login page with CSRF protection, expiry, attempt limits, OTP/2FA submission, and Render session persistence.
- `aniflix_userbot/render_store.py` — writes the session/settings to Render service environment variables and triggers a deploy after session backup.
- `aniflix_userbot/health_server.py` — serves `/health` on Render's assigned `PORT` without adding a web framework dependency.
- `tests/test_login_flow.py` — tests login input validation and state reset.
- `tests/test_login_web.py` — tests the webpage login flow, CSRF/HTTPS/token protections, spaced OTPs, 2FA, and mocked Render persistence.
- `tests/test_render_store.py` — tests Render API request order and secret redaction.
- `tests/test_health_server.py` — tests the health endpoint.
- `UPDATE_NOTES.md` — this file.

## Preserved automation modules

The SQLite database, link parsing, Telegram polling, bypass/File Store/shortener workflow, Saved Messages commands, and per-file job checkpoints remain in the project. The existing File Store bot is not modified. On Render Free, the SQLite file itself remains ephemeral; bot usernames are mirrored to Render environment variables when API persistence is configured.


## Manual bypass + automatic File Store handoff
- The userbot now sends the bypassed Telegram deep link to Saved Messages for the owner to tap manually.
- The owner forwards the downloaded files back to Saved Messages in order.
- The userbot waits for the media batch, sends `/getlink` to the configured File Store bot, forwards files in order, and clicks the Generate Link inline button.
- It checks both a new bot reply and an edited button message for the generated URL before sending it to the configured shortener.
