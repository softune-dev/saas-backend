"""Read-only client for our self-hosted Umami (web analytics).

Why a client at all: Umami's own dashboard is a separate login on another
domain. The superadmin Web analytics page wants the same numbers inside the
product, so the API asks Umami on the browser's behalf. That keeps the Umami
credentials on the server, where the browser never sees them.

Self-hosted Umami has no API keys (those are a Umami Cloud feature): you log in
with a username and password and get a bearer token. The token is kept in
memory and a 401 triggers one fresh login, so a restart of Umami (which
invalidates tokens) heals itself on the next request.

Every failure becomes UmamiError. Callers turn that into a clean 502, because a
slow or down analytics server must never take the rest of /superadmin with it.
"""

import logging
from typing import Any

import httpx

from app.config import settings

log = logging.getLogger("softune.umami")

_TIMEOUT = httpx.Timeout(10.0, connect=5.0)
_token: str | None = None


class UmamiError(Exception):
    """Umami was unreachable, refused us, or sent something unusable."""

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def enabled() -> bool:
    return bool(settings.umami_url and settings.umami_username and settings.umami_password)


def _base() -> str:
    return settings.umami_url.rstrip("/")


async def _login(http: httpx.AsyncClient) -> str:
    global _token
    resp = await http.post(
        f"{_base()}/api/auth/login",
        json={"username": settings.umami_username, "password": settings.umami_password},
    )
    if resp.status_code != 200:
        # 401 here means the configured credentials are wrong, not a stale token.
        raise UmamiError("Umami rejected the configured login.", 502)
    token = resp.json().get("token")
    if not token:
        raise UmamiError("Umami did not return a token.", 502)
    _token = token
    return token


async def get(path: str, params: dict[str, Any] | None = None) -> Any:
    """GET /api/<path> and return the decoded JSON. `path` has no leading slash."""
    global _token
    if not enabled():
        raise UmamiError("Web analytics is not connected.", 503)
    query = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as http:
            for attempt in (1, 2):
                token = _token or await _login(http)
                resp = await http.get(
                    f"{_base()}/api/{path}", params=query,
                    headers={"Authorization": f"Bearer {token}"},
                )
                if resp.status_code == 401 and attempt == 1:
                    _token = None
                    continue
                break
    except httpx.HTTPError as exc:
        log.warning("umami request failed: %s %s", path, exc)
        raise UmamiError("Could not reach the analytics server.", 502) from exc
    if resp.status_code == 400:
        raise UmamiError("Umami did not accept that request.", 400)
    if resp.status_code == 404:
        raise UmamiError("Not found in Umami.", 404)
    if resp.status_code != 200:
        raise UmamiError(f"Umami answered {resp.status_code}.", 502)
    try:
        return resp.json()
    except ValueError as exc:
        raise UmamiError("Umami sent an unreadable response.", 502) from exc
