from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

from pyrogram import Client, filters, idle

from .config import Config
from .database import Database
from .links import extract_urls
from .telegram_ops import resolve_bot, send_to_bot_and_wait
from .workflow import AutomationWorkflow


log = logging.getLogger(__name__)


def register_userbot_handlers(app: Client, db: Database, config: Config) -> None:
    """Register the original Saved Messages automation handlers unchanged in behavior."""
    workflow: AutomationWorkflow | None = None
    file_batch_tasks: dict[int, asyncio.Task] = {}
    file_batch_versions: dict[int, int] = {}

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
                "Forward a post with its source link to Saved Messages. Tap the bypass link the userbot sends, then forward the downloaded files back to Saved Messages in order. The userbot will store them and generate the shortened link."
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

    @app.on_message(filters.private & filters.media, group=2)
    async def saved_files_handler(client: Client, message: Any) -> None:
        """Collect only files the owner forwards into Saved Messages for a pending job."""
        nonlocal workflow
        if not client.me or int(message.chat.id) != int(client.me.id):
            return
        if not getattr(message, "forward_date", None):
            return
        from .telegram_ops import message_has_media
        if not message_has_media(message):
            return
        pending = db.get_waiting_job()
        if not pending:
            return
        data = pending.get("data", {})
        if int(message.id) <= int(data.get("files_after_id", 0)):
            return
        job_id = int(pending["id"])
        db.add_job_file(job_id, int(message.chat.id), int(message.id))
        file_batch_versions[job_id] = file_batch_versions.get(job_id, 0) + 1

        current = file_batch_tasks.get(job_id)
        if current and not current.done():
            return

        async def finish_batch() -> None:
            nonlocal workflow
            # Wait until the owner has finished forwarding the batch; restart the
            # quiet-period timer whenever another forwarded media message arrives.
            while True:
                version = file_batch_versions.get(job_id, 0)
                await asyncio.sleep(max(3, min(config.bot_idle_seconds, 10)))
                if version == file_batch_versions.get(job_id, 0):
                    break
            rows = db.get_job_files(job_id)
            if not rows:
                return
            await client.send_message("me", f"📥 Job #{job_id}: detected {len(rows)} forwarded file(s). Starting File Store upload...")
            if workflow is None:
                workflow = AutomationWorkflow(client, db, config)
            await workflow.process_saved_files(job_id)
            file_batch_tasks.pop(job_id, None)
            file_batch_versions.pop(job_id, None)

        file_batch_tasks[job_id] = asyncio.create_task(finish_batch())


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
    """Owner-only control bot that issues a private HTTPS login page."""
    if not config.control_bot_token:
        raise ValueError("Set CONTROL_BOT_TOKEN in Render Environment Variables")
    if config.owner_id <= 0:
        raise ValueError("Set OWNER_ID to your numeric Telegram user ID")
    if not config.render_api_key or not config.render_service_id:
        raise ValueError("Set RENDER_API_KEY and RENDER_SERVICE_ID before web login")

    from .login_web import WebLoginManager

    control = Client(
        "aniflix_login_control",
        api_id=config.api_id,
        api_hash=config.api_hash,
        bot_token=config.control_bot_token,
        no_updates=False,
    )

    async def notify_owner(text: str) -> None:
        await control.send_message(config.owner_id, text)

    login = WebLoginManager(config, notify_owner)

    @control.on_message(filters.private, group=0)
    async def control_handler(client: Client, message: Any) -> None:
        if not message.from_user or int(message.from_user.id) != int(config.owner_id):
            return
        if int(message.chat.id) != int(config.owner_id):
            return

        text = (message.text or "").strip()
        command = text.split(maxsplit=1)[0].split("@", 1)[0].lower() if text.startswith("/") else ""

        if command in {"/start", "/help"}:
            await message.reply_text(
                "ANIFLIX Userbot login control\n\n"
                "Send /login to receive a private HTTPS login page.\n"
                "Enter your phone number, Telegram OTP, and optional 2FA password on that webpage—not in this chat.\n"
                "Send /status to check login progress or /cancel to close the page.\n\n"
                "Only the configured owner can use this bot."
            )
            return

        if command == "/status":
            if login.active:
                await message.reply_text(f"Web login is active. Waiting for: {login.stage}.")
            else:
                await message.reply_text("No web login is active. Send /login to create a private login page.")
            return

        if command == "/cancel":
            await login.reset()
            await message.reply_text("Login cancelled. The private login link is no longer valid.")
            return

        if command == "/login":
            try:
                link = await login.create_login_link()
            except Exception as exc:
                await message.reply_text(f"❌ Could not start login: {str(exc)[:250]}")
                return
            await message.reply_text(
                "🔐 Your private Telegram login page is ready:\n\n"
                f"{link}\n\n"
                "Open it in Safari. Enter your phone number, then the OTP and optional 2FA password on that page.\n"
                "The link expires in 15 minutes and is for your use only. Never forward it."
            )
            return

        await message.reply_text("Use /login, /status, /cancel, or /help.")

    await login.start_server()
    await control.start()
    log.info("HTTPS login server and owner control bot are ready")
    try:
        await idle()
    finally:
        await login.stop_server()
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
                from .health_server import start_health_server
                health_server = await start_health_server(os.getenv("PORT"))
                try:
                    await idle()
                finally:
                    if health_server is not None:
                        health_server.close()
                        await health_server.wait_closed()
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
