from __future__ import annotations

import json
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


class RenderAPIError(RuntimeError):
    """A safe, non-secret-bearing Render API failure."""


def _request(api_key: str, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    if not api_key:
        raise RenderAPIError("RENDER_API_KEY is not configured")

    data = json.dumps(payload or {}).encode("utf-8")
    request = Request(
        f"https://api.render.com/v1{path}",
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
    )
    try:
        with urlopen(request, timeout=30) as response:
            raw = response.read()
            status = getattr(response, "status", 200)
    except HTTPError as exc:
        # Never include the request, bearer token, or response body in the exception.
        raise RenderAPIError(f"Render API rejected the request (HTTP {exc.code})") from None
    except (URLError, TimeoutError, OSError):
        raise RenderAPIError("Could not connect to the Render API") from None

    if not 200 <= int(status) < 300:
        raise RenderAPIError(f"Render API returned HTTP {status}")
    if not raw:
        return {}
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {"result": value}


def update_session_string(api_key: str, service_id: str, session_string: str) -> None:
    """Store the user session as a service env var without replacing other variables."""
    if not service_id:
        raise RenderAPIError("RENDER_SERVICE_ID is not configured")
    if not session_string:
        raise RenderAPIError("The Telegram session string is empty")
    service = quote(service_id, safe="")
    key = quote("SESSION_STRING", safe="")
    _request(api_key, "PUT", f"/services/{service}/env-vars/{key}", {"value": session_string})


def trigger_deploy(api_key: str, service_id: str) -> str | None:
    """Redeploy the existing build so Render starts with the new SESSION_STRING."""
    if not service_id:
        raise RenderAPIError("RENDER_SERVICE_ID is not configured")
    service = quote(service_id, safe="")
    result = _request(api_key, "POST", f"/services/{service}/deploys", {"deployMode": "deploy_only"})
    deploy_id = result.get("id")
    return str(deploy_id) if deploy_id else None


def persist_session_and_deploy(api_key: str, service_id: str, session_string: str) -> str | None:
    """Persist first, then trigger a deploy; never silently lose the session."""
    update_session_string(api_key, service_id, session_string)
    try:
        return trigger_deploy(api_key, service_id)
    except RenderAPIError as exc:
        raise RenderAPIError(
            "The session was saved in Render, but the redeploy could not be started. "
            "Grant Deploys: Run permission, then manually deploy the service."
        ) from exc
