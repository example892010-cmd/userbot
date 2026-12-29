from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from pyrogram import Client, filters, idle
from pyrogram.errors import SessionPasswordNeeded

from .config import Config
from .database import Database
from .links import extract_urls
from .render_api import RenderAPIError, persist_session_and_deploy
from .telegram_ops import resolve_bot, send_to_bot_and_wait
from .workflow import AutomationWorkflow


log = logging.getLogger(__name__)


def register_userbot_handlers(app: Client, db: Database, config: Config) -> None:
    """Register the original Saved Messages automation handlers unchanged in behavior."""
    workflow: AutomationWorkflow | None = None

    @app.on_message(filters.private, group=0)
    async def commands_handler(client: Client, message: Any) -> None:
        nonlocal workflow
        if not client.me or int(message.chat.id) != int(client.me.id):
            return
        text = (message.text or message.caption or "").strip()
        if not text.startswith("/"):
            return
        parts = text.split(maxsplit=1)
        command = parts[0].split("@", 1)[0].lower()
        argument = parts[1].strip() if len(parts) > 1 else ""

        if command in {"/start", "/help"}:
            await message.reply_text(
                "ANIFLIX Userbot is running.\n\n"
                "/settings - show configured bots\n"
                "/setbypass @BotUsername - set bypass bot\n"
                "/setfilestore @BotUsername - set existing File Store bot\n"
                "/setshortener @BotUsername - set URL shortener bot\n"
                "/testbots - test all configured bots\n"
                "/status - show recent job status\n"
                "/cancel - request cancellation of the active job\n\n"
                "Forward one post containing the source link to Saved Messages to start processing."
            )
            return

        if command == "/settings":
            values = db.all_settings()
            await message.reply_text(
                "⚙️ ANIFLIX Userbot settings\n\n"
                f"Bypass Bot: {values.get('bypass', 'Not set')}\n"
                f"File Store Bot: {values.get('filestore', 'Not set')}\n"
                f"Shortener Bot: {values.get('shortener', 'Not set')}\n\n"
                "Set or change them with:\n"
                "/setbypass @BotUsername\n"
                "/setfilestore @BotUsername\n"
                "/setshortener @BotUsername\n\n"
                "For a personal-account userbot, settings are text commands rather than bot-style inline buttons."
            )
            return

        setting_commands = {
            "/setbypass": "bypass",
            "/setfilestore": "filestore",
            "/setshortener": "shortener",
        }
        if command in setting_commands:
            if not argument:
                await message.reply_text(f"Usage: {command} @BotUsername")
                return
            try:
                bot = await resolve_bot(client, argument)
                username = "@" + (bot.username or argument.lstrip("@"))
                db.set_setting(setting_commands[command], username)
                await message.reply_text(f"✅ {setting_commands[command].title()} Bot saved: {username}")
            except Exception as exc:
                await message.reply_text(f"❌ Could not save bot: {str(exc)[:500]}")
            return

        if command == "/testbots":
            values = db.all_settings()
            names = [(key, values.get(key)) for key in ("bypass", "filestore", "shortener")]
            if any(not value for _, value in names):
                missing = ", ".join(key for key, value in names if not value)
                await message.reply_text(f"Set these first using /settings: {missing}")
                return
            lines = ["🧪 Bot connection test"]
            for key, username in names:
                try:
                    bot = await resolve_bot(client, str(username))
                    replies = await send_to_bot_and_wait(
                        client, bot, "/start", idle_seconds=3, max_wait_seconds=12
                    )
                    if replies:
                        lines.append(f"✅ {key.title()}: {username} — replied")
                    else:
                        lines.append(f"⚠️ {key.title()}: {username} — account found, but no /start reply observed")
                except Exception as exc:
                    lines.append(f"❌ {key.title()}: {username} — {str(exc)[:180]}")
            await message.reply_text("\n".join(lines))
            return

        if command == "/status":
            import sqlite3

            conn = sqlite3.connect(config.database_path)
            try:
                rows = conn.execute(
                    "SELECT id,status,step,error FROM jobs ORDER BY id DESC LIMIT 8"
                ).fetchall()
            finally:
                conn.close()
            if not rows:
                await message.reply_text("No processing jobs yet.")
            else:
                lines = ["📊 Recent jobs"]
                for job_id, status, step, error in rows:
                    line = f"#{job_id}: {status} ({step})"
                    if error:
                        line += f" — {str(error)[:120]}"
                    lines.append(line)
                await message.reply_text("\n".join(lines))
            return

        if command == "/cancel":
            if workflow:
                workflow.request_cancel()
                await message.reply_text(
                    "Cancellation requested. The current operation will stop at the next safe checkpoint."
                )
            else:
                await message.reply_text("No active workflow is running.")
            return

        await message.reply_text("Unknown command. Send /help for available commands.")

    @app.on_message(filters.private, group=1)
    async def post_handler(client: Client, message: Any) -> None:
        nonlocal workflow
        if not client.me or int(message.chat.id) != int(client.me.id):
            return
        body = message.text or message.caption or ""
        if body.startswith("/"):
            return
        # Only posts explicitly forwarded into Saved Messages start a workflow.
        # This also prevents the userbot's own replacement/status messages from looping.
        if not getattr(message, "forward_date", None):
            return
        if not extract_urls(message):
            return
        if workflow is None:
            workflow = AutomationWorkflow(client, db, config)
        await workflow.process_post(message)


async def start_userbot(config: Config, db: Database) -> Client:
    """Verify authorization before calling start(), so Render never reaches ainput()."""
    if not config.session_string:
        raise RuntimeError("SESSION_STRING is not configured")

    probe = Client(
        name=f"{config.session_name}_auth_check",
        api_id=config.api_id,
        api_hash=config.api_hash,
        session_string=config.session_string,
        no_updates=True,
    )
    authorized = False
    try:
        authorized = await probe.connect()
    finally:
        if probe.is_connected:
            await probe.disconnect()

    if not authorized:
        raise RuntimeError("The saved Telegram session is not authorized. Use the control bot /login flow.")

    app = Client(
        name=config.session_name,
        api_id=config.api_id,
        api_hash=config.api_hash,
        session_string=config.session_string,
        workers=8,
    )
    register_userbot_handlers(app, db, config)
    try:
        await app.start()
        me = await app.get_me()
        log.info("Logged in as %s (id=%s)", me.username or me.first_name, me.id)
        try:
            await app.send_message("me", "✅ ANIFLIX Userbot started. Send /settings to configure the three bots.")
        except Exception:
            log.warning("Userbot started, but its startup notice could not be sent to Saved Messages")
        return app
    except Exception:
        if app.is_connected:
            await app.stop()
        raise


async def run_login_control_bot(config: Config) -> None:
    """Owner-only phone/OTP/2FA login flow, delivered through the control bot's PM."""
    if not config.control_bot_token:
        raise ValueError("Set CONTROL_BOT_TOKEN in Render Environment Variables")
    if config.owner_id <= 0:
        raise ValueError("Set OWNER_ID to your numeric Telegram user ID")

    control = Client(
        "aniflix_login_control",
        api_id=config.api_id,
        api_hash=config.api_hash,
        bot_token=config.control_bot_token,
        no_updates=False,
    )
    login_client: Client | None = None
    login_step: str | None = None
    phone_number: str | None = None
    phone_code_hash: str | None = None

    async def delete_secret_message(message: Any) -> None:
        try:
            await message.delete()
        except Exception:
            # Deletion is best-effort; the code/password is never written to logs.
            pass

    async def notify_owner(text: str) -> None:
        await control.send_message(config.owner_id, text)

    async def reset_login() -> None:
        nonlocal login_client, login_step, phone_number, phone_code_hash
        if login_client is not None:
            try:
                if login_client.is_connected:
                    await login_client.disconnect()
            except Exception:
                log.warning("Could not cleanly close the temporary login session")
        login_client = None
        login_step = None
        phone_number = None
        phone_code_hash = None

    async def complete_login(message: Any) -> None:
        nonlocal login_client, login_step, phone_number, phone_code_hash
        assert login_client is not None
        session_string = await login_client.export_session_string()
        await reset_login()
        await notify_owner("✅ Telegram login verified. Saving the session securely in Render…")

        try:
            deploy_id = await asyncio.to_thread(
                persist_session_and_deploy,
                config.render_api_key,
                config.render_service_id,
                session_string,
            )
        except RenderAPIError as exc:
            error = str(exc)
            if "session was saved in Render" in error:
                await notify_owner(
                    "⚠️ Your SESSION_STRING was saved in Render, but automatic redeployment was blocked. "
                    "Give this Render API key Deploys → Run permission, then manually deploy the service."
                )
            else:
                await notify_owner(
                    "❌ Render could not save the session. Check RENDER_API_KEY, RENDER_SERVICE_ID, "
                    "and Environment variables → Write permission. Then send /login again."
                )
            log.error("Render session persistence failed: %s", error)
            return

        suffix = f" Deployment ID: {deploy_id}." if deploy_id else ""
        await notify_owner(
            "✅ Session saved in Render and redeployment started. The userbot will start automatically "
            "with the saved session when the new deployment becomes Live.\n\n"
            "Do not share your OTP, 2FA password, or SESSION_STRING with anyone." + suffix
        )

    @control.on_message(filters.private, group=0)
    async def control_handler(client: Client, message: Any) -> None:
        nonlocal login_client, login_step, phone_number, phone_code_hash
        if not message.from_user or int(message.from_user.id) != int(config.owner_id):
            return
        if int(message.chat.id) != int(config.owner_id):
            return

        raw_text = message.text or ""
        text = raw_text.strip()
        command = text.split(maxsplit=1)[0].split("@", 1)[0].lower() if text.startswith("/") else ""

        if command in {"/start", "/help"}:
            await message.reply_text(
                "ANIFLIX Userbot login control\n\n"
                "Send /login to authorize your personal Telegram account.\n"
                "I will ask for your phone number, Telegram OTP, and 2FA password only if enabled.\n"
                "Send /cancel to stop the login process.\n\n"
                "Only the configured owner can use this bot."
            )
            return

        if command == "/status":
            if login_step:
                await message.reply_text(f"Login is waiting for: {login_step}.")
            else:
                await message.reply_text("No login is in progress. Send /login to begin.")
            return

        if command == "/cancel":
            await reset_login()
            await message.reply_text("Login cancelled. No new session was saved.")
            return

        if command == "/login":
            if login_client is not None:
                await message.reply_text("A login is already in progress. Continue it or send /cancel.")
                return
            if not config.render_api_key or not config.render_service_id:
                await message.reply_text("Set RENDER_API_KEY and RENDER_SERVICE_ID before starting login.")
                return
            candidate = Client(
                "aniflix_pending_login",
                api_id=config.api_id,
                api_hash=config.api_hash,
                in_memory=True,
                no_updates=True,
            )
            try:
                already_authorized = await candidate.connect()
                if already_authorized:
                    await candidate.disconnect()
                    await message.reply_text("This temporary login is already authorized. Send /login again.")
                    return
            except Exception:
                if candidate.is_connected:
                    await candidate.disconnect()
                await message.reply_text("❌ Could not connect to Telegram to begin login. Please try /login again.")
                return
            login_client = candidate
            login_step = "phone number"
            await message.reply_text(
                "📱 Send your Telegram phone number in international format, for example +919876543210.\n\n"
                "Send /cancel to stop. Any phone/OTP/password message is deleted from this chat when possible."
            )
            return

        if login_client is None or login_step is None:
            await message.reply_text("Send /login to begin account authorization.")
            return

        if text.startswith("/"):
            await message.reply_text("Continue the current login step or send /cancel.")
            return

        await delete_secret_message(message)

        if login_step == "phone number":
            normalized = re.sub(r"[\s()\-]", "", text)
            if not re.fullmatch(r"\+?[1-9]\d{6,14}", normalized):
                await notify_owner("That phone number does not look valid. Send it in international format, including country code.")
                return
            if not normalized.startswith("+"):
                normalized = "+" + normalized
            try:
                sent_code = await login_client.send_code(normalized)
            except Exception:
                await notify_owner("❌ Telegram could not send a login code. Check the number and try /login again.")
                await reset_login()
                return
            phone_number = normalized
            phone_code_hash = sent_code.phone_code_hash
            login_step = "OTP"
            await notify_owner(
                "🔐 Telegram sent a login code. Send the code here exactly as received.\n"
                "Do not share it with anyone else."
            )
            return

        if login_step == "OTP":
            code = re.sub(r"\s+", "", text)
            if not code or not code.isdigit():
                await notify_owner("Send only the numeric Telegram login code, or /cancel.")
                return
            try:
                signed_in = await login_client.sign_in(phone_number, phone_code_hash, code)
                # Pyrogram returns False or TermsOfService when Telegram requires
                # a new-account sign-up rather than authorizing an existing account.
                if not hasattr(signed_in, "is_bot"):
                    await notify_owner(
                        "❌ Telegram did not authorize this as an existing account. "
                        "This login flow supports signing in to an existing account only."
                    )
                    await reset_login()
                    return
            except SessionPasswordNeeded:
                login_step = "2FA password"
                await notify_owner("🔒 Two-step verification is enabled. Send your Telegram 2FA password here.")
                return
            except Exception:
                await notify_owner("❌ That login code was not accepted or has expired. Send /login to restart.")
                await reset_login()
                return
            await complete_login(message)
            return

        if login_step == "2FA password":
            try:
                await login_client.check_password(raw_text)
            except Exception:
                await notify_owner("❌ The 2FA password was not accepted. Send it again, or /cancel.")
                return
            await complete_login(message)

    await control.start()
    log.info("Login control bot is ready; waiting for owner /login")
    try:
        await idle()
    finally:
        await reset_login()
        if control.is_connected:
            await control.stop()


async def run() -> None:
    config = Config.from_env()
    logging.basicConfig(
        level=getattr(logging, config.log_level, logging.INFO),
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    db = Database(config.database_path)
    app: Client | None = None
    try:
        if config.session_string:
            try:
                app = await start_userbot(config, db)
                await idle()
                return
            except Exception as exc:
                log.error(
                    "Saved user session could not start (%s). Falling back to the private login bot.",
                    type(exc).__name__,
                )

        await run_login_control_bot(config)
    finally:
        if app is not None and app.is_connected:
            await app.stop()
        db.close()


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
