"""One free month, then pay: the rules, and whether a store is locked right now.

LOCKED is worked out from the date on every request, never stored as a status,
so a store locks on time even if the worker is down. A locked store keeps only
the pages needed to pay (LOCKED_ALLOWED), and its shop shows a closed page.

A Free tenant with no date is never locked: anything unexpected is kept.
Deleting locked stores is app/free_month_sweep.py.
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy import ColumnElement, func, or_, select

from app import cache
from app.db import SessionLocal
from app.models import Tenant

log = logging.getLogger(__name__)

FREE_MONTH = timedelta(days=30)
# How long a locked store is kept before deletion. Longer for someone who has
# paid before: they have real order history to lose.
LOCK_PERIOD = timedelta(days=7)
PAID_LOCK_PERIOD = timedelta(days=30)

# What a locked merchant can still call: sign in and out, pay, and ask for help.
LOCKED_ALLOWED = ("/auth/", "/billing/", "/help/", "/platform/")

# The cache only saves a query. A payment or a date change clears it (forget),
# and this bounds how long a missed clear can last.
_CACHE_SECONDS = 60


def is_locked(plan: str, free_ends_at: datetime | None, now: datetime | None = None) -> bool:
    return plan == "free" and free_ends_at is not None and free_ends_at <= (now or datetime.now(UTC))


def delete_on(free_ends_at: datetime, paid_before: bool) -> datetime:
    return free_ends_at + (PAID_LOCK_PERIOD if paid_before else LOCK_PERIOD)


def open_condition() -> ColumnElement[bool]:
    """SQL form of "not locked", for queries that look a shop up by hostname."""
    return or_(Tenant.plan != "free", Tenant.free_ends_at.is_(None), Tenant.free_ends_at > func.now())


def _key(tenant_id: uuid.UUID) -> str:
    return f"free-ends:{tenant_id}"


async def deadline_of(tenant_id: uuid.UUID) -> datetime | None:
    """The date this tenant locks, or None if it has none (paid, demo, staff).
    The DATE is cached, not the verdict, so the moment it passes is exact."""
    try:
        cached = await cache.client().get(_key(tenant_id))
    except Exception:  # noqa: BLE001 - no Redis means one extra query
        cached = None
    if cached is not None:
        return datetime.fromisoformat(cached) if cached else None

    async with SessionLocal() as db:
        row = (await db.execute(select(Tenant.plan, Tenant.free_ends_at).where(Tenant.id == tenant_id))).first()
    ends = row.free_ends_at if row and row.plan == "free" else None
    try:
        await cache.client().set(_key(tenant_id), ends.isoformat() if ends else "", ex=_CACHE_SECONDS)
    except Exception:  # noqa: BLE001
        pass
    return ends


async def forget(tenant_id: uuid.UUID) -> None:
    try:
        await cache.client().delete(_key(tenant_id))
    except Exception:  # noqa: BLE001 - the short TTL covers it
        log.warning("could not clear the free month cache of tenant %s", tenant_id)


async def ensure_unlocked(tenant_id: uuid.UUID, path: str) -> None:
    """403 {code: store_locked} on everything but paying and getting help."""
    if path.startswith(LOCKED_ALLOWED):
        return
    ends = await deadline_of(tenant_id)
    if ends is None or ends > datetime.now(UTC):
        return
    raise HTTPException(
        status.HTTP_403_FORBIDDEN,
        {"code": "store_locked", "message": "Your free month has ended. Pay for a plan to open your store again."},
    )
