from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

from pyrogram import Client, filters, idle

from .config import Config
from .database import Database
from .links import extract_urls
from .login_flow import LoginState, normalize_code, normalize_phone
from .health_server import start_health_server
from .render_store import RenderAPIError, RenderEnvStore
from .telegram_ops import resolve_bot, send_to_bot_and_wait
from .workflow import AutomationWorkflow

log = logging.getLogger(__name__)


async def run() -> None:
    config = Config.from_env()
    os.umask(0o077)  # Restrict local SQLite/session file permissions on all platforms.
    config.prepare_storage()
    logging.basicConfig(
        level=getattr(logging, config.log_level, logging.INFO),
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    db = Database(config.database_path)
    render_store = RenderEnvStore(config.render_api_key, config.render_service_id)
    setting_env_names = {
        "bypass": "ANIFLIX_BYPASS_BOT",
        "filestore": "ANIFLIX_FILESTORE_BOT",
        "shortener": "ANIFLIX_SHORTENER_BOT",
    }
    # Render Free filesystems are ephemeral. Restore settings mirrored to service env vars.
    for setting_key, env_name in setting_env_names.items():
        persisted_value = os.getenv(env_name, "").strip()
        if persisted_value:
            db.set_setting(setting_key, persisted_value)

    user_kwargs: dict[str, Any] = {
        "name": config.session_name,
        "api_id": config.api_id,
        "api_hash": config.api_hash,
        "workdir": config.session_dir,
        "workers": 8,
    }
    if config.session_string:
        user_kwargs["session_string"] = config.session_string
        user_kwargs["in_memory"] = True
    app = Client(**user_kwargs)

    control_bot = Client(
        "aniflix_control_bot",
        api_id=config.api_id,
        api_hash=config.api_hash,
        bot_token=config.control_bot_token,
        workdir=config.session_dir,
        workers=4,
    )

    workflow: AutomationWorkflow | None = None
    login_state = LoginState()
    userbot_ready = False
    logout_requires_restart = False
    auth_lock = asyncio.Lock()

    async def delete_sensitive_message(message: Any) -> None:
        # Best effort: OTP/password input should not remain visible in the bot chat.
        try:
            await message.delete()
        except Exception:
            pass

    async def activate_userbot() -> None:
        nonlocal workflow, userbot_ready
        async with auth_lock:
            if userbot_ready:
                return
            app.me = await app.get_me()
            await app.initialize()
            workflow = AutomationWorkflow(app, db, config)
            userbot_ready = True
            log.info("Personal Telegram account authorized (user_id=%s)", app.me.id)
            try:
                await app.send_message(
                    "me",
                    "✅ ANIFLIX Userbot started. Send /settings in Saved Messages to configure the three bots.",
                )
            except Exception:
                log.exception("Userbot started but could not send its Saved Messages startup notice")

    async def finish_login(success_message: str) -> None:
        """Activate the user client and persist a restart-safe session when configured."""
        await activate_userbot()
        if render_store.enabled:
            try:
                session_string = await app.export_session_string()
                await asyncio.to_thread(render_store.save_session_and_deploy, session_string)
            except Exception as exc:
                log.warning("Could not persist login through Render API (%s)", exc.__class__.__name__)
                await control_bot.send_message(
                    config.owner_id,
                    success_message + "\n\n⚠️ Login works on this running instance, but automatic session saving failed. Check RENDER_API_KEY and RENDER_SERVICE_ID; the session may be lost on a restart.",
                )
            else:
                await control_bot.send_message(
                    config.owner_id,
                    success_message + "\n\n✅ Session saved securely in the Render environment. A Render deployment has been queued so future restarts can restore it automatically.",
                )
        elif config.session_string:
            await control_bot.send_message(config.owner_id, success_message + "\n\nYour SESSION_STRING is already configured in Render.")
        else:
            await control_bot.send_message(
                config.owner_id,
                success_message + "\n\n⚠️ No Render API persistence is configured. The session is currently saved only on this instance. To survive Free Web Service restarts, configure RENDER_API_KEY and RENDER_SERVICE_ID; a paid service can instead use a persistent disk.",
            )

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
                "These settings are saved in SQLite and backed up to Render environment variables when API persistence is enabled."
            )
            return

        setting_commands = {"/setbypass": "bypass", "/setfilestore": "filestore", "/setshortener": "shortener"}
        if command in setting_commands:
            if not argument:
                await message.reply_text(f"Usage: {command} @BotUsername")
                return
            try:
                bot = await resolve_bot(client, argument)
                username = "@" + (bot.username or argument.lstrip("@"))
                setting_key = setting_commands[command]
                db.set_setting(setting_key, username)
                if render_store.enabled:
                    try:
                        await asyncio.to_thread(render_store.set_env_var, setting_env_names[setting_key], username)
                    except RenderAPIError:
                        log.warning("Could not mirror %s bot setting to Render environment", setting_key)
                        await message.reply_text(f"⚠️ {setting_key.title()} Bot saved in SQLite, but Render environment backup failed. It may be lost after a Free instance restart.")
                    else:
                        await message.reply_text(f"✅ {setting_key.title()} Bot saved and backed up to Render: {username}")
                else:
                    await message.reply_text(f"✅ {setting_key.title()} Bot saved: {username}")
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
                    replies = await send_to_bot_and_wait(client, bot, "/start", idle_seconds=3, max_wait_seconds=12)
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
            rows = conn.execute("SELECT id,status,step,error FROM jobs ORDER BY id DESC LIMIT 8").fetchall()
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
                await message.reply_text("Cancellation requested. The current operation will stop at the next safe checkpoint.")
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
        if body.startswith("/") or not getattr(message, "forward_date", None):
            return
        if not extract_urls(message):
            return
        if workflow is None:
            workflow = AutomationWorkflow(client, db, config)
        await workflow.process_post(message)

    async def reply_control(message: Any, content: str) -> None:
        # Send a fresh bot message rather than replying to user input; login inputs
        # are deleted best-effort immediately after being read.
        await control_bot.send_message(config.owner_id, content)

    @control_bot.on_message(filters.private)
    async def control_handler(client: Client, message: Any) -> None:
        nonlocal userbot_ready, logout_requires_restart
        sender = getattr(message, "from_user", None)
        if not sender or int(sender.id) != config.owner_id or int(message.chat.id) != config.owner_id:
            # The control bot intentionally gives no details to other users.
            return
        incoming = (message.text or "").strip()
        if not incoming:
            return

        command = incoming.split(maxsplit=1)[0].split("@", 1)[0].lower()
        if command in {"/start", "/help"}:
            await reply_control(
                message,
                "🔐 ANIFLIX Login Control\n\n"
                "/login - sign in to your personal Telegram account\n"
                "/status - check userbot login status\n"
                "/cancel - cancel an unfinished login\n"
                "/logout - log out the personal Telegram account\n\n"
                "Only the configured OWNER_ID can use this bot. Phone number, OTP and 2FA password inputs are deleted best-effort after processing.\n\n"
                "Security: this control bot receives the login code/password you type here. Use only a bot you created and keep its token private.",
            )
            return

        if command == "/status":
            if userbot_ready:
                await reply_control(message, f"✅ Personal account is logged in. User ID: {app.me.id if app.me else 'unknown'}")
            elif login_state.stage != "idle":
                labels = {"phone": "waiting for phone number", "code": "waiting for Telegram OTP", "password": "waiting for 2FA password"}
                await reply_control(message, f"⏳ Login in progress: {labels.get(login_state.stage, login_state.stage)}")
            else:
                await reply_control(message, "Not logged in. Send /login to authorize your personal Telegram account.")
            return

        if command == "/cancel":
            login_state.reset()
            if not userbot_ready and app.is_connected:
                try:
                    await app.disconnect()
                except Exception:
                    pass
            await reply_control(message, "Login cancelled. Send /login to start again.")
            return

        if command == "/logout":
            login_state.reset()
            if userbot_ready:
                try:
                    await app.log_out()
                    userbot_ready = False
                    logout_requires_restart = True
                    if render_store.enabled:
                        try:
                            await asyncio.to_thread(render_store.clear_session_and_deploy)
                        except RenderAPIError:
                            log.warning("Local logout succeeded but Render SESSION_STRING could not be cleared")
                            await reply_control(message, "⚠️ The local account logged out, but Render could not clear SESSION_STRING. Remove SESSION_STRING manually from Render Environment before restarting, or it will log back in.")
                        else:
                            await reply_control(message, "✅ Personal Telegram account logged out. SESSION_STRING was cleared from Render and a fresh deployment was queued.")
                    elif config.session_string:
                        await reply_control(message, "✅ Local logout completed. Also remove SESSION_STRING from Render Environment and redeploy; otherwise the account will log back in.")
                    else:
                        await reply_control(message, "✅ Personal Telegram account logged out and its saved session file deleted. Restart the Render service before sending /login again.")
                except Exception:
                    log.exception("User account logout failed")
                    await reply_control(message, "❌ Logout failed. Check the Render logs and try again.")
            else:
                if app.is_connected:
                    try:
                        await app.disconnect()
                    except Exception:
                        pass
                await reply_control(message, "The personal account is not currently logged in.")
            return

        if command == "/login":
            if logout_requires_restart:
                await reply_control(message, "The previous session was deleted. Restart the Render service once, then send /login again.")
                return
            if userbot_ready:
                await reply_control(message, "✅ Your personal Telegram account is already logged in and the userbot is running.")
                return
            try:
                if not app.is_connected:
                    already_authorized = await app.connect()
                    if already_authorized:
                        await activate_userbot()
                        await reply_control(message, "✅ Existing session restored. Your userbot is running.")
                        return
                login_state.reset()
                login_state.stage = "phone"
                await reply_control(message, "Enter your personal Telegram phone number with country code. Example: +919876543210")
            except Exception:
                log.exception("Could not prepare the personal-account login")
                await reply_control(message, "❌ Could not connect to Telegram. Check API_ID/API_HASH and try /login again.")
            return

        if login_state.stage == "idle":
            await reply_control(message, "Send /login to begin, or /help to see the commands.")
            return

        if command.startswith("/"):
            await reply_control(message, "Please send the requested value, or /cancel to stop login.")
            return

        if login_state.stage == "phone":
            try:
                phone = normalize_phone(incoming)
            except ValueError as exc:
                await delete_sensitive_message(message)
                await reply_control(message, str(exc))
                return
            await delete_sensitive_message(message)
            try:
                if not app.is_connected:
                    await app.connect()
                sent = await app.send_code(phone)
                login_state.phone = phone
                login_state.phone_code_hash = sent.phone_code_hash
                login_state.stage = "code"
                await reply_control(message, "📩 Telegram sent a login code to your Telegram app or phone. Enter the numeric code here. Your message will be deleted after processing.")
            except Exception as exc:
                log.warning("Telegram send-code request failed (%s)", exc.__class__.__name__)
                login_state.reset()
                if app.is_connected and not userbot_ready:
                    try:
                        await app.disconnect()
                    except Exception:
                        pass
                await reply_control(message, "❌ Telegram could not send a login code. Check the number/country code, wait briefly, and send /login again.")
            return

        if login_state.stage == "code":
            try:
                code = normalize_code(incoming)
            except ValueError as exc:
                await delete_sensitive_message(message)
                await reply_control(message, str(exc))
                return
            await delete_sensitive_message(message)
            try:
                await app.sign_in(login_state.phone, login_state.phone_code_hash, code)
                login_state.reset()
                await finish_login("🎉 Login successful! Your personal-account userbot is now running on Render.")
            except Exception as exc:
                error_name = exc.__class__.__name__
                if error_name == "SessionPasswordNeeded":
                    login_state.stage = "password"
                    await reply_control(message, "🔐 Two-Step Verification is enabled. Enter your Telegram 2FA password.")
                elif error_name == "PhoneCodeInvalid":
                    await reply_control(message, "❌ That login code is incorrect. Enter the latest Telegram code again.")
                elif error_name == "PhoneCodeExpired":
                    login_state.reset()
                    try:
                        await app.disconnect()
                    except Exception:
                        pass
                    await reply_control(message, "⌛ That login code expired. Send /login to request a new one.")
                else:
                    log.warning("Telegram sign-in failed (%s)", error_name)
                    login_state.reset()
                    try:
                        await app.disconnect()
                    except Exception:
                        pass
                    await reply_control(message, "❌ Telegram rejected the login attempt. Send /login to restart the login process.")
            return

        if login_state.stage == "password":
            password = incoming
            await delete_sensitive_message(message)
            try:
                await app.check_password(password)
                login_state.reset()
                await finish_login("🎉 Two-Step Verification accepted. Login successful; your userbot is running on Render.")
            except Exception as exc:
                error_name = exc.__class__.__name__
                log.warning("Telegram 2FA verification failed (%s)", error_name)
                if error_name in {"PasswordHashInvalid", "BadRequest"}:
                    await reply_control(message, "❌ Incorrect 2FA password. Enter it again, or send /cancel to stop.")
                else:
                    login_state.reset()
                    try:
                        await app.disconnect()
                    except Exception:
                        pass
                    await reply_control(message, "❌ Could not complete 2FA verification. Send /login to restart.")
            return

    health_server = None
    try:
        # Render Web Services require an HTTP listener. Local runs without PORT skip it.
        health_server = await start_health_server(os.getenv("PORT"))
        await control_bot.start()
        log.info("Login control bot started")

        # connect() does not prompt. If the session is not authorized, login is completed
        # later through the private control bot chat instead of Render's non-interactive shell.
        try:
            is_authorized = await app.connect()
            if is_authorized:
                await activate_userbot()
                log.info("Restored the saved personal-account session")
            else:
                log.info("Personal account is not authorized; waiting for /login in the control bot")
                try:
                    await control_bot.send_message(
                        config.owner_id,
                        "🔐 ANIFLIX is online but your personal account is not logged in. Open this bot and send /login.",
                    )
                except Exception:
                    # Telegram bots cannot initiate a private conversation until the owner
                    # opens the bot and presses Start. The service should still stay alive.
                    log.info("Owner has not opened the control bot chat yet")
        except Exception as exc:
            log.warning("Could not restore the saved user session (%s); use /login in the control bot", exc.__class__.__name__)
            if app.is_connected:
                try:
                    await app.disconnect()
                except Exception:
                    pass
            try:
                await control_bot.send_message(config.owner_id, "⚠️ Saved session could not be restored. Send /login here to sign in again.")
            except Exception:
                log.info("Owner has not opened the control bot chat yet")

        await idle()
    finally:
        if health_server is not None:
            health_server.close()
            await health_server.wait_closed()
        if app.is_initialized:
            await app.stop()
        elif app.is_connected:
            await app.disconnect()
        if control_bot.is_initialized:
            await control_bot.stop()
        db.close()


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
