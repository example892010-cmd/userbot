from __future__ import annotations

import asyncio
import logging
import os
import re
import string
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .telegram_ops import message_has_media, resolve_bot, safe_telegram_call

log = logging.getLogger(__name__)

BATCH_SIZE = 3
DEFAULT_RENAME_FORMAT = "{title} S{season} Ep{episode} [{quality}] [{audio}].{extension}"
_ALLOWED_FIELDS = {
    "title", "season", "season_number", "episode", "quality", "audio", "extension", "filename"
}
_LANGUAGE_TAGS = {
    "TAMIL", "TAM", "ENGLISH", "ENG", "JAPANESE", "JAP", "HINDI", "HIN",
    "TELUGU", "TEL", "MALAYALAM", "MAL", "KOREAN", "KOR", "DUAL AUDIO", "MULTI AUDIO",
}
_QUALITY_RE = re.compile(r"(?i)\b(144|240|360|480|540|576|720|900|1080|1440|2160)p\b")
_SEASON_RE = re.compile(r"(?i)\bS\s*(\d{1,2})\b")
_EPISODE_RE = re.compile(r"(?i)\b(?:EP?|EPISODE)\s*[-_. ]?(\d{1,4})\b")
_USERNAME_RE = re.compile(r"@[A-Za-z0-9_]{3,}")


class AnimeAutoPostError(RuntimeError):
    pass


@dataclass(frozen=True)
class FileNameInfo:
    filename: str
    title: str
    season: str
    episode: str
    quality: str
    audio: str
    extension: str

    @property
    def group_key(self) -> tuple[str, str, str]:
        return (" ".join(self.title.casefold().split()), self.season, self.episode)


def get_media_filename(message: Any) -> str:
    for attr in ("document", "video", "audio", "animation"):
        media = getattr(message, attr, None)
        name = getattr(media, "file_name", None) if media else None
        if name:
            return os.path.basename(str(name))
    caption = str(getattr(message, "caption", None) or "").strip()
    if caption:
        # Captions often contain the original filename as the final line.
        candidates = [line.strip() for line in caption.splitlines() if line.strip()]
        for line in reversed(candidates):
            cleaned = line.strip("`\"' ")
            if re.search(r"\.[A-Za-z0-9]{2,5}$", cleaned):
                return os.path.basename(cleaned)
    return f"anime_file_{getattr(message, 'id', 'unknown')}.mkv"


def parse_file_name(filename: str) -> FileNameInfo:
    filename = os.path.basename(str(filename or "anime_file.mkv")).strip()
    stem = Path(filename).stem
    extension = Path(filename).suffix.lstrip(".") or "mkv"
    quality_match = _QUALITY_RE.search(stem)
    season_match = _SEASON_RE.search(stem)
    episode_match = _EPISODE_RE.search(stem)
    quality = quality_match.group(0).lower() if quality_match else ""
    season = season_match.group(1) if season_match else ""
    episode = episode_match.group(1) if episode_match else ""

    audio = ""
    bracket_groups = re.findall(r"\[([^\]]+)\]|\(([^)]+)\)", stem)
    for pair in bracket_groups:
        tag = (pair[0] or pair[1]).strip()
        upper = tag.upper()
        if upper in _LANGUAGE_TAGS or any(lang in upper for lang in _LANGUAGE_TAGS):
            audio = tag
            break
    if not audio:
        # Also recognize common language labels that are not bracketed.
        for language in ("TAMIL", "ENGLISH", "JAPANESE", "HINDI", "TELUGU", "MALAYALAM"):
            if re.search(rf"(?i)\b{language}\b", stem):
                audio = language.title()
                break

    title = _USERNAME_RE.sub(" ", stem)
    title = _QUALITY_RE.sub(" ", title)
    title = _SEASON_RE.sub(" ", title)
    title = _EPISODE_RE.sub(" ", title)
    title = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", title)
    if audio:
        title = re.sub(rf"(?i)\b{re.escape(audio)}\b", " ", title)
    title = re.sub(r"[_]+", " ", title)
    title = re.sub(r"\s+", " ", title).strip(" .-_[]()")
    if not title:
        title = Path(filename).stem or "Anime"
    return FileNameInfo(filename, title, season, episode, quality, audio, extension)


def validate_rename_format(template: str) -> str:
    template = str(template or "").strip()
    if not template:
        raise ValueError("Rename format cannot be empty.")
    fields: set[str] = set()
    try:
        for _, field_name, format_spec, conversion in string.Formatter().parse(template):
            if field_name is None:
                continue
            if field_name not in _ALLOWED_FIELDS:
                raise ValueError(f"Unknown rename placeholder {{{field_name}}}.")
            if format_spec or conversion:
                raise ValueError("Rename placeholders do not support format modifiers.")
            fields.add(field_name)
    except ValueError:
        raise
    if not (fields & {"title", "filename"}):
        raise ValueError("Rename format must include {title} or {filename}.")
    return template


def build_renamed_filename(filename: str, template: str) -> str:
    info = parse_file_name(filename)
    template = validate_rename_format(template)
    values = {
        "title": info.title,
        "season": info.season,
        "season_number": info.season,
        "episode": info.episode,
        "quality": info.quality,
        "audio": info.audio,
        "extension": info.extension,
        "filename": info.filename,
    }
    result = template.format_map(values)
    result = re.sub(r"\s+", " ", result).strip(" .")
    result = re.sub(r'[\\/:*?"<>|]', "_", result)
    if not result:
        raise ValueError("Rename format produced an empty filename.")
    # A literal template may already include the extension; otherwise append it.
    if not Path(result).suffix:
        result = f"{result}.{info.extension}"
    return result


def _bot_sender_id(message: Any) -> int | None:
    sender = getattr(message, "from_user", None)
    if sender is not None:
        try:
            return int(sender.id)
        except (TypeError, ValueError):
            return None
    sender_chat = getattr(message, "sender_chat", None)
    if sender_chat is not None:
        try:
            return int(sender_chat.id)
        except (TypeError, ValueError):
            return None
    return None


def _message_text(message: Any) -> str:
    return str(getattr(message, "text", None) or getattr(message, "caption", None) or "")


def _is_rename_prompt(message: Any) -> bool:
    if _document_button_position(message) is not None:
        return True
    text = _message_text(message).casefold()
    return any(term in text for term in ("file name", "filename", "new name", "rename", "what should"))


def _document_button_position(message: Any) -> tuple[int, int] | None:
    markup = getattr(message, "reply_markup", None)
    keyboard = getattr(markup, "inline_keyboard", None) if markup else None
    if not keyboard and markup:
        keyboard = getattr(markup, "keyboard", None)
    if not keyboard:
        return None
    for row_index, row in enumerate(keyboard):
        for col_index, button in enumerate(row):
            label = str(getattr(button, "text", "")).strip().casefold()
            if "document" in label and "video" not in label:
                # Pyrogram Message.click expects (row, column), not (column, row).
                return row_index, col_index
    return None


def _is_rename_bot_forward(message: Any, rename_bot_id: int | None) -> bool:
    if not rename_bot_id:
        return False
    forward_user = getattr(message, "forward_from", None)
    if forward_user is not None and getattr(forward_user, "id", None) == rename_bot_id:
        return True
    origin = getattr(message, "forward_origin", None)
    origin_user = getattr(origin, "sender_user", None) if origin else None
    if origin_user is not None and getattr(origin_user, "id", None) == rename_bot_id:
        return True
    return False


class AnimeAutoPoster:
    """Three-file channel trigger that renames via a bot, then forwards documents to a channel."""

    def __init__(self, client: Any, db: Any, config: Any) -> None:
        self.client = client
        self.db = db
        self.config = config
        self._pending: list[Any] = []
        self._pending_lock = asyncio.Lock()
        self._run_lock = asyncio.Lock()
        self._ignored_output_ids: set[int] = set()
        self._forwarding_outputs = False
        self._tasks: set[asyncio.Task[Any]] = set()

    async def handle_channel_message(self, message: Any) -> None:
        channel_setting = self.db.get_setting("anime_channel")
        if not channel_setting or str(getattr(message.chat, "id", "")) != str(channel_setting):
            return
        if not self._is_supported_file(message) or self._forwarding_outputs:
            return
        if int(message.id) in self._ignored_output_ids:
            self._ignored_output_ids.discard(int(message.id))
            return

        rename_id = self.db.get_setting("rename_bot_id")
        if rename_id and _is_rename_bot_forward(message, int(rename_id)):
            return

        batch: list[Any] | None = None
        async with self._pending_lock:
            if any(int(item.id) == int(message.id) for item in self._pending):
                return
            self._pending.append(message)
            self._pending.sort(key=lambda item: int(item.id))
            count = len(self._pending)
            if count == BATCH_SIZE:
                batch = self._pending[:BATCH_SIZE]
                self._pending = self._pending[BATCH_SIZE:]

        if batch:
            try:
                await self.client.send_message(
                    "me", "✅ Anime Auto-Post: received 3/3 files. Starting the rename process..."
                )
            except Exception:
                log.exception("Could not send Anime Auto-Post start notice")
            task = asyncio.create_task(self._run_batch_safely(batch))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        else:
            try:
                await self.client.send_message(
                    "me", f"📥 Anime Auto-Post: received {count}/3 files in the configured channel."
                )
            except Exception:
                log.exception("Could not send Anime Auto-Post collection notice")

    @staticmethod
    def _is_supported_file(message: Any) -> bool:
        return bool(getattr(message, "document", None) or getattr(message, "video", None))

    async def _run_batch_safely(self, files: list[Any]) -> None:
        async with self._run_lock:
            try:
                await self._process_batch(files)
            except Exception as exc:
                log.exception("Anime Auto-Post batch failed")
                try:
                    await self.client.send_message("me", f"❌ Anime Auto-Post failed: {str(exc)[:700]}")
                except Exception:
                    log.exception("Could not send Anime Auto-Post failure notice")

    async def _process_batch(self, files: list[Any]) -> None:
        anime_channel_raw = self.db.get_setting("anime_channel")
        rename_bot_name = self.db.get_setting("rename_bot")
        if not anime_channel_raw:
            raise AnimeAutoPostError("Set Anime File Channel first using /setanimechannel.")
        if not rename_bot_name:
            raise AnimeAutoPostError("Set Rename Bot first using /setrenamebot.")
        try:
            anime_channel_id = int(anime_channel_raw)
        except (TypeError, ValueError) as exc:
            raise AnimeAutoPostError("Anime File Channel setting is invalid. Set it again with /setanimechannel.") from exc

        rename_format = self.db.get_setting("rename_format") or DEFAULT_RENAME_FORMAT
        if len(files) != BATCH_SIZE:
            raise AnimeAutoPostError(f"Anime Auto-Post requires exactly {BATCH_SIZE} files; received {len(files)}.")
        rename_bot = await resolve_bot(self.client, rename_bot_name)
        info = [parse_file_name(get_media_filename(message)) for message in files]
        group_keys = {item.group_key for item in info}
        if len(group_keys) != 1:
            names = "\n".join(f"• {item.filename}" for item in info)
            raise AnimeAutoPostError(
                "The 3 files do not appear to belong to the same anime episode. Nothing was sent to File Store.\n" + names
            )
        qualities = [item.quality for item in info]
        if all(qualities) and len(set(qualities)) != BATCH_SIZE:
            raise AnimeAutoPostError(
                "The 3 files must have different quality labels (for example 480p, 720p and 1080p). "
                "Nothing was sent to the Rename Bot or File Store."
            )

        total = len(files)
        new_filenames = [
            build_renamed_filename(get_media_filename(source_message), rename_format)
            for source_message in files
        ]
        await self.client.send_message(
            "me",
            "📨 Sending all 3 files to Rename Bot together. I will wait as long as it takes for each renamed file; there is no reply expiry."
        )
        renamed_messages = await self._rename_all_files_together(
            files, anime_channel_id, int(rename_bot.id), new_filenames
        )

        await self.client.send_message(
            "me", "✅ Rename complete: all 3 renamed files returned.\nStarting File Store batch..."
        )
        # Initialize File Store's channel batch before forwarding any renamed file.
        await safe_telegram_call(lambda: self.client.send_message(anime_channel_id, "/getlinkauto"))
        await asyncio.sleep(0.6)

        self._forwarding_outputs = True
        try:
            for index, renamed_message in enumerate(renamed_messages, start=1):
                forwarded = await safe_telegram_call(lambda: self.client.forward_messages(
                    chat_id=anime_channel_id,
                    from_chat_id=int(rename_bot.id),
                    message_ids=[int(renamed_message.id)],
                ))
                if isinstance(forwarded, list):
                    forwarded = forwarded[0] if forwarded else None
                if not forwarded:
                    raise AnimeAutoPostError(f"Could not forward renamed file {index}/{total} to Anime File Channel.")
                self._ignored_output_ids.add(int(forwarded.id))
                await self.client.send_message("me", f"📤 File Store channel: forwarded renamed Document {index}/{total}.")
                await asyncio.sleep(0.15)
        finally:
            self._forwarding_outputs = False

        await self.client.send_message(
            "me", "🎉 Anime Auto-Post complete! All 3 renamed Documents were forwarded to the configured Anime File Channel after /getlinkauto."
        )

    async def _rename_all_files_together(
        self,
        source_messages: list[Any],
        source_channel_id: int,
        rename_bot_id: int,
        new_filenames: list[str],
    ) -> list[Any]:
        """Submit the complete 3-file set in one Telegram forward operation.

        Rename Bot may take an arbitrary amount of time. Every wait is deliberately
        unbounded; a slow rename must never expire and be reported as a missing file.
        Its per-file filename prompts are handled in order after the bulk submission.
        """
        cursor = await self._latest_message_id(rename_bot_id)
        await safe_telegram_call(lambda: self.client.forward_messages(
            chat_id=rename_bot_id,
            from_chat_id=source_channel_id,
            message_ids=[int(item.id) for item in source_messages],
        ))

        renamed: list[Any] = []
        handled_ids: set[int] = set()
        for index, new_filename in enumerate(new_filenames, start=1):
            await self.client.send_message(
                "me", f"⏳ Rename Bot: waiting for file {index}/3.\n`{new_filename}`"
            )
            # Some Rename Bots return a prepared/intermediate file first. Forward
            # that bot message back to itself to trigger the actual filename prompt.
            first_step = await self._wait_for_bot_message(
                rename_bot_id, cursor,
                lambda message: message_has_media(message) or _is_rename_prompt(message),
                timeout_seconds=None,
                exclude_ids=handled_ids,
            )
            if first_step is None:
                raise AnimeAutoPostError("Rename Bot wait ended unexpectedly.")

            handled_ids.add(int(first_step.id))
            if message_has_media(first_step) and _is_rename_bot_forward(first_step, rename_bot_id):
                await safe_telegram_call(lambda: self.client.forward_messages(
                    chat_id=rename_bot_id,
                    from_chat_id=rename_bot_id,
                    message_ids=[int(first_step.id)],
                ))
                prompt = await self._wait_for_bot_message(
                    rename_bot_id, cursor, _is_rename_prompt, timeout_seconds=None,
                    exclude_ids=handled_ids,
                )
            elif message_has_media(first_step):
                # Many bots send an intermediate media message without a forward
                # origin. Treat it as the handoff file and return it to the bot.
                await safe_telegram_call(lambda: self.client.forward_messages(
                    chat_id=rename_bot_id,
                    from_chat_id=rename_bot_id,
                    message_ids=[int(first_step.id)],
                ))
                prompt = await self._wait_for_bot_message(
                    rename_bot_id, cursor, _is_rename_prompt, timeout_seconds=None,
                    exclude_ids=handled_ids,
                )
            else:
                prompt = first_step

            if not prompt:
                raise AnimeAutoPostError("Rename Bot did not send its filename prompt.")
            handled_ids.add(int(prompt.id))
            await safe_telegram_call(lambda: self.client.send_message(
                rename_bot_id,
                new_filename,
                reply_to_message_id=int(prompt.id),
            ))

            type_message = prompt if _document_button_position(prompt) is not None else await self._wait_for_bot_message(
                rename_bot_id,
                cursor - 1,
                lambda message: _document_button_position(message) is not None,
                timeout_seconds=None,
                watch_message_id=int(prompt.id),
                exclude_ids=handled_ids,
            )
            if type_message is None:
                raise AnimeAutoPostError("Rename Bot did not show its output type buttons.")
            position = _document_button_position(type_message)
            if position is None:
                raise AnimeAutoPostError("Rename Bot did not provide a Document button.")

            # Capture the history cursor before clicking. The bot may respond
            # immediately, so do not take a fresh baseline after the click.
            output_cursor = cursor
            handled_ids.add(int(type_message.id))
            row, col = position
            await safe_telegram_call(lambda: type_message.click(x=row, y=col))
            output = await self._wait_for_bot_message(
                rename_bot_id,
                output_cursor,
                lambda message: message_has_media(message),
                timeout_seconds=None,
                watch_message_id=int(type_message.id),
                exclude_ids=handled_ids,
            )
            if output is None:
                raise AnimeAutoPostError("Rename Bot wait ended before the renamed media arrived.")
            renamed.append(output)
            handled_ids.add(int(output.id))
            await self.client.send_message(
                "me", f"✅ Rename Bot returned file {index}/3. Waiting for the next file..."
            )
        return renamed

    async def _latest_message_id(self, chat_id: int) -> int:
        async for message in self.client.get_chat_history(chat_id, limit=1):
            return int(message.id)
        return 0

    async def _wait_for_bot_message(
        self,
        bot_id: int,
        after_id: int,
        predicate: Any,
        *,
        timeout_seconds: int | None = None,
        watch_message_id: int | None = None,
        exclude_ids: set[int] | None = None,
    ) -> Any | None:
        # Rename bots can queue work or take several minutes. Do not expire waits.
        while True:
            found: dict[int, Any] = {}
            offset_id = 0
            reached_boundary = False
            while not reached_boundary:
                page: list[Any] = []
                async for message in self.client.get_chat_history(bot_id, limit=100, offset_id=offset_id):
                    message_id = int(message.id)
                    if message_id <= after_id:
                        reached_boundary = True
                        break
                    page.append(message)
                    if (
                        _bot_sender_id(message) == bot_id
                        and not getattr(message, "outgoing", False)
                        and (exclude_ids is None or message_id not in exclude_ids)
                    ):
                        found[message_id] = message
                if reached_boundary or len(page) < 100 or not page:
                    break
                next_offset = min(int(item.id) for item in page)
                if next_offset == offset_id:
                    break
                offset_id = next_offset

            if watch_message_id is not None and watch_message_id not in found:
                try:
                    watched = await self.client.get_messages(bot_id, watch_message_id)
                    if watched and _bot_sender_id(watched) == bot_id and not getattr(watched, "outgoing", False):
                        found[watch_message_id] = watched
                except Exception:
                    log.debug("Could not refresh Rename Bot message %s", watch_message_id, exc_info=True)

            for message in (found[key] for key in sorted(found)):
                if predicate(message):
                    return message
            await asyncio.sleep(0.5)
        return None


def resolve_channel_id(chat: Any) -> int:
    chat_type = str(getattr(chat, "type", "")).lower()
    # Pyrogram ChatType enum string values vary slightly by version; the numeric
    # channel ID itself is reliable, and get_chat() proves this account can access it.
    if "private" in chat_type and not getattr(chat, "username", None):
        raise ValueError("That is a private user chat, not a Telegram channel.")
    if chat_type and not any(kind in chat_type for kind in ("channel", "supergroup", "chat")):
        raise ValueError("Select a Telegram channel or supergroup.")
    return int(chat.id)
