from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


class RenderAPIError(RuntimeError):
    """A redacted Render API failure; never includes request secrets or bodies."""


class RenderEnvStore:
    """Persist sensitive session/settings values as service env vars via Render's API."""

    BASE_URL = "https://api.render.com/v1"

    def __init__(self, api_key: str = "", service_id: str = "") -> None:
        self.api_key = api_key.strip()
        self.service_id = service_id.strip()

    @property
    def enabled(self) -> bool:
        return bool(self.api_key and self.service_id)

    def _request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        if not self.enabled:
            raise RenderAPIError("Render API persistence is not configured")
        url = f"{self.BASE_URL}{path}"
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            url,
            data=body,
            method=method,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raise RenderAPIError(f"Render API returned HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise RenderAPIError("Could not reach the Render API") from None
        if not raw:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None

    def set_env_var(self, key: str, value: str) -> None:
        safe_key = urllib.parse.quote(key, safe="")
        self._request(
            "PUT",
            f"/services/{urllib.parse.quote(self.service_id, safe='')}/env-vars/{safe_key}",
            {"value": value},
        )

    def trigger_deploy(self) -> None:
        self._request(
            "POST",
            f"/services/{urllib.parse.quote(self.service_id, safe='')}/deploys",
            {"clearCache": "do_not_clear", "deployMode": "build_and_deploy"},
        )

    def save_session_and_deploy(self, session_string: str) -> None:
        if not session_string:
            raise RenderAPIError("The generated session string was empty")
        # Render's env-var endpoint does not redeploy by itself, so trigger a deploy
        # only after the secret has been saved successfully.
        self.set_env_var("SESSION_STRING", session_string)
        self.trigger_deploy()

    def clear_session_and_deploy(self) -> None:
        # Clear the environment copy as well as Pyrogram's local session on logout;
        # otherwise a Free service would silently sign back in on its next restart.
        self.set_env_var("SESSION_STRING", "")
        self.trigger_deploy()
