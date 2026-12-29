from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Any
from urllib.parse import urlparse, parse_qs

URL_RE = re.compile(r"(?:https?://|(?:(?:www\.)?(?:t\.me|telegram\.me)/))[^\s<>\]\[()]+", re.IGNORECASE)


@dataclass(frozen=True)
class TelegramTarget:
    kind: str  # bot_start | message | invite | external
    username: str | None = None
    payload: str | None = None
    chat_id: int | None = None
    message_id: int | None = None
    invite_hash: str | None = None
    url: str = ""


def _entity_type_name(entity: Any) -> str:
    value = getattr(entity, "type", "")
    return str(getattr(value, "value", value)).lower()


def extract_urls(message: Any) -> list[str]:
    text = getattr(message, "text", None) or getattr(message, "caption", None) or ""
    entities = getattr(message, "entities", None) or getattr(message, "caption_entities", None) or []
    found: list[str] = []
    for entity in entities:
        if "text_link" in _entity_type_name(entity):
            url = getattr(entity, "url", None)
            if url:
                found.append(str(url))
        elif "url" in _entity_type_name(entity):
            start = int(getattr(entity, "offset", 0))
            length = int(getattr(entity, "length", 0))
            # Telegram entity offsets are UTF-16 code units, not Python indexes.
            encoded = text.encode("utf-16-le")
            raw = encoded[start * 2:(start + length) * 2]
            try:
                found.append(raw.decode("utf-16-le"))
            except UnicodeDecodeError:
                pass
    for candidate in URL_RE.findall(text):
        candidate = candidate.rstrip(".,!?:;\"'")
        if candidate.lower().startswith(("t.me/", "telegram.me/", "www.t.me/", "www.telegram.me/")):
            candidate = "https://" + candidate
        if candidate not in found:
            found.append(candidate)
    markup = getattr(message, "reply_markup", None)
    keyboard = getattr(markup, "inline_keyboard", None) if markup else None
    if keyboard:
        for row in keyboard:
            for button in row:
                button_url = getattr(button, "url", None)
                if button_url and str(button_url) not in found:
                    found.append(str(button_url))
    return found


def parse_telegram_target(url: str) -> TelegramTarget:
    if url.lower().startswith(("t.me/", "telegram.me/", "www.t.me/", "www.telegram.me/")):
        url = "https://" + url
    parsed = urlparse(url)
    host = (parsed.netloc or "").lower().split(":")[0]
    if host not in {"t.me", "telegram.me", "www.t.me", "www.telegram.me"}:
        return TelegramTarget(kind="external", url=url)
    path = [p for p in parsed.path.split("/") if p]
    query = parse_qs(parsed.query)
    if not path:
        return TelegramTarget(kind="external", url=url)
    if path[0].startswith("+"):
        return TelegramTarget(kind="invite", invite_hash=path[0][1:], url=url)
    if path[0] == "joinchat" and len(path) > 1:
        return TelegramTarget(kind="invite", invite_hash=path[1], url=url)
    if path[0] == "c" and len(path) >= 3:
        try:
            return TelegramTarget(kind="message", chat_id=int(f"-100{path[1]}"), message_id=int(path[2]), url=url)
        except ValueError:
            return TelegramTarget(kind="external", url=url)
    if path[0] == "s" and len(path) >= 3:
        try:
            return TelegramTarget(kind="message", username=path[1], message_id=int(path[2]), url=url)
        except ValueError:
            return TelegramTarget(kind="external", url=url)
    username = path[0]
    if len(path) >= 2 and path[1].isdigit():
        return TelegramTarget(kind="message", username=username, message_id=int(path[1]), url=url)
    payload = query.get("start", [None])[0]
    if payload:
        return TelegramTarget(kind="bot_start", username=username, payload=payload, url=url)
    return TelegramTarget(kind="external", username=username, url=url)


def replace_url_in_text(text: str, entities: Iterable[Any] | None, old_url: str, new_url: str):
    """Return updated text and cloned Pyrogram entities without losing formatting."""
    from pyrogram.types import MessageEntity

    entities = list(entities or [])
    cloned = []
    hidden_link_updated = False
    for entity in entities:
        kind = _entity_type_name(entity)
        kwargs = {
            "type": entity.type,
            "offset": int(entity.offset),
            "length": int(entity.length),
        }
        for field in ("url", "user", "language", "custom_emoji_id"):
            value = getattr(entity, field, None)
            if value is not None:
                kwargs[field] = value
        if "text_link" in kind and getattr(entity, "url", None) == old_url and not hidden_link_updated:
            kwargs["url"] = new_url
            hidden_link_updated = True
        cloned.append(MessageEntity(**kwargs))

    if hidden_link_updated:
        return text, cloned

    index = text.find(old_url)
    if index < 0:
        # Some entities normalize URLs (for example, adding a trailing slash).
        for entity in entities:
            if "text_link" in _entity_type_name(entity):
                continue
            start16 = int(entity.offset)
            length16 = int(entity.length)
            raw = text.encode("utf-16-le")[(start16 * 2):((start16 + length16) * 2)]
            try:
                candidate = raw.decode("utf-16-le")
            except UnicodeDecodeError:
                continue
            if candidate:
                index = text.find(candidate)
                if index >= 0:
                    old_url = candidate
                    break
    if index < 0:
        return text, cloned

    updated = text[:index] + new_url + text[index + len(old_url):]
    old_start16 = len(text[:index].encode("utf-16-le")) // 2
    old_len16 = len(old_url.encode("utf-16-le")) // 2
    new_len16 = len(new_url.encode("utf-16-le")) // 2
    delta = new_len16 - old_len16
    adjusted = []
    for entity in cloned:
        start = int(entity.offset)
        end = start + int(entity.length)
        if start >= old_start16 + old_len16:
            entity.offset = start + delta
        elif end > old_start16 + old_len16:
            entity.length = int(entity.length) + delta
        adjusted.append(entity)
    return updated, adjusted
