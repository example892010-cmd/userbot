from __future__ import annotations

import asyncio
import logging
from typing import Any

from .database import Database
from .links import extract_urls, parse_telegram_target, replace_url_in_text
from .telegram_ops import (
    click_generate_button,
    collect_bot_messages,
    find_first_new_url,
    latest_message_id,
    message_has_media,
    resolve_bot,
    send_to_bot_and_wait,
    safe_telegram_call,
)

log = logging.getLogger(__name__)


class WorkflowError(RuntimeError):
    pass


class AutomationWorkflow:
    def __init__(self, client: Any, db: Database, config: Any) -> None:
        self.client = client
        self.db = db
        self.config = config
        self.cancel_event = asyncio.Event()
        self.lock = asyncio.Lock()

    def request_cancel(self) -> None:
        self.cancel_event.set()

    def _check_cancel(self) -> None:
        if self.cancel_event.is_set():
            raise WorkflowError("Processing was cancelled by /cancel")

    def _setting(self, key: str) -> str:
        value = self.db.get_setting(key)
        if not value:
            raise WorkflowError(f"Missing setting: {key}. Use /settings and /set{key} @BotUsername")
        return value

    async def _bot(self, key: str) -> Any:
        return await resolve_bot(self.client, self._setting(key))

    async def process_post(self, original: Any) -> None:
        """Start a job and stop at the manual bypass-link handoff."""
        async with self.lock:
            self.cancel_event.clear()
            pending = self.db.get_waiting_job()
            if pending:
                await self.client.send_message("me", f"⚠️ Job #{pending['id']} is still waiting for files. Finish forwarding that batch before starting another post.")
                return
            urls = extract_urls(original)
            if not urls:
                await self.client.send_message("me", "I couldn't find a download URL in that post.")
                return
            old_url = urls[0]
            job_id, created = self.db.create_job(int(original.chat.id), int(original.id), old_url)
            if not created:
                job = self.db.get_job(job_id)
                status = job.get("status", "unknown") if job else "unknown"
                await self.client.send_message("me", f"This post was already processed (job #{job_id}, status: {status}).")
                return
            try:
                self.db.update_job(job_id, step="bypass")
                await self.client.send_message("me", f"⏳ Job #{job_id}: sending the source link to your Bypass Bot...")
                bypass_bot = await self._bot("bypass")
                bypass_messages = await send_to_bot_and_wait(
                    self.client, bypass_bot, old_url,
                    idle_seconds=self.config.bot_idle_seconds,
                    max_wait_seconds=self.config.bot_reply_timeout,
                    stop_on_url=True,
                    stop_after_media_idle=True,
                )
                self._check_cancel()
                bypass_url = find_first_new_url(bypass_messages, excluded={old_url})
                direct_media = [m for m in bypass_messages if message_has_media(m)]
                if direct_media and not bypass_url:
                    # Keep the same manual handoff when a bypass bot returns media
                    # directly: the owner forwards those files to Saved Messages.
                    files_after_id = await latest_message_id(self.client, int(original.chat.id))
                    self.db.update_job(job_id, status="running", step="waiting_files", data={
                        "original_chat_id": int(original.chat.id),
                        "original_message_id": int(original.id),
                        "files_after_id": files_after_id,
                    })
                    await self.client.send_message("me", f"📥 Job #{job_id}: the Bypass Bot returned files directly. Forward all of them to Saved Messages in the correct order.")
                    return
                if not bypass_url:
                    summary = "\n".join((getattr(m, "text", None) or getattr(m, "caption", None) or "[media/message]")[:300] for m in bypass_messages[-4:])
                    raise WorkflowError("The Bypass Bot did not return a link.\n" + (summary or "No response received."))

                # Send the bypassed link to Saved Messages for the owner to tap manually.
                files_after_id = await latest_message_id(self.client, int(original.chat.id))
                await self.client.send_message(
                    "me",
                    f"🔗 Job #{job_id}: bypass link is ready. Tap this link, get the files, then forward all files to Saved Messages in the correct order.\n\n{bypass_url}",
                    disable_web_page_preview=True,
                )
                files_after_id = await latest_message_id(self.client, int(original.chat.id))
                self.db.update_job(job_id, status="running", step="waiting_files", data={
                    "original_chat_id": int(original.chat.id),
                    "original_message_id": int(original.id),
                    "files_after_id": files_after_id,
                    "bypass_url": bypass_url,
                })
                await self.client.send_message("me", f"📥 Job #{job_id}: waiting for you to forward the downloaded files here.")
            except Exception as exc:
                log.exception("Job %s failed during bypass", job_id)
                self.db.update_job(job_id, status="failed", error=str(exc))
                await safe_telegram_call(lambda: self.client.send_message("me", f"❌ Job #{job_id} failed: {str(exc)[:1200]}"))
            finally:
                self.cancel_event.clear()

    async def process_saved_files(self, job_id: int, direct_media: list[Any] | None = None) -> None:
        """Store the files forwarded by the owner, generate and shorten the link."""
        async with self.lock:
            self.cancel_event.clear()
            try:
                job = self.db.get_job(job_id)
                if not job:
                    raise WorkflowError(f"Job #{job_id} was not found in SQLite.")
                rows = sorted(self.db.get_job_files(job_id), key=lambda row: int(row["source_message_id"]))
                if direct_media:
                    source_chat_id = int(direct_media[0].chat.id)
                    source_messages = sorted(direct_media, key=lambda m: int(m.id))
                else:
                    if not rows:
                        raise WorkflowError("No forwarded files were detected in Saved Messages.")
                    source_chat_id = int(rows[0]["source_chat_id"])
                    source_messages = []
                    for row in rows:
                        msg = await self.client.get_messages(source_chat_id, int(row["source_message_id"]))
                        if msg and message_has_media(msg):
                            source_messages.append(msg)
                source_messages = sorted({int(m.id): m for m in source_messages if message_has_media(m)}.values(), key=lambda m: int(m.id))
                if not source_messages:
                    raise WorkflowError("No media files were found in the forwarded Saved Messages batch.")
                if len(source_messages) > self.config.max_files_per_job:
                    raise WorkflowError(f"Found {len(source_messages)} files; configured safety limit is {self.config.max_files_per_job}.")

                self.db.update_job(job_id, step="forward", data={**job.get("data", {}), "source_chat_id": source_chat_id, "file_count": len(source_messages)})
                file_store = await self._bot("filestore")
                baseline = await latest_message_id(self.client, int(file_store.id))
                # The pictured File Store flow starts its upload session with /getlink.
                await safe_telegram_call(lambda: self.client.send_message(int(file_store.id), "/getlink"))
                await asyncio.sleep(2)
                await self.client.send_message("me", f"📦 Job #{job_id}: forwarding {len(source_messages)} files in original order to @{file_store.username}...")
                for media_message in source_messages:
                    self._check_cancel()
                    self.db.add_job_file(job_id, source_chat_id, int(media_message.id))
                for row in self.db.get_job_files(job_id):
                    self._check_cancel()
                    if row["status"] == "sent":
                        continue
                    forwarded = await safe_telegram_call(lambda: self.client.forward_messages(
                        chat_id=int(file_store.id),
                        from_chat_id=int(row["source_chat_id"]),
                        message_ids=[int(row["source_message_id"])],
                    ))
                    if isinstance(forwarded, list):
                        forwarded = forwarded[0] if forwarded else None
                    if not forwarded:
                        raise WorkflowError(f"Forwarding failed for source message {row['source_message_id']}.")
                    self.db.mark_file_forwarded(int(row["id"]), int(forwarded.id))
                    await asyncio.sleep(0.25)

                self._check_cancel()
                self.db.update_job(job_id, step="generate")
                store_replies = await collect_bot_messages(
                    self.client, int(file_store.id), int(file_store.id), baseline,
                    idle_seconds=self.config.bot_idle_seconds,
                    max_wait_seconds=self.config.bot_reply_timeout,
                    stop_on_url=True,
                    stop_on_generate_button=True,
                )
                generated_url = find_first_new_url(store_replies)
                if not generated_url:
                    clicked_message = await click_generate_button(store_replies)
                    if clicked_message:
                        # The bot may edit the same inline-button message after the
                        # callback. Poll that exact message before waiting for new IDs.
                        for _ in range(8):
                            try:
                                refreshed = await self.client.get_messages(int(file_store.id), int(clicked_message.id))
                                generated_url = find_first_new_url([refreshed]) if refreshed else None
                            except Exception:
                                generated_url = None
                            if generated_url:
                                break
                            await asyncio.sleep(1)
                        latest = max((int(m.id) for m in store_replies), default=baseline)
                        click_replies = await collect_bot_messages(
                            self.client, int(file_store.id), int(file_store.id), latest,
                            idle_seconds=self.config.bot_idle_seconds,
                            max_wait_seconds=self.config.bot_reply_timeout,
                            stop_on_url=True,
                        )
                        generated_url = generated_url or find_first_new_url(click_replies)
                if not generated_url:
                    raise WorkflowError("File Store did not return a link after its GENERATE LINK button was clicked. Check that the button appears after all files are forwarded.")

                self.db.update_job(job_id, step="shorten", data={**job.get("data", {}), "source_chat_id": source_chat_id, "file_count": len(source_messages), "generated_url": generated_url})
                shortener = await self._bot("shortener")
                shortener_replies = await send_to_bot_and_wait(
                    self.client, shortener, generated_url,
                    idle_seconds=self.config.bot_idle_seconds,
                    max_wait_seconds=self.config.bot_reply_timeout,
                    stop_on_url=True,
                )
                shortened_url = find_first_new_url(shortener_replies, excluded={generated_url})
                if not shortened_url:
                    raise WorkflowError("The URL Shortener bot did not return a new URL.")

                original = await self.client.get_messages(int(job["source_chat_id"]), int(job["source_message_id"]))
                if not original:
                    raise WorkflowError("Could not retrieve the original Saved Messages post to update it.")
                self.db.update_job(job_id, step="edit", new_url=shortened_url)
                await self._replace_original_post(original, job["old_url"], shortened_url)
                self.db.update_job(job_id, status="completed", step="done", new_url=shortened_url)
                await safe_telegram_call(lambda: self.client.send_message(
                    "me", f"✅ Job #{job_id} completed.\nFiles: {len(source_messages)}\nNew link: {shortened_url}",
                    disable_web_page_preview=True,
                ))
            except Exception as exc:
                log.exception("Job %s failed while storing forwarded files", job_id)
                self.db.update_job(job_id, status="failed", error=str(exc))
                await safe_telegram_call(lambda: self.client.send_message("me", f"❌ Job #{job_id} failed:\n{str(exc)[:1500]}"))
            finally:
                self.cancel_event.clear()

    async def _collect_from_bypass_result(self, url: str) -> tuple[list[Any], int]:
        target = parse_telegram_target(url)
        if target.kind == "bot_start" and target.username and target.payload:
            bot = await self.client.get_users(target.username)
            if not getattr(bot, "is_bot", False):
                raise WorkflowError(f"The bypass result points to @{target.username}, which is not a bot.")
            baseline = await latest_message_id(self.client, int(bot.id))
            await self.client.send_message(int(bot.id), f"/start {target.payload}")
            replies = await collect_bot_messages(
                self.client, int(bot.id), int(bot.id), baseline,
                idle_seconds=self.config.source_idle_seconds,
                max_wait_seconds=self.config.source_max_wait_seconds,
                stop_after_media_idle=True,
            )
            return [m for m in replies if message_has_media(m)], int(bot.id)
        if target.kind == "message":
            chat_id: int | str = target.chat_id if target.chat_id is not None else str(target.username)
            try:
                msg = await self.client.get_messages(chat_id, target.message_id)
                if isinstance(msg, list):
                    msg = msg[0] if msg else None
                if not msg or getattr(msg, "empty", False):
                    raise WorkflowError("The Telegram post link could not be opened. Check that your account can access that channel/post.")
                try:
                    group = await self.client.get_media_group(chat_id, int(msg.id))
                    if group:
                        return [m for m in group if message_has_media(m)], int(msg.chat.id)
                except Exception:
                    pass
                return ([msg] if message_has_media(msg) else []), int(msg.chat.id)
            except WorkflowError:
                raise
            except Exception as exc:
                raise WorkflowError(f"Could not retrieve the Telegram message link: {exc}") from exc
        if target.kind == "invite":
            raise WorkflowError("The bypass bot returned a Telegram invite link, not a file/message link. Invite links alone do not identify which files to save.")
        raise WorkflowError("The bypass bot returned a non-Telegram or unsupported link. This version can collect media from Telegram bot start links and Telegram message links; it does not scrape arbitrary websites or third-party download pages.")

    async def _replace_original_post(self, original: Any, old_url: str, new_url: str) -> None:
        is_caption = bool(getattr(original, "caption", None) is not None)
        text = original.caption if is_caption else (original.text or "")
        entities = original.caption_entities if is_caption else original.entities
        new_text, new_entities = replace_url_in_text(text, entities, old_url, new_url)
        if new_text == text and all(getattr(e, "url", None) != new_url for e in new_entities):
            raise WorkflowError("Could not locate the original URL in the post's text or embedded-link entities. Original post was not changed.")

        # A forwarded post isn't editable in-place by the recipient. Rebuild it in Saved Messages.
        is_own_non_forwarded = bool(
            getattr(original, "from_user", None)
            and getattr(original.from_user, "is_self", False)
            and not getattr(original, "forward_date", None)
        )
        if is_own_non_forwarded:
            if is_caption:
                await original.edit_caption(caption=new_text, caption_entities=new_entities, parse_mode=None)
            else:
                await original.edit_text(text=new_text, entities=new_entities, parse_mode=None, disable_web_page_preview=True)
            return

        chat_id = int(original.chat.id)
        if is_caption:
            replacement = await safe_telegram_call(lambda: self.client.copy_message(
                chat_id=chat_id,
                from_chat_id=chat_id,
                message_id=int(original.id),
                caption=new_text,
                caption_entities=new_entities,
                parse_mode=None,
            ))
        else:
            replacement = await safe_telegram_call(lambda: self.client.send_message(
                chat_id=chat_id,
                text=new_text,
                entities=new_entities,
                parse_mode=None,
                disable_web_page_preview=True,
            ))
        if not replacement:
            raise WorkflowError("Could not create the updated replacement post; the original was kept.")
        # Delete only after replacement was successfully sent.
        await self.client.delete_messages(chat_id, int(original.id))
