from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class Database:
    """Small SQLite store. The Telegram session is intentionally not stored here."""

    def __init__(self, path: str) -> None:
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._create_schema()

    def _create_schema(self) -> None:
        with self._lock, self._db:
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_chat_id INTEGER NOT NULL,
                    source_message_id INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    step TEXT NOT NULL,
                    old_url TEXT,
                    new_url TEXT,
                    data_json TEXT NOT NULL DEFAULT '{}',
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(source_chat_id, source_message_id)
                );
                CREATE TABLE IF NOT EXISTS job_files (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                    source_chat_id INTEGER NOT NULL,
                    source_message_id INTEGER NOT NULL,
                    forwarded_message_id INTEGER,
                    status TEXT NOT NULL DEFAULT 'pending',
                    UNIQUE(job_id, source_chat_id, source_message_id)
                );
                """
            )

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def set_setting(self, key: str, value: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO settings(key,value,updated_at) VALUES(?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, value, self._now()),
            )

    def get_setting(self, key: str) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            return str(row["value"]) if row else None

    def all_settings(self) -> dict[str, str]:
        with self._lock:
            rows = self._db.execute("SELECT key,value FROM settings ORDER BY key").fetchall()
            return {str(row["key"]): str(row["value"]) for row in rows}

    def create_job(self, chat_id: int, message_id: int, old_url: str) -> tuple[int, bool]:
        now = self._now()
        with self._lock, self._db:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO jobs(source_chat_id,source_message_id,status,step,old_url,created_at,updated_at) "
                "VALUES(?,?, 'running','created',?,?,?)",
                (chat_id, message_id, old_url, now, now),
            )
            row = self._db.execute(
                "SELECT id,status FROM jobs WHERE source_chat_id=? AND source_message_id=?",
                (chat_id, message_id),
            ).fetchone()
            return int(row["id"]), cur.rowcount == 1

    def update_job(self, job_id: int, *, status: str | None = None, step: str | None = None,
                   old_url: str | None = None, new_url: str | None = None,
                   data: dict[str, Any] | None = None, error: str | None = None) -> None:
        fields: list[str] = ["updated_at=?"]
        values: list[Any] = [self._now()]
        for name, value in (("status", status), ("step", step), ("old_url", old_url),
                            ("new_url", new_url), ("error", error)):
            if value is not None:
                fields.append(f"{name}=?")
                values.append(value)
        if data is not None:
            fields.append("data_json=?")
            values.append(json.dumps(data, ensure_ascii=False))
        values.append(job_id)
        with self._lock, self._db:
            self._db.execute(f"UPDATE jobs SET {','.join(fields)} WHERE id=?", values)

    def get_job(self, job_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not row:
                return None
            result = dict(row)
            result["data"] = json.loads(result.pop("data_json") or "{}")
            return result

    def get_waiting_job(self) -> dict[str, Any] | None:
        """Return the newest job waiting for manually forwarded Saved Messages files."""
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM jobs WHERE status='running' AND step='waiting_files' ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if not row:
                return None
            result = dict(row)
            result["data"] = json.loads(result.pop("data_json") or "{}")
            return result

    def add_job_file(self, job_id: int, source_chat_id: int, source_message_id: int) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR IGNORE INTO job_files(job_id,source_chat_id,source_message_id,status) VALUES(?,?,?,'pending')",
                (job_id, source_chat_id, source_message_id),
            )

    def get_job_files(self, job_id: int) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM job_files WHERE job_id=? ORDER BY id", (job_id,)
            ).fetchall()
            return [dict(row) for row in rows]

    def mark_file_forwarded(self, file_row_id: int, forwarded_message_id: int) -> None:
        with self._lock, self._db:
            self._db.execute(
                "UPDATE job_files SET status='sent',forwarded_message_id=? WHERE id=?",
                (forwarded_message_id, file_row_id),
            )

    def close(self) -> None:
        with self._lock:
            self._db.close()
