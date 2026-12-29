from __future__ import annotations

import asyncio
import json
from typing import Any


async def _handle_health_request(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    status = "200 OK"
    body: dict[str, str] = {"status": "ok", "service": "aniflix-userbot"}
    try:
        request_line = await asyncio.wait_for(reader.readline(), timeout=5)
        parts = request_line.decode("latin-1", errors="replace").strip().split()
        method, path = (parts[0], parts[1].split("?", 1)[0]) if len(parts) >= 2 else ("", "")
        # Drain request headers before responding; always close the lightweight probe connection.
        while True:
            line = await asyncio.wait_for(reader.readline(), timeout=5)
            if line in (b"\r\n", b"\n", b""):
                break
        if method != "GET" or path not in {"/", "/health"}:
            status = "404 Not Found"
            body = {"status": "not_found"}
    except (asyncio.TimeoutError, UnicodeError):
        status = "400 Bad Request"
        body = {"status": "bad_request"}
    except Exception:
        status = "400 Bad Request"
        body = {"status": "bad_request"}

    payload = json.dumps(body, separators=(",", ":")).encode("utf-8")
    response = (
        f"HTTP/1.1 {status}\r\n"
        "Content-Type: application/json\r\n"
        f"Content-Length: {len(payload)}\r\n"
        "Connection: close\r\n\r\n"
    ).encode("ascii") + payload
    try:
        writer.write(response)
        await writer.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except (ConnectionError, OSError):
            pass


async def start_health_server(port_value: str | None) -> asyncio.AbstractServer | None:
    """Bind Render's assigned PORT; return None when running outside Render."""
    if not port_value:
        return None
    try:
        port = int(port_value)
    except ValueError as exc:
        raise ValueError("Render PORT must be an integer") from exc
    if not 1 <= port <= 65535:
        raise ValueError("Render PORT must be between 1 and 65535")
    return await asyncio.start_server(_handle_health_request, host="0.0.0.0", port=port)
