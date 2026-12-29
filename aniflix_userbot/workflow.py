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
    find_generated_shareable_url,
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
        self.manual_file_queue: asyncio.Queue[Any] | None = None
        self.manual_files_finished = False

    def finish_manual_files(self) -> bool:
        """Stop collecting forwarded files when the owner sends /done."""
        if self.manual_file_queue is None or self.manual_files_finished:
            return False
        self.manual_files_finished = True
        self.manual_file_queue.put_nowait(None)
        return True

    def add_manual_media(self, message: Any) -> bool:
        """Queue a media message the owner manually forwarded to Saved Messages."""
        if self.manual_file_queue is None or not message_has_media(message):
            return False
        self.manual_file_queue.put_nowait(message)
        return True

    async def _wait_for_manual_files(self) -> list[Any]:
        """Wait until the owner sends /done; there is deliberately no time limit."""
        queue = self.manual_file_queue
        if queue is None:
            raise WorkflowError("Manual file collection was not initialized.")
        collected: dict[int, Any] = {}
        while True:
            self._check_cancel()
            try:
                message = await asyncio.wait_for(queue.get(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            if message is None:  # /done sentinel
                break
            if message_has_media(message):
                collected[int(message.id)] = message
                if len(collected) > self.config.max_files_per_job:
                    raise WorkflowError(f"Received more than the configured limit of {self.config.max_files_per_job} files.")
        return [collected[mid] for mid in sorted(collected)]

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
        async with self.lock:
            self.cancel_event.clear()
            body = getattr(original, "text", None) or getattr(original, "caption", None) or ""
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
            self.db.update_job(job_id, step="bypass")
            try:
                await self.client.send_message("me", f"⏳ Job #{job_id}: bypassing the source link...")
                bypass_bot = await self._bot("bypass")
                # Manual bypass handoff: only send the source URL. The owner opens the
                # Bypass Bot, clicks its returned link, and forwards the resulting files
                # into Saved Messages. We deliberately do not wait for a bypass reply.
                self.manual_file_queue = asyncio.Queue()
                self.manual_files_finished = False
                await safe_telegram_call(lambda: self.client.send_message(int(bypass_bot.id), old_url))
                await self.client.send_message(
                    "me",
                    f"🔗 Job #{job_id}: source link sent to {self._setting('bypass')}.\n\n"
                    "Open that Bypass Bot chat, click its bypassed link, then forward all downloaded files "
                    "to this Saved Messages chat in the correct order.\n"
                    "Forward every downloaded file here in the correct order. "
                    "When you have finished forwarding all files, send /done to start the upload."
                )
                source_messages = await self._wait_for_manual_files()
                self._check_cancel()
                if not source_messages:
                    raise WorkflowError("No forwarded media files were received in Saved Messages.")
                source_chat_id = int(self.client.me.id)
                if len(source_messages) > self.config.max_files_per_job:
                    raise WorkflowError(f"Found {len(source_messages)} files; configured safety limit is {self.config.max_files_per_job}.")

                self.db.update_job(job_id, step="forward", data={"source_chat_id": source_chat_id, "file_count": len(source_messages)})
                for media_message in source_messages:
                    self._check_cancel()
                    self.db.add_job_file(job_id, source_chat_id, int(media_message.id))
                file_store = await self._bot("filestore")
                baseline = await latest_message_id(self.client, int(file_store.id))
                await safe_telegram_call(lambda: self.client.send_message(int(file_store.id), "/getlink"))
                await asyncio.sleep(0.4)  # Briefly allow /getlink mode to initialize.
                total_files = len(source_messages)
                progress_message = await self.client.send_message(
                    "me", self._progress_text(job_id, "File Store", 0, total_files, "Starting upload..."),
                    disable_web_page_preview=True,
                )
                for file_index, row in enumerate(self.db.get_job_files(job_id), start=1):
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
                    await self._update_progress(
                        progress_message, job_id, "File Store", file_index, total_files,
                        f"Stored file {file_index}/{total_files}",
                    )
                    await asyncio.sleep(0.15)

                self._check_cancel()
                self.db.update_job(job_id, step="generate")
                await self._update_progress(
                    progress_message, job_id, "File Store", total_files, total_files,
                    "Files sent. Waiting for Generate Link...",
                )
                store_replies = await collect_bot_messages(
                    self.client, int(file_store.id), int(file_store.id), baseline,
                    idle_seconds=self.config.bot_idle_seconds,
                    max_wait_seconds=self.config.bot_reply_timeout,
                    # Do not stop on an unrelated URL: wait for the batch success response
                    # or the Generate Link button.
                    stop_on_generate_button=True,
                )
                generated_url = find_generated_shareable_url(store_replies)
                if not generated_url:
                    clicked_message = await click_generate_button(store_replies)
                    if clicked_message:
                        # Some File Store bots edit the button message in place; others
                        # send a separate success message. Re-read both forms.
                        try:
                            refreshed = await self.client.get_messages(int(file_store.id), int(clicked_message.id))
                            generated_url = find_generated_shareable_url([refreshed]) if refreshed else None
                        except Exception:
                            generated_url = None
                        latest = max((int(m.id) for m in store_replies), default=baseline)
                        click_replies = await collect_bot_messages(
                            self.client, int(file_store.id), int(file_store.id), latest,
                            idle_seconds=self.config.bot_idle_seconds,
                            max_wait_seconds=self.config.bot_reply_timeout,
                        )
                        generated_url = generated_url or find_generated_shareable_url(click_replies)
                if not generated_url:
                    # Final history sweep catches a delayed or edited success message.
                    final_replies = await collect_bot_messages(
                        self.client, int(file_store.id), int(file_store.id), baseline,
                        idle_seconds=self.config.bot_idle_seconds,
                        max_wait_seconds=self.config.bot_reply_timeout,
                    )
                    generated_url = find_generated_shareable_url(final_replies)
                if not generated_url:
                    raise WorkflowError("The File Store bot did not provide a generated batch URL. Check its /getlink response and Generate Link button.")

                self.db.update_job(job_id, step="shorten", data={"source_chat_id": source_chat_id, "file_count": len(source_messages), "generated_url": generated_url})
                await self._update_progress(
                    progress_message, job_id, "File Store", total_files, total_files,
                    "Batch link generated successfully.",
                )
                await self._update_progress(
                    progress_message, job_id, "Shortener", 0, 1,
                    "Sending generated link...",
                )
                shortener = await self._bot("shortener")
                await self._update_progress(
                    progress_message, job_id, "Shortener", 0, 1,
                    f"Waiting for @{shortener.username} to return the shortened link...",
                )
                shortener_replies = await send_to_bot_and_wait(
                    self.client, shortener, generated_url,
                    idle_seconds=self.config.bot_idle_seconds,
                    max_wait_seconds=self.config.bot_reply_timeout,
                    stop_on_url=True,
                )
                shortened_url = find_first_new_url(shortener_replies, excluded={generated_url})
                if not shortened_url:
                    raise WorkflowError("The URL Shortener bot did not return a new URL.")

                self._check_cancel()
                self.db.update_job(job_id, step="edit", new_url=shortened_url)
                await self._update_progress(
                    progress_message, job_id, "Shortener", 1, 1,
                    "Shortened link received. Sending the edited post to Saved Messages...",
                )
                await self._replace_original_post(original, old_url, shortened_url)
                self.db.update_job(job_id, status="completed", step="done", new_url=shortened_url)
                await self._update_progress(
                    progress_message, job_id, "Completed", 1, 1,
                    "Edited post sent to Saved Messages successfully.",
                )
                try:
                    await safe_telegram_call(lambda: self.client.send_message(
                        "me",
                        f"✅ Job #{job_id} completed.\nFiles: {len(source_messages)}\nEdited post sent above.\nNew link: {shortened_url}",
                        disable_web_page_preview=True,
                    ))
                except Exception:
                    log.exception("Job %s completed, but the final notification could not be sent", job_id)
            except Exception as exc:
                log.exception("Job %s failed", job_id)
                self.db.update_job(job_id, status="failed", error=str(exc))
                try:
                    await safe_telegram_call(lambda: self.client.send_message("me", f"❌ Job #{job_id} failed:\n{str(exc)[:1500]}\n\nCheck the original post and File Store chat before retrying."))
                except Exception:
                    log.exception("Could not send failure notification for job %s", job_id)
            finally:
                self.manual_file_queue = None
                self.manual_files_finished = False
                self.cancel_event.clear()

    @staticmethod
    def _progress_text(job_id: int, stage: str, done: int, total: int, detail: str) -> str:
        total = max(1, int(total))
        done = max(0, min(int(done), total))
        filled = int((done / total) * 10)
        bar = "█" * filled + "░" * (10 - filled)
        percent = int((done / total) * 100)
        return f"⏳ Job #{job_id}\n{stage}: [{bar}] {percent}% ({done}/{total})\n{detail}"

    async def _update_progress(self, message: Any, job_id: int, stage: str, done: int, total: int, detail: str) -> None:
        text = self._progress_text(job_id, stage, done, total, detail)
        try:
            await safe_telegram_call(lambda: self.client.edit_message_text(
                "me", int(message.id), text, disable_web_page_preview=True,
            ))
        except Exception:
            # Keep the workflow running even if Telegram refuses a progress edit.
            log.debug("Could not update progress message for job %s", job_id, exc_info=True)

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
            raise WorkflowError("Could not locate the original URL in the post's text or embedded-link entities. No edited post was sent.")

        # Always send a fresh edited copy to Saved Messages as the final result.
        # Keep the source/original message intact so the user can compare it.
        if is_caption or message_has_media(original):
            replacement = await safe_telegram_call(lambda: self.client.copy_message(
                chat_id="me",
                from_chat_id=int(original.chat.id),
                message_id=int(original.id),
                caption=new_text if is_caption else None,
                caption_entities=new_entities if is_caption else None,
                parse_mode=None,
            ))
        else:
            replacement = await safe_telegram_call(lambda: self.client.send_message(
                chat_id="me",
                text=new_text,
                entities=new_entities,
                parse_mode=None,
                disable_web_page_preview=True,
            ))
        if not replacement:
            raise WorkflowError("Could not send the edited post to Saved Messages; the original was kept.")

