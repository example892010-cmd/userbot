from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from .links import extract_urls

log = logging.getLogger(__name__)


def message_has_media(message: Any) -> bool:
    return any(
        getattr(message, attr, None) is not None
        for attr in ("photo", "video", "document", "audio", "animation", "voice", "video_note")
    )


async def safe_telegram_call(operation: Any, *, max_retries: int = 5) -> Any:
    """Retry Telegram FloodWait responses without bypassing server-enforced limits."""
    attempts = 0
    while True:
        try:
            return await operation()
        except Exception as exc:
            wait_seconds = getattr(exc, "value", None)
            if wait_seconds is None or attempts >= max_retries:
                raise
            try:
                wait_seconds = max(1, int(wait_seconds))
            except (TypeError, ValueError):
                raise
            attempts += 1
            log.warning("Telegram FloodWait: sleeping %s seconds (retry %s/%s)", wait_seconds, attempts, max_retries)
            await asyncio.sleep(wait_seconds + 1)


async def latest_message_id(client: Any, chat_id: int) -> int:
    async for message in client.get_chat_history(chat_id, limit=1):
        return int(message.id)
    return 0


def _message_signature(message: Any) -> tuple[str, str, bool]:
    text = str(getattr(message, "text", None) or getattr(message, "caption", None) or "")
    return (text, repr(getattr(message, "reply_markup", None)), message_has_media(message))


async def collect_bot_messages(
    client: Any,
    chat_id: int,
    bot_user_id: int,
    after_id: int,
    *,
    idle_seconds: int,
    max_wait_seconds: int,
    stop_on_url: bool = False,
    stop_after_media_idle: bool = False,
    stop_on_generate_button: bool = False,
    exclude_urls: set[str] | None = None,
) -> list[Any]:
    """Poll new bot messages, paging history so large file batches aren't truncated."""
    exclude_urls = exclude_urls or set()
    started = time.monotonic()
    last_new = started
    found: dict[int, Any] = {}
    while time.monotonic() - started < max_wait_seconds:
        previous_state = {mid: _message_signature(msg) for mid, msg in found.items()}
        offset_id = 0
        reached_boundary = False
        try:
            while not reached_boundary:
                page: list[Any] = []
                async for message in client.get_chat_history(chat_id, limit=100, offset_id=offset_id):
                    message_id = int(message.id)
                    if message_id <= after_id:
                        reached_boundary = True
                        break
                    page.append(message)
                    sender = getattr(message, "from_user", None)
                    if sender and int(sender.id) == int(bot_user_id) and not getattr(message, "outgoing", False):
                        found[message_id] = message
                if reached_boundary or len(page) < 100 or not page:
                    break
                next_offset = min(int(m.id) for m in page)
                if next_offset == offset_id:
                    break
                offset_id = next_offset
        except Exception:
            log.exception("Could not read chat history for %s", chat_id)
        now = time.monotonic()
        current_state = {mid: _message_signature(msg) for mid, msg in found.items()}
        if current_state != previous_state:
            last_new = now
        if found:
            ordered = [found[k] for k in sorted(found)]
            has_url = any(url not in exclude_urls for m in ordered for url in extract_urls(m))
            has_media = any(message_has_media(m) for m in ordered)
            has_generate = any(_has_generate_link_button(m) for m in ordered)
            # A URL is the completion signal for the shortener; do not wait for
            # an additional idle window after the bot has returned it.
            if stop_on_url and has_url:
                break
            if stop_after_media_idle and has_media and now - last_new >= idle_seconds:
                break
            # Click as soon as the Generate Link button is visible.
            if stop_on_generate_button and has_generate:
                break
            if not (stop_on_url or stop_after_media_idle or stop_on_generate_button) and now - last_new >= idle_seconds:
                break
        await asyncio.sleep(1)
    return [found[k] for k in sorted(found)]


async def resolve_bot(client: Any, username: str) -> Any:
    normalized = username.strip()
    if normalized.startswith("https://t.me/"):
        normalized = normalized.rstrip("/").split("/")[-1]
    normalized = normalized.lstrip("@").split("/")[0]
    if not normalized or not normalized.replace("_", "a").isalnum():
        raise ValueError("Enter a Telegram bot username such as @ExampleBot")
    user = await client.get_users(normalized)
    if not getattr(user, "is_bot", False):
        raise ValueError(f"@{normalized} is not a bot account")
    return user


async def send_to_bot_and_wait(
    client: Any,
    bot: Any,
    text: str,
    *,
    idle_seconds: int,
    max_wait_seconds: int,
    stop_on_url: bool = False,
    stop_after_media_idle: bool = False,
    stop_on_generate_button: bool = False,
) -> list[Any]:
    baseline = await latest_message_id(client, int(bot.id))
    await safe_telegram_call(lambda: client.send_message(int(bot.id), text))
    return await collect_bot_messages(
        client, int(bot.id), int(bot.id), baseline,
        idle_seconds=idle_seconds,
        max_wait_seconds=max_wait_seconds,
        stop_on_url=stop_on_url,
        stop_after_media_idle=stop_after_media_idle,
        stop_on_generate_button=stop_on_generate_button,
        exclude_urls={text} if text.startswith(("http://", "https://")) else set(),
    )


def _has_generate_link_button(message: Any) -> bool:
    markup = getattr(message, "reply_markup", None)
    keyboard = getattr(markup, "inline_keyboard", None) if markup else None
    if not keyboard:
        return False
    for row in keyboard:
        for button in row:
            label = str(getattr(button, "text", "")).strip().lower()
            if "generate" in label and "link" in label and not any(x in label for x in ("cancel", "pause")):
                return True
    return False


async def click_generate_button(messages: list[Any]) -> Any | None:
    """Click the first inline button whose label clearly means Generate Link."""
    for message in reversed(messages):
        markup = getattr(message, "reply_markup", None)
        keyboard = getattr(markup, "inline_keyboard", None) if markup else None
        if not keyboard:
            continue
        for row_index, row in enumerate(keyboard):
            for col_index, button in enumerate(row):
                label = str(getattr(button, "text", "")).strip().lower()
                if "generate" in label and "link" in label and not any(x in label for x in ("cancel", "pause")):
                    await safe_telegram_call(lambda: message.click(x=col_index, y=row_index))
                    return message
    return None


def find_first_new_url(messages: list[Any], excluded: set[str] | None = None) -> str | None:
    excluded = excluded or set()
    for message in messages:
        for url in extract_urls(message):
            if url not in excluded:
                return url
    return None


def find_generated_shareable_url(messages: list[Any], excluded: set[str] | None = None) -> str | None:
    """Prefer the File Store's explicit Shareable Link / batch start URL."""
    import re

    excluded = excluded or set()
    ordered = list(messages)
    # Prefer URLs explicitly labelled as the generated shareable link.
    for message in ordered:
        body = str(getattr(message, "text", None) or getattr(message, "caption", None) or "")
        match = re.search(r"shareable\s+link\s*:\s*(https?://\S+)", body, re.IGNORECASE)
        if match:
            candidate = match.group(1).rstrip(".,!?:;\"')]")
            if candidate not in excluded:
                return candidate
    # Batch links are the expected File Store output; avoid unrelated URLs/buttons.
    for message in ordered:
        for candidate in extract_urls(message):
            if candidate in excluded:
                continue
            if re.search(r"(?:[?&]start=|/start(?:%3D|=))batch_", candidate, re.IGNORECASE):
                return candidate
    return find_first_new_url(ordered, excluded=excluded)
