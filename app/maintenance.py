"""Maintenance switches: a platform operator can put the merchant dashboard, or
just the AI, into maintenance from /superadmin (table platform_status, see
migrations/093).

WHAT IT DOES AND DOES NOT TOUCH: the dashboard switch is read by the dashboard
itself (GET /platform/status), which then shows a maintenance screen instead of
loading. The API and every storefront keep running, because customers must be
able to keep ordering while the merchants' tools are being worked on. The AI
switch is also enforced here, on the AI routes, so a stale browser tab can't
slip through.

The answer is cached for a few seconds: every open dashboard asks every 30s,
and a flip should reach people quickly. Superadmins are never locked out, or
nobody could switch it off again.

RULE 9 APPLIES: if the table is missing (migration not run yet) or the cache is
down, the answer is "no maintenance", never an error.
"""

import logging
from datetime import datetime

from fastapi import Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import cache
from app.db import get_db
from app.models import PlatformStatus
from app.security import CurrentUser

log = logging.getLogger(__name__)

KEYS = ("dashboard", "ai")
_CACHE_KEY = "platform:status"
_CACHE_TTL = 10

DEFAULT_MESSAGE = {
    "en": "We're making improvements. Please check back soon.",
    "bn": "আমরা কিছু উন্নতির কাজ করছি। একটু পরে আবার দেখুন।",
}


def _row_out(row: PlatformStatus | None) -> dict:
    return {
        "enabled": bool(row and row.enabled),
        "message_en": (row.message_en if row else "") or "",
        "message_bn": (row.message_bn if row else "") or "",
        "back_at": row.back_at.isoformat() if row and row.back_at else None,
    }


async def read_all(db: AsyncSession) -> dict[str, dict]:
    """{'dashboard': {...}, 'ai': {...}}, always both keys."""
    cached = await cache.get_json(_CACHE_KEY)
    if cached:
        return cached
    rows: dict[str, PlatformStatus] = {}
    try:
        rows = {r.key: r for r in (await db.execute(select(PlatformStatus))).scalars()}
    except Exception:  # noqa: BLE001 - e.g. migration 093 not run yet
        log.warning("platform_status unreadable; treating as no maintenance", exc_info=True)
        await db.rollback()
    out = {k: _row_out(rows.get(k)) for k in KEYS}
    await cache.set_json(_CACHE_KEY, out, ttl=_CACHE_TTL)
    return out


async def forget() -> None:
    await cache.drop(_CACHE_KEY)


async def ensure_ai_up(user: CurrentUser, db: AsyncSession = Depends(get_db)) -> None:
    """Router dependency for the AI routes: 503 with the operator's message
    while the AI is in maintenance. Superadmins pass."""
    if user.is_superadmin:
        return
    state = (await read_all(db))["ai"]
    if state["enabled"]:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            state["message_en"] or DEFAULT_MESSAGE["en"],
        )


def parse_back_at(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None
