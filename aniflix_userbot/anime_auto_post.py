from __future__ import annotations

import asyncio
import logging
import os
import re
import string
import time
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from .telegram_ops import message_has_media, resolve_bot, safe_telegram_call

log = logging.getLogger(__name__)

BATCH_SIZE = 3
DEFAULT_RENAME_FORMAT = "{title} S{season} Ep{episode} [{quality}] [{audio}].{extension}"
_ALLOWED_FIELDS = {
    "title", "season", "season_number", "episode", "quality", "audio", "extension", "filename"
}

# Common filename metadata.  The parser works on a normalized copy of the
# filename so separators such as underscores, dots and dashes do not prevent
# matching (for example Naruto_S19E408_480p.mkv).
_QUALITY_RE = re.compile(
    r"(?i)(?<![A-Z0-9])(144|240|360|480|540|576|720|900|1080|1440|2160)\s*P(?![A-Z0-9])"
)
_4K_RE = re.compile(r"(?i)(?<![A-Z0-9])(?:4K|UHD)(?![A-Z0-9])")
_COMBINED_SEASON_EPISODE_PATTERNS = (
    re.compile(r"(?i)(?<![A-Z0-9])S\s*(\d{1,2})\s*[-_. ]*\s*(?:E|EP|EPISODE)\s*[-_. ]?\s*(\d{1,4})(?!\d)"),
    re.compile(r"(?i)(?<![A-Z0-9])SEASON\s*(\d{1,2})\s*[-_. ]*\s*(?:E|EP|EPISODE)\s*[-_. ]?\s*(\d{1,4})(?!\d)"),
    re.compile(r"(?i)(?<![A-Z0-9])(\d{1,2})\s*X\s*(\d{1,4})(?!\d)"),
)
_SEASON_RE = re.compile(r"(?i)(?<![A-Z0-9])(?:S|SEASON)\s*(\d{1,2})(?!\d)")
_EPISODE_RE = re.compile(r"(?i)(?<![A-Z0-9])(?:EP|EPISODE|E)\s*[-_. ]?\s*(\d{1,4})(?!\d)")
_USERNAME_RE = re.compile(r"@[A-Za-z0-9_]{3,}")

# Language labels are normalized to readable display names for generated
# filenames. Subtitle/release hints are also recognized so they don't leak
# into the detected anime title.
_AUDIO_ALIASES = {
    "TAMIL": ("Tamil", ("tamil", "tam")),
    "ENGLISH": ("English", ("english", "eng")),
    "JAPANESE": ("Japanese", ("japanese", "jap", "jpn")),
    "HINDI": ("Hindi", ("hindi", "hin")),
    "TELUGU": ("Telugu", ("telugu", "tel")),
    "MALAYALAM": ("Malayalam", ("malayalam", "mal")),
    "KOREAN": ("Korean", ("korean", "kor")),
    "CHINESE": ("Chinese", ("chinese", "chi", "chn")),
    "DUAL AUDIO": ("Dual Audio", ("dual audio", "dual-audio", "dualaudio")),
    "MULTI AUDIO": ("Multi Audio", ("multi audio", "multi-audio", "multiaudio")),
    "ESUB": ("ESub", ("esub", "e-sub")),
}
_RELEASE_NOISE = (
    "WEB-DL", "WEBDL", "WEBRIP", "WEB-RIP", "BLURAY", "BLU-RAY", "BDRIP",
    "HDRIP", "DVDRIP", "HEVC", "X264", "H264", "X265", "H265", "10BIT",
    "8BIT", "AAC", "DDP5.1", "DDP", "OPUS", "PROPER", "REPACK",
)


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
        return (_normalize_title_key(self.title), _normalize_number(self.season), _normalize_number(self.episode))


def get_media_filename(message: Any) -> str:
    for attr in ("document", "video", "audio", "animation"):
        media = getattr(message, attr, None)
        name = getattr(media, "file_name", None) if media else None
        if name:
            return os.path.basename(str(name))
    caption = str(getattr(message, "caption", None) or "").strip()
    if caption:
        candidates = [line.strip() for line in caption.splitlines() if line.strip()]
        for line in reversed(candidates):
            cleaned = line.strip("`\"' ")
            if re.search(r"\.[A-Za-z0-9]{2,5}$", cleaned):
                return os.path.basename(cleaned)
    return f"anime_file_{getattr(message, 'id', 'unknown')}.mkv"


def _normalise_filename_text(value: str) -> str:
    value = str(value or "")
    value = value.replace("\u2013", "-").replace("\u2014", "-").replace("\u2212", "-")
    value = value.replace("_", " ")
    # Separate dot-delimited tags, but do not split decimal-like episode data.
    value = re.sub(r"(?<=[A-Za-z0-9])\.(?=[A-Za-z])", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def _normalize_title_key(title: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", str(title or "").casefold()))


def _normalize_number(value: str) -> str:
    try:
        return str(int(value)) if value else ""
    except (TypeError, ValueError):
        return str(value or "")


def _detect_audio(text: str) -> tuple[str, list[str]]:
    folded = text.casefold()
    for _, (display, aliases) in _AUDIO_ALIASES.items():
        for alias in sorted(aliases, key=len, reverse=True):
            if re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", folded):
                return display, [alias]
    return "", []


def parse_file_name(filename: str) -> FileNameInfo:
    """Extract anime metadata from varied uploader filename conventions.

    This is a deterministic, offline parser (no paid AI/API key required). It
    normalizes separators and recognizes several common season/episode forms.
    """
    filename = os.path.basename(str(filename or "anime_file.mkv")).strip()
    original_stem = Path(filename).stem
    extension = Path(filename).suffix.lstrip(".") or "mkv"
    work = _normalise_filename_text(original_stem)
    work = _USERNAME_RE.sub(" ", work)

    season = ""
    episode = ""
    for pattern in _COMBINED_SEASON_EPISODE_PATTERNS:
        match = pattern.search(work)
        if match:
            season, episode = match.group(1), match.group(2)
            work = pattern.sub(" ", work)
            break

    if not season:
        match = _SEASON_RE.search(work)
        if match:
            season = match.group(1)
            work = _SEASON_RE.sub(" ", work)
    if not episode:
        match = _EPISODE_RE.search(work)
        if match:
            episode = match.group(1)
            work = _EPISODE_RE.sub(" ", work)

    quality_match = _QUALITY_RE.search(work)
    quality = quality_match.group(1).lower() + "p" if quality_match else ""
    work = _QUALITY_RE.sub(" ", work)
    four_k_match = _4K_RE.search(work)
    if four_k_match:
        quality = quality or "2160p"
        work = _4K_RE.sub(" ", work)

    audio, audio_aliases = _detect_audio(work)
    if audio_aliases:
        for alias in audio_aliases:
            work = re.sub(
                rf"(?i)(?<![A-Za-z0-9]){re.escape(alias)}(?![A-Za-z0-9])", " ", work
            )
    # Remove compound audio/subtitle labels and common trailing release words.
    work = re.sub(r"(?i)(?<!\w)(?:dual[ -]?audio|multi[ -]?audio)(?!\w)", " ", work)
    work = re.sub(r"(?i)(?<!\w)(?:dubbed|dub|subbed|subtitle|subs)(?!\w)", " ", work)
    for noise in _RELEASE_NOISE:
        work = re.sub(rf"(?i)(?<![A-Za-z0-9]){re.escape(noise)}(?![A-Za-z0-9])", " ", work)

    # Keep the contents of unknown brackets (they may be part of the title),
    # while removing the bracket characters themselves.
    work = re.sub(r"[\[\](){}]", " ", work)
    work = re.sub(r"(?i)\b(?:anime|episode)\b", " ", work)
    work = re.sub(r"\s+", " ", work).strip(" ._-,|~[](){}\t")
    # Remove a release-group prefix left behind after deleting @username.
    work = re.sub(r"^[\s\-–—:|]+", "", work).strip()
    title = work
    if title.casefold() in {"upload", "file", "video", "document", "download", "unknown"}:
        title = ""
    return FileNameInfo(filename, title, season, episode, quality, audio, extension)


def _infer_quality_from_message(message: Any) -> str:
    media = getattr(message, "video", None) or getattr(message, "document", None)
    if media is None:
        return ""
    height = getattr(media, "height", None)
    if not height:
        for attribute in getattr(media, "attributes", None) or []:
            height = getattr(attribute, "height", None) or getattr(attribute, "h", None)
            if height:
                break
    try:
        height = int(height)
    except (TypeError, ValueError):
        return ""
    if height >= 2000:
        return "2160p"
    if height >= 1300:
        return "1440p"
    if height >= 1000:
        return "1080p"
    if height >= 680:
        return "720p"
    if height >= 500:
        return "540p"
    if height >= 420:
        return "480p"
    if height >= 300:
        return "360p"
    if height >= 200:
        return "240p"
    if height >= 144:
        return "144p"
    return ""


def parse_message_file_info(message: Any, filename: str) -> FileNameInfo:
    """Parse the file name, then use its Telegram caption/metadata as backup."""
    info = parse_file_name(filename)
    caption = str(getattr(message, "caption", None) or "").strip()
    caption_info = None
    if caption:
        caption_text = re.sub(r"https?://\S+", " ", caption)
        caption_text = re.sub(r"@[A-Za-z0-9_]{3,}", " ", caption_text)
        caption_info = parse_file_name(caption_text + ".mkv")
    return replace(
        info,
        title=info.title or (caption_info.title if caption_info else ""),
        season=info.season or (caption_info.season if caption_info else ""),
        episode=info.episode or (caption_info.episode if caption_info else ""),
        quality=info.quality or (caption_info.quality if caption_info else "") or _infer_quality_from_message(message),
        audio=info.audio or (caption_info.audio if caption_info else ""),
    )


def _titles_compatible(left: str, right: str) -> bool:
    a = _normalize_title_key(left)
    b = _normalize_title_key(right)
    if not a or not b:
        return True
    if a == b:
        return True
    a_tokens, b_tokens = set(a.split()), set(b.split())
    smaller = a_tokens if len(a_tokens) <= len(b_tokens) else b_tokens
    larger = b_tokens if smaller is a_tokens else a_tokens
    if smaller.issubset(larger):
        # Permit shortened anime names such as "Naruto" / "Naruto Shippuden",
        # but avoid matching generic short tokens such as "Blue" / "Blue Lock".
        if len(smaller) >= 2 or (smaller and len(next(iter(smaller))) >= 6):
            return True
    ratio = SequenceMatcher(None, a, b).ratio()
    intersection = len(a_tokens & b_tokens)
    token_coverage = intersection / max(1, min(len(a_tokens), len(b_tokens)))
    jaccard = intersection / max(1, len(a_tokens | b_tokens))
    return (ratio >= 0.88 and token_coverage >= 0.50) or jaccard >= 0.72


def resolve_batch_file_info(infos: list[FileNameInfo]) -> list[FileNameInfo]:
    """Validate 3 source files and harmonize metadata from the strongest name.

    Missing fields in one filename are filled from its peers, but contradictory
    season/episode values or clearly different titles are rejected to prevent
    mixing unrelated episodes.
    """
    if len(infos) != BATCH_SIZE:
        raise AnimeAutoPostError(f"A batch must contain exactly {BATCH_SIZE} files.")

    titles = [item for item in infos if _normalize_title_key(item.title)]
    if not titles:
        raise AnimeAutoPostError(
            "Could not detect the anime title from these filenames or captions. "
            "Please include the anime title in at least one of the 3 file names."
        )
    reference = max(titles, key=lambda item: (len(_normalize_title_key(item.title)), len(item.title)))
    for item in infos:
        if not _titles_compatible(reference.title, item.title):
            names = "\n".join(f"• {entry.filename}" for entry in infos)
            raise AnimeAutoPostError(
                "The 3 filenames appear to contain different anime titles. Please check the files; "
                "nothing was renamed or forwarded.\n" + names
            )

    seasons = {_normalize_number(item.season) for item in infos if item.season}
    episodes = {_normalize_number(item.episode) for item in infos if item.episode}
    if len(seasons) > 1 or len(episodes) > 1:
        detail = "season" if len(seasons) > 1 else "episode"
        values = ", ".join(sorted(seasons if detail == "season" else episodes))
        raise AnimeAutoPostError(
            f"The 3 files contain conflicting {detail} numbers ({values}). "
            "Nothing was renamed or forwarded."
        )

    # Use the first detected spelling (including zero-padding) for every file
    # in the batch after comparing the numeric values canonically.
    common_season = next((item.season for item in infos if item.season), "")
    common_episode = next((item.episode for item in infos if item.episode), "")
    common_audio = next((item.audio for item in infos if item.audio), "")
    common_title = reference.title
    return [
        replace(
            item,
            title=common_title,
            season=common_season or item.season,
            episode=common_episode or item.episode,
            audio=item.audio or common_audio,
        )
        for item in infos
    ]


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


def build_renamed_filename(
    filename: str,
    template: str,
    *,
    fallback_info: FileNameInfo | None = None,
) -> str:
    info = parse_file_name(filename)
    if fallback_info is not None:
        info = replace(
            info,
            title=fallback_info.title or info.title,
            season=fallback_info.season or info.season,
            episode=fallback_info.episode or info.episode,
            quality=info.quality or fallback_info.quality,
            audio=info.audio or fallback_info.audio,
        )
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
    # Preserve intentional spaces exactly as entered in /setrenameformat.
    result = template.format_map(values).strip(" .")
    result = re.sub(r'[\\/:*?"<>|]', "_", result)
    if not result:
        raise ValueError("Rename format produced an empty filename.")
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
    return any(
        term in text
        for term in (
            "file name", "filename", "new name", "rename", "what should",
            "enter new", "send new", "please enter", "please send",
        )
    )


def _document_button_position(message: Any) -> tuple[int, int] | None:
    markup = getattr(message, "reply_markup", None)
    keyboard = getattr(markup, "inline_keyboard", None) if markup else None
    if not keyboard and markup:
        keyboard = getattr(markup, "keyboard", None)
    if not keyboard:
        return None
    # Prefer an exact Document-labelled option; never select a Video option.
    for row_index, row in enumerate(keyboard):
        for col_index, button in enumerate(row):
            label = str(getattr(button, "text", "")).strip().casefold()
            if "document" in label and "video" not in label:
                return col_index, row_index
    return None


def _is_rename_bot_forward(message: Any, rename_bot_id: int | None) -> bool:
    if not rename_bot_id:
        return False
    forward_user = getattr(message, "forward_from", None)
    if forward_user is not None and getattr(forward_user, "id", None) == rename_bot_id:
        return True
    origin = getattr(message, "forward_origin", None)
    origin_user = getattr(origin, "sender_user", None) if origin else None
    return origin_user is not None and getattr(origin_user, "id", None) == rename_bot_id


class AnimeAutoPoster:
    """Channel-triggered three-file renamer with isolated batch collection."""

    def __init__(self, client: Any, db: Any, config: Any) -> None:
        self.client = client
        self.db = db
        self.config = config
        self._pending: dict[int, list[Any]] = {1: [], 2: []}
        self._collection_batch: int | None = 1
        self._batch1_active_count = 0
        self._batch2_in_use = False
        self._pending_lock = asyncio.Lock()
        # One Rename Bot private chat is shared, so batch conversations must be
        # serialized even though Batch 2 can collect while Batch 1 is processing.
        self._run_lock = asyncio.Lock()
        self._ignored_output_ids: set[int] = set()
        self._forwarding_outputs = False
        self._tasks: set[asyncio.Task[Any]] = set()

    async def start_batch2(self, chat_id: int) -> str:
        """Open Batch 2 collection only from the configured Anime File Channel."""
        channel_setting = self.db.get_setting("anime_channel")
        if not channel_setting:
            return "❌ Set the Anime File Channel first using /setanimechannel."
        try:
            configured_id = int(channel_setting)
        except (TypeError, ValueError):
            return "❌ The configured Anime File Channel ID is invalid. Set it again."
        if int(chat_id) != configured_id:
            return "❌ /batch2 works only inside the configured Anime File Channel."

        async with self._pending_lock:
            if self._batch2_in_use or self._pending[2]:
                return "⚠️ Batch 2 is already collecting or processing files."
            if not self._pending[1] and self._batch1_active_count <= 0:
                return "⚠️ Start Batch 1 first by sending its 3 files. Then use /batch2 while Batch 1 is processing."
            self._batch2_in_use = True
            self._collection_batch = 2
        return (
            "✅ Batch 2 collection started in this Anime File Channel.\n"
            "Send the next 3 original anime files here. They will stay separate from Batch 1."
        )

    async def handle_channel_message(self, message: Any) -> None:
        channel_setting = self.db.get_setting("anime_channel")
        if not channel_setting or str(getattr(message.chat, "id", "")) != str(channel_setting):
            return
        message_id = int(message.id)
        if message_id in self._ignored_output_ids:
            self._ignored_output_ids.discard(message_id)
            return
        if not self._is_supported_file(message) or self._forwarding_outputs:
            return

        rename_id = self.db.get_setting("rename_bot_id")
        if rename_id and _is_rename_bot_forward(message, int(rename_id)):
            return

        batch: list[Any] | None = None
        batch_id = 1
        async with self._pending_lock:
            if any(int(item.id) == message_id for bucket in self._pending.values() for item in bucket):
                return
            if self._collection_batch is None:
                self._collection_batch = 1
            batch_id = self._collection_batch
            bucket = self._pending[batch_id]
            bucket.append(message)
            bucket.sort(key=lambda item: int(item.id))
            count = len(bucket)
            if count == BATCH_SIZE:
                batch = list(bucket)
                self._pending[batch_id] = []
                if batch_id == 1:
                    self._batch1_active_count += 1
                self._collection_batch = 1 if batch_id == 2 else None

        label = f"Batch {batch_id}"
        if batch:
            try:
                await self.client.send_message(
                    "me", f"✅ Anime Auto-Post {label}: received 3/3 files. Starting the rename process..."
                )
            except Exception:
                log.exception("Could not send Anime Auto-Post start notice")
            task = asyncio.create_task(self._run_batch_safely(batch, batch_id=batch_id))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        else:
            try:
                await self.client.send_message(
                    "me", f"📥 Anime Auto-Post {label}: received {count}/3 files in the configured channel."
                )
            except Exception:
                log.exception("Could not send Anime Auto-Post collection notice")

    @staticmethod
    def _is_supported_file(message: Any) -> bool:
        return bool(getattr(message, "document", None) or getattr(message, "video", None))

    async def _run_batch_safely(self, files: list[Any], *, batch_id: int = 1) -> None:
        async with self._run_lock:
            try:
                await self._process_batch(files, batch_id=batch_id)
            except Exception as exc:
                log.exception("Anime Auto-Post Batch %s failed", batch_id)
                try:
                    await self.client.send_message("me", f"❌ Anime Auto-Post Batch {batch_id} failed: {str(exc)[:700]}")
                except Exception:
                    log.exception("Could not send Anime Auto-Post failure notice")
            finally:
                async with self._pending_lock:
                    if batch_id == 1:
                        self._batch1_active_count = max(0, self._batch1_active_count - 1)
                    elif batch_id == 2:
                        self._batch2_in_use = False
                        if self._collection_batch is None or self._collection_batch == 2:
                            self._collection_batch = 1

    async def _process_batch(self, files: list[Any], *, batch_id: int = 1) -> None:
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
            raise AnimeAutoPostError(f"Batch {batch_id} requires exactly {BATCH_SIZE} files; received {len(files)}.")
        rename_bot = await resolve_bot(self.client, rename_bot_name)
        filenames = [get_media_filename(message) for message in files]
        parsed = [parse_message_file_info(message, filename) for message, filename in zip(files, filenames)]
        batch_info = resolve_batch_file_info(parsed)
        qualities = [item.quality for item in batch_info]
        if all(qualities) and len(set(qualities)) != BATCH_SIZE:
            raise AnimeAutoPostError(
                f"Batch {batch_id} contains repeated quality labels. Expected different qualities such as "
                "480p, 720p and 1080p. Nothing was sent to the Rename Bot or File Store."
            )

        renamed_messages: list[Any] = []
        total = len(files)
        for index, (source_message, filename, info) in enumerate(zip(files, filenames, batch_info), start=1):
            new_filename = build_renamed_filename(filename, rename_format, fallback_info=info)
            await self.client.send_message("me", f"✏️ Batch {batch_id} — Rename Bot: processing file {index}/{total}\n`{new_filename}`")
            renamed = await self._rename_one_file(
                source_message, anime_channel_id, int(rename_bot.id), new_filename
            )
            renamed_messages.append(renamed)

        await self.client.send_message(
            "me", f"✅ Batch {batch_id}: all 3 files returned as Documents. Starting File Store batch..."
        )
        # Initialize the File Store channel batch before forwarding renamed files.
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
                    raise AnimeAutoPostError(f"Batch {batch_id}: could not forward renamed file {index}/{total} to Anime File Channel.")
                self._ignored_output_ids.add(int(forwarded.id))
                await self.client.send_message("me", f"📤 Batch {batch_id} — File Store channel: forwarded renamed Document {index}/{total}.")
                await asyncio.sleep(0.15)
        finally:
            self._forwarding_outputs = False

        await self.client.send_message(
            "me", f"🎉 Batch {batch_id} complete! All 3 renamed Documents were forwarded to the configured Anime File Channel after /getlinkauto."
        )

    async def _rename_one_file(
        self, source_message: Any, source_channel_id: int, rename_bot_id: int, new_filename: str
    ) -> Any:
        baseline = await self._latest_message_id(rename_bot_id)
        await safe_telegram_call(lambda: self.client.forward_messages(
            chat_id=rename_bot_id,
            from_chat_id=source_channel_id,
            message_ids=[int(source_message.id)],
        ))

        timeout = int(getattr(self.config, "bot_reply_timeout", 90))
        # Some Rename Bots return a prepared intermediate file that must be
        # forwarded back to the same private chat before the filename prompt.
        first_step = await self._wait_for_bot_message(
            rename_bot_id,
            baseline,
            lambda message: message_has_media(message) or _is_rename_prompt(message),
            timeout_seconds=timeout,
        )
        if not first_step:
            raise AnimeAutoPostError("Rename Bot did not respond after receiving a file. Check its private-chat requirements.")

        if message_has_media(first_step):
            before_return_forward = await self._latest_message_id(rename_bot_id)
            await safe_telegram_call(lambda: self.client.forward_messages(
                chat_id=rename_bot_id,
                from_chat_id=rename_bot_id,
                message_ids=[int(first_step.id)],
            ))
            prompt = await self._wait_for_bot_message(
                rename_bot_id,
                before_return_forward,
                _is_rename_prompt,
                timeout_seconds=timeout,
            )
        else:
            prompt = first_step
        if not prompt:
            raise AnimeAutoPostError("Rename Bot did not ask for the new filename after its file handoff.")

        await safe_telegram_call(lambda: self.client.send_message(
            rename_bot_id,
            new_filename,
            reply_to_message_id=int(prompt.id),
        ))
        type_message = prompt if _document_button_position(prompt) is not None else await self._wait_for_bot_message(
            rename_bot_id,
            int(prompt.id) - 1,
            lambda message: _document_button_position(message) is not None,
            timeout_seconds=timeout,
            watch_message_id=int(prompt.id),
        )
        if not type_message:
            raise AnimeAutoPostError("Rename Bot did not show the output type buttons after the new filename was sent.")

        position = _document_button_position(type_message)
        if position is None:
            raise AnimeAutoPostError("Rename Bot did not provide a Document button. The Video option will not be selected.")
        output_baseline = await self._latest_message_id(rename_bot_id)
        col, row = position
        await safe_telegram_call(lambda: type_message.click(x=col, y=row))
        output = await self._wait_for_bot_message(
            rename_bot_id,
            output_baseline,
            lambda message: bool(getattr(message, "document", None)),
            timeout_seconds=timeout,
            watch_message_id=int(type_message.id),
        )
        if not output:
            raise AnimeAutoPostError("Rename Bot did not return the renamed file as a Document.")
        return output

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
        timeout_seconds: int,
        watch_message_id: int | None = None,
    ) -> Any | None:
        deadline = time.monotonic() + max(1, timeout_seconds)
        while time.monotonic() < deadline:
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
                    if _bot_sender_id(message) == bot_id and not getattr(message, "outgoing", False):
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
    if "private" in chat_type and not getattr(chat, "username", None):
        raise ValueError("That is a private user chat, not a Telegram channel.")
    if chat_type and not any(kind in chat_type for kind in ("channel", "supergroup", "chat")):
        raise ValueError("Select a Telegram channel or supergroup.")
    return int(chat.id)
