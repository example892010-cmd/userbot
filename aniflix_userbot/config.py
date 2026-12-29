from __future__ import annotations

import os
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()


def _int(name: str, default: int, minimum: int = 1) -> int:
    value = os.getenv(name, "").strip()
    if not value:
        return default
    try:
        parsed = int(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if parsed < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return parsed


@dataclass(frozen=True)
class Config:
    api_id: int
    api_hash: str
    session_name: str
    session_string: str
    control_bot_token: str = ""
    owner_id: int = 0
    render_api_key: str = ""
    render_service_id: str = ""
    database_path: str = "data/userbot.sqlite3"
    bot_reply_timeout: int = 90
    bot_idle_seconds: int = 7
    source_idle_seconds: int = 12
    source_max_wait_seconds: int = 240
    manual_files_timeout: int = 1800
    manual_files_idle_seconds: int = 30
    max_files_per_job: int = 1000
    genlink_before_forward: bool = True
    log_level: str = "INFO"

    @classmethod
    def from_env(cls) -> "Config":
        api_id = os.getenv("API_ID", "").strip()
        api_hash = os.getenv("API_HASH", "").strip()
        if not api_id or not api_hash:
            raise ValueError("Set API_ID and API_HASH in your Render environment variables")
        try:
            api_id_int = int(api_id)
        except ValueError as exc:
            raise ValueError("API_ID must be an integer") from exc
        if api_id_int <= 0:
            raise ValueError("API_ID must be positive")

        owner_id_raw = os.getenv("OWNER_ID", "").strip()
        try:
            owner_id = int(owner_id_raw) if owner_id_raw else 0
        except ValueError as exc:
            raise ValueError("OWNER_ID must be your numeric Telegram user ID") from exc
        if owner_id < 0:
            raise ValueError("OWNER_ID must be positive")

        return cls(
            api_id=api_id_int,
            api_hash=api_hash,
            session_name=os.getenv("SESSION_NAME", "aniflix_userbot").strip() or "aniflix_userbot",
            session_string=os.getenv("SESSION_STRING", "").strip(),
            control_bot_token=os.getenv("CONTROL_BOT_TOKEN", "").strip(),
            owner_id=owner_id,
            render_api_key=os.getenv("RENDER_API_KEY", "").strip(),
            render_service_id=os.getenv("RENDER_SERVICE_ID", "").strip(),
            database_path=os.getenv("DATABASE_PATH", "data/userbot.sqlite3").strip() or "data/userbot.sqlite3",
            bot_reply_timeout=_int("BOT_REPLY_TIMEOUT", 90),
            bot_idle_seconds=_int("BOT_IDLE_SECONDS", 7),
            source_idle_seconds=_int("SOURCE_IDLE_SECONDS", 12),
            source_max_wait_seconds=_int("SOURCE_MAX_WAIT_SECONDS", 240),
            manual_files_timeout=_int("MANUAL_FILES_TIMEOUT", 1800),
            manual_files_idle_seconds=_int("MANUAL_FILES_IDLE_SECONDS", 30),
            max_files_per_job=_int("MAX_FILES_PER_JOB", 1000),
            genlink_before_forward=os.getenv("GENLINK_BEFORE_FORWARD", "true").strip().lower() in {"1", "true", "yes", "on"},
            log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper(),
        )
