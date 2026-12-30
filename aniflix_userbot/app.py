from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

from pyrogram import Client, filters, idle

from .anime_auto_post import AnimeAutoPoster, DEFAULT_RENAME_FORMAT, resolve_channel_id, validate_rename_format
from .config import Config
from .database import Database
from .links import extract_urls
from .telegram_ops import resolve_bot, send_to_bot_and_wait
from .workflow import AutomationWorkflow


log = logging.getLogger(__name__)

def _forwarded_channel_chat(message: Any) -> Any | None:
    """Return the source channel when /setanimechannel replies to a forwarded post."""
    reply = getattr(message, "reply_to_message", None)
    if reply is None:
        return None
    forwarded_chat = getattr(reply, "forward_from_chat", None)
    if forwarded_chat is not None:
        return forwarded_chat
    origin = getattr(reply, "forward_origin", None)
    if origin is not None:
        return getattr(origin, "chat", None)
    return None


async def _resolve_channel_chat(client: Client, target: int | str) -> Any:
    """Resolve a channel from the logged-in account's dialogs before get_chat().

    Pyrogram can raise ``Peer id invalid`` for a valid private-channel ID when
    that peer's access hash has not yet been loaded into the session cache.
    Refreshing dialogs both warms that cache and lets us reuse the known Chat.
    """
    numeric_id = int(target) if isinstance(target, int) or str(target).lstrip("-").isdigit() else None
    if numeric_id is not None:
        async for dialog in client.get_dialogs():
            chat = getattr(dialog, "chat", None)
            if chat is not None and int(getattr(chat, "id", 0)) == numeric_id:
                return chat
    # Usernames and already-cached peers can be resolved directly.
    return await client.get_chat(target)


async def _handle_done_command(workflow: AutomationWorkflow | None, message: Any) -> None:
    """Handle /done in the logged-in account's Saved Messages chat."""
    if workflow is None or not workflow.finish_manual_files():
        await message.reply_text(
            "There is no active file collection to finish. Forward a post containing the source link first."
        )
        return
    await message.reply_text(
        "✅ File collection finished. Starting the File Store upload now..."
    )


def register_userbot_handlers(app: Client, db: Database, config: Config) -> None:
    """Register the original Saved Messages automation handlers unchanged in behavior."""
    workflow: AutomationWorkflow | None = None
    anime_auto_poster = AnimeAutoPoster(app, db, config)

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
                "/setanimechannel -100ChannelID - set the Anime File Channel (private channels supported)\n"
                "/setrenamebot @BotUsername - set the File Rename Bot\n"
                "/setrenameformat <template> - set the output filename format\n"
                "/testbots - test all configured Project 1 bots\n"
                "/status - show recent Project 1 job status\n"
                "/done - finish forwarding Project 1 files and start the upload\n"
                "/cancel - request cancellation of the active Project 1 job\n\n"
                "Project 1: forward a post containing the source link to Saved Messages, manually complete bypass, then send /done.\n"
                "Project 2: send exactly 3 original anime files to the configured Anime File Channel. No start command is needed.\n"
                "/batch2 - open a separate second 3-file collection in that Anime File Channel while Batch 1 is processing."
            )
            return

        if command == "/settings":
            values = db.all_settings()
            await message.reply_text(
                "⚙️ ANIFLIX Userbot settings\n\n"
                f"Bypass Bot: {values.get('bypass', 'Not set')}\n"
                f"File Store Bot: {values.get('filestore', 'Not set')}\n"
                f"Shortener Bot: {values.get('shortener', 'Not set')}\n"
                f"Anime File Channel: {values.get('anime_channel', 'Not set')}\n"
                f"Rename Bot: {values.get('rename_bot', 'Not set')}\n"
                f"Rename Format: {values.get('rename_format', DEFAULT_RENAME_FORMAT)}\n\n"
                "Set or change them with:\n"
                "/setbypass @BotUsername\n"
                "/setfilestore @BotUsername\n"
                "/setshortener @BotUsername\n"
                "/setanimechannel -100ChannelID\n"
                "/setrenamebot @BotUsername\n"
                "/setrenameformat {title} S{season} Ep{episode} [{quality}] [{audio}].{extension}\n\n"
                "Project 2 starts automatically after 3 files arrive in the configured Anime File Channel.\n"
                "Use /batch2 inside that channel to collect a separate second batch."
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

        if command == "/setanimechannel":
            try:
                if argument:
                    target: int | str = int(argument) if argument.lstrip("-").isdigit() else argument
                    chat = await _resolve_channel_chat(client, target)
                else:
                    forwarded_chat = _forwarded_channel_chat(message)
                    if forwarded_chat is None:
                        await message.reply_text(
                            "Usage: /setanimechannel -100ChannelID\n"
                            "Or reply to a forwarded post from the private channel with /setanimechannel.\n"
                            "The logged-in account must already be a member of that channel."
                        )
                        return
                    chat = await _resolve_channel_chat(client, int(forwarded_chat.id))
                channel_id = resolve_channel_id(chat)
                db.set_setting("anime_channel", str(channel_id))
                await message.reply_text(
                    f"✅ Anime File Channel saved: {getattr(chat, 'title', None) or channel_id}\n"
                    f"Channel ID: `{channel_id}`\n"
                    "Send exactly 3 original anime files to this channel to start Project 2."
                )
            except Exception as exc:
                await message.reply_text(f"❌ Could not access that channel: {str(exc)[:400]}")
            return

        if command == "/setrenamebot":
            if not argument:
                await message.reply_text("Usage: /setrenamebot @BotUsername")
                return
            try:
                bot = await resolve_bot(client, argument)
                username = "@" + (bot.username or argument.lstrip("@"))
                db.set_setting("rename_bot", username)
                db.set_setting("rename_bot_id", str(bot.id))
                await message.reply_text(f"✅ Rename Bot saved: {username}\nThe bot will always select the Document output option.")
            except Exception as exc:
                await message.reply_text(f"❌ Could not save Rename Bot: {str(exc)[:400]}")
            return

        if command == "/setrenameformat":
            if not argument:
                await message.reply_text(
                    "Usage: /setrenameformat {title} S{season} Ep{episode} [{quality}] [{audio}].{extension}\n\n"
                    "Available placeholders: {title}, {season}, {season_number}, {episode}, {quality}, {audio}, {extension}, {filename}."
                )
                return
            try:
                template = validate_rename_format(argument)
                db.set_setting("rename_format", template)
                sample = "Laid Off Cheat-Granting Mage S1 Ep4 [480p] [TAMIL].mkv"
                from .anime_auto_post import build_renamed_filename
                await message.reply_text(
                    "✅ Rename Format saved.\n\n"
                    f"Template: `{template}`\n"
                    f"Example: `{build_renamed_filename(sample, template)}`"
                )
            except Exception as exc:
                await message.reply_text(f"❌ Invalid Rename Format: {str(exc)[:400]}")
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

        if command == "/done":
            await _handle_done_command(workflow, message)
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
        if workflow is None:
            workflow = AutomationWorkflow(client, db, config)
        # While a job is waiting for the owner's manual bypass, collect forwarded
        # media arriving in Saved Messages. These are the files the owner downloaded
        # after clicking the Bypass Bot's result link.
        from .telegram_ops import message_has_media
        if getattr(message, "forward_date", None) and message_has_media(message):
            if workflow.add_manual_media(message):
                return
        # Only forwarded posts containing a source URL start a new job.
        if not getattr(message, "forward_date", None) or not extract_urls(message):
            return
        await workflow.process_post(message)


    @app.on_message(filters.text, group=2)
    async def anime_batch_command_handler(client: Client, message: Any) -> None:
        # /batch2 is intentionally scoped to the configured Anime File Channel;
        # the Saved Messages Project 1 command handler remains unchanged.
        configured_channel = db.get_setting("anime_channel")
        if not configured_channel or str(message.chat.id) != str(configured_channel):
            return
        body = (message.text or "").strip()
        if not body.startswith("/"):
            return
        command = body.split(maxsplit=1)[0].split("@", 1)[0].lower()
        if command != "/batch2":
            return
        try:
            response = await anime_auto_poster.start_batch2(int(message.chat.id))
            await message.reply_text(response)
        except Exception:
            log.exception("Could not start Anime Auto-Post Batch 2")
            await message.reply_text("❌ Could not start Batch 2. Check the Anime File Channel configuration and try again.")

    @app.on_message(filters.media, group=2)
    async def anime_file_channel_handler(client: Client, message: Any) -> None:
        # Only media arriving in the configured channel is accepted by Project 2.
        try:
            await anime_auto_poster.handle_channel_message(message)
        except Exception:
            log.exception("Anime Auto-Post channel handler failed")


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
            await app.send_message(
                "me",
                "✅ ANIFLIX Userbot started. Send /settings to configure Project 1 and Project 2.\n"
                "Project 2 starts automatically when 3 anime files arrive in the configured Anime File Channel."
            )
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
