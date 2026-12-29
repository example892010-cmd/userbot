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
                bypass_messages = await send_to_bot_and_wait(
                    self.client, bypass_bot, old_url,
                    idle_seconds=self.config.bot_idle_seconds,
                    max_wait_seconds=self.config.bot_reply_timeout,
                    stop_on_url=True,
                    stop_after_media_idle=True,
                )
                self._check_cancel()
                # Prefer the Telegram bot deep link explicitly labelled "Bypassed Link".
                # Bypass replies often contain both "Original Link" and "Bypassed Link";
                # selecting the first unfamiliar URL can choose the wrong one.
                bypass_url = self._find_bypassed_link(bypass_messages, old_url)
                # Some bypass bots deliver media directly instead of returning a URL.
                direct_media = [m for m in bypass_messages if message_has_media(m)]
                if direct_media:
                    source_messages = direct_media
                    source_chat_id = int(bypass_bot.id)
                elif bypass_url:
                    await self.client.send_message("me", f"✅ Bypass result received. Collecting files...")
                    source_messages, source_chat_id = await self._collect_from_bypass_result(bypass_url)
                else:
                    summary = "\n".join((getattr(m, "text", None) or getattr(m, "caption", None) or "[media/message]")[:300] for m in bypass_messages[-4:])
                    raise WorkflowError("The bypass bot did not return a usable Telegram link or files.\n" + (summary or "No response received."))

                source_messages = sorted({int(m.id): m for m in source_messages if message_has_media(m)}.values(), key=lambda m: int(m.id))
                if not source_messages:
                    raise WorkflowError("No media files were found after bypassing the link.")
                if len(source_messages) > self.config.max_files_per_job:
                    raise WorkflowError(f"Found {len(source_messages)} files; configured safety limit is {self.config.max_files_per_job}.")

                self.db.update_job(job_id, step="forward", data={"source_chat_id": source_chat_id, "file_count": len(source_messages)})
                for media_message in source_messages:
                    self._check_cancel()
                    self.db.add_job_file(job_id, source_chat_id, int(media_message.id))
                file_store = await self._bot("filestore")
                baseline = await latest_message_id(self.client, int(file_store.id))
                if self.config.genlink_before_forward:
                    await safe_telegram_call(lambda: self.client.send_message(int(file_store.id), "/genlink"))
                    await asyncio.sleep(2)  # Let the bot enter its receive-files mode.
                await self.client.send_message("me", f"📦 Job #{job_id}: forwarding {len(source_messages)} files in order to @{file_store.username}...")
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
                if not self.config.genlink_before_forward:
                    await asyncio.sleep(2)
                    await safe_telegram_call(lambda: self.client.send_message(int(file_store.id), "/genlink"))
                await asyncio.sleep(2)  # Let the File Store bot finish processing the batch.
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
                        # Some bots edit the button message itself instead of sending a new message.
                        try:
                            refreshed = await self.client.get_messages(int(file_store.id), int(clicked_message.id))
                            generated_url = find_first_new_url([refreshed]) if refreshed else None
                        except Exception:
                            generated_url = None
                        latest = max((int(m.id) for m in store_replies), default=baseline)
                        click_replies = await collect_bot_messages(
                            self.client, int(file_store.id), int(file_store.id), latest,
                            idle_seconds=self.config.bot_idle_seconds,
                            max_wait_seconds=self.config.bot_reply_timeout,
                            stop_on_url=True,
                        )
                        generated_url = generated_url or find_first_new_url(click_replies)
                if not generated_url:
                    raise WorkflowError("The File Store bot did not provide a generated URL, and no Generate Link button was found. Check its /genlink workflow.")

                self.db.update_job(job_id, step="shorten", data={"source_chat_id": source_chat_id, "file_count": len(source_messages), "generated_url": generated_url})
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

                self._check_cancel()
                self.db.update_job(job_id, step="edit", new_url=shortened_url)
                await self._replace_original_post(original, old_url, shortened_url)
                self.db.update_job(job_id, status="completed", step="done", new_url=shortened_url)
                try:
                    await safe_telegram_call(lambda: self.client.send_message(
                        "me",
                        f"✅ Job #{job_id} completed.\nFiles: {len(source_messages)}\nNew link: {shortened_url}",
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
                self.cancel_event.clear()

    @staticmethod
    def _find_bypassed_link(messages: list[Any], original_url: str) -> str | None:
        """Choose the actual Telegram deep link from a bypass bot's result."""
        candidates: list[tuple[bool, str]] = []
        for message in messages:
            body = (getattr(message, "text", None) or getattr(message, "caption", None) or "")
            urls = extract_urls(message)
            labelled_bypass = "bypassed link" in body.lower() or "bypass link" in body.lower()
            for url in urls:
                if url.rstrip("/") == original_url.rstrip("/"):
                    continue
                target = parse_telegram_target(url)
                if target.kind == "bot_start" and target.username and target.payload:
                    candidates.append((labelled_bypass, url))
        # A URL in the explicitly labelled result wins; otherwise any bot start
        # link is preferred over unrelated links in a footer or status text.
        if candidates:
            candidates.sort(key=lambda item: item[0], reverse=True)
            return candidates[0][1]
        return find_first_new_url(messages, excluded={original_url})

    async def _collect_from_bypass_result(self, url: str) -> tuple[list[Any], int]:
        target = parse_telegram_target(url)
        if target.kind == "bot_start" and target.username and target.payload:
            bot = await self.client.get_users(target.username)
            if not getattr(bot, "is_bot", False):
                raise WorkflowError(f"The bypass result points to @{target.username}, which is not a bot.")
            # Opening https://t.me/<bot>?start=<payload> in Telegram is equivalent
            # to sending this /start command from the logged-in account.
            baseline = await latest_message_id(self.client, int(bot.id))
            await safe_telegram_call(
                lambda: self.client.send_message(int(bot.id), f"/start {target.payload}")
            )
            replies = await collect_bot_messages(
                self.client, int(bot.id), int(bot.id), baseline,
                idle_seconds=self.config.source_idle_seconds,
                max_wait_seconds=self.config.source_max_wait_seconds,
                stop_after_media_idle=True,
            )
            media = [m for m in replies if message_has_media(m)]
            if not media:
                raise WorkflowError(
                    f"Opened the bypassed link for @{target.username}, but no files arrived "
                    f"within {self.config.source_max_wait_seconds} seconds. Check whether "
                    "the destination bot requires a button, subscription, or manual confirmation."
                )
            return media, int(bot.id)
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
