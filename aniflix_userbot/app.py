from __future__ import annotations

import asyncio
import logging
from typing import Any

from pyrogram import Client, filters, idle

from .config import Config
from .database import Database
from .links import extract_urls
from .telegram_ops import resolve_bot, send_to_bot_and_wait
from .workflow import AutomationWorkflow


async def run() -> None:
    config = Config.from_env()
    logging.basicConfig(
        level=getattr(logging, config.log_level, logging.INFO),
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    db = Database(config.database_path)
    client_kwargs: dict[str, Any] = {
        "name": config.session_name,
        "api_id": config.api_id,
        "api_hash": config.api_hash,
        "workers": 8,
    }
    if config.session_string:
        client_kwargs["session_string"] = config.session_string
    app = Client(**client_kwargs)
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
                    # A harmless /start request checks that the bot chat can accept messages.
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
            # A short status summary from the local database.
            import sqlite3
            conn = sqlite3.connect(config.database_path)
            rows = conn.execute(
                "SELECT id,status,step,error FROM jobs ORDER BY id DESC LIMIT 8"
            ).fetchall()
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
        if body.startswith("/"):
            return
        # This workflow is explicitly for posts forwarded into Saved Messages.
        # The guard also prevents this userbot's own replacement/status messages from looping.
        if not getattr(message, "forward_date", None):
            return
        if not extract_urls(message):
            return
        if workflow is None:
            workflow = AutomationWorkflow(client, db, config)
        await workflow.process_post(message)

    await app.start()
    me = await app.get_me()
    workflow = AutomationWorkflow(app, db, config)
    logging.getLogger(__name__).info("Logged in as %s (id=%s)", me.username or me.first_name, me.id)
    await app.send_message("me", "✅ ANIFLIX Userbot started. Send /settings to configure the three bots.")
    try:
        await idle()
    finally:
        await app.stop()
        db.close()


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
