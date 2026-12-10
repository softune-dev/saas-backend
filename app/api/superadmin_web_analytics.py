"""The superadmin Web analytics page: our self-hosted Umami, read-only.

Every endpoint is a thin, validated pass-through to Umami (see app/umami.py), so
the page can show whatever Umami shows without us storing a copy. Cross-site and
read-only, gated by SuperAdminUser like the rest of /superadmin.

Two things this module exists to get right:
  * Umami is another server, and its API is rate-limited by what it can serve.
    Answers are cached for a minute (the page also auto-refreshes), and the
    time window is rounded to the minute so repeat views share one cache entry.
  * Only values we recognise are forwarded. `type` and the filter names come
    from fixed lists, so a request can't make the API call arbitrary Umami routes.
"""

import hashlib
import json
import time
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app import cache, umami
from app.security import SuperAdminUser

router = APIRouter(prefix="/superadmin/web-analytics", tags=["superadmin-web-analytics"])

CACHE_TTL = 60
MINUTE_MS = 60_000
RANGES_MS = {
    "24h": 24 * 3600 * 1000,
    "7d": 7 * 86400 * 1000,
    "30d": 30 * 86400 * 1000,
    "90d": 90 * 86400 * 1000,
    "12m": 365 * 86400 * 1000,
}

# Breakdowns Umami can group by. "event" lists custom events by name.
METRIC_TYPES = (
    "path", "entry", "exit", "title", "query", "referrer", "channel", "hostname",
    "country", "region", "city", "browser", "os", "device", "language", "screen",
    "event", "tag",
)
# What a visitor-facing click on a row may narrow the data by. Same names Umami uses.
FILTER_KEYS = (
    "path", "referrer", "title", "query", "hostname", "country", "region", "city",
    "browser", "os", "device", "language", "screen", "event", "tag",
)

class Window:
    """The time window and filters every endpoint shares."""

    def __init__(
        self,
        range: Annotated[str, Query(pattern="^(24h|7d|30d|90d|12m|custom)$")] = "7d",
        start: Annotated[int | None, Query(ge=0)] = None,
        end: Annotated[int | None, Query(ge=0)] = None,
        tz: Annotated[str, Query(max_length=64, pattern=r"^[A-Za-z0-9_+\-/]+$")] = "Asia/Dhaka",
        # One "key:value" per filter, e.g. country:BD. Repeatable.
        filter: Annotated[list[str] | None, Query()] = None,
    ):
        now = int(time.time() * 1000) // MINUTE_MS * MINUTE_MS
        if range == "custom":
            if start is None or end is None or end <= start:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "A custom range needs start before end.")
            self.start, self.end = start // MINUTE_MS * MINUTE_MS, min(end // MINUTE_MS * MINUTE_MS, now)
        else:
            self.end, self.start = now, now - RANGES_MS[range]
        self.tz = tz
        self.filters: dict[str, str] = {}
        for item in filter or []:
            key, _, value = item.partition(":")
            if key not in FILTER_KEYS or not value:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"Unknown filter: {key}")
            self.filters[key] = value[:200]

    @property
    def unit(self) -> str:
        """Bucket size for time series: hours for a day or two, days up to a quarter."""
        span = self.end - self.start
        if span <= 2 * 86400 * 1000:
            return "hour"
        return "day" if span <= 100 * 86400 * 1000 else "month"

    def params(self, **extra) -> dict:
        return {"startAt": self.start, "endAt": self.end, **self.filters, **extra}


W = Annotated[Window, Depends()]


async def _fetch(path: str, params: dict):
    """Umami answer for `path`, cached for a minute. Errors become clean HTTP errors."""
    key = "umami:" + hashlib.sha1(json.dumps([path, params], sort_keys=True, default=str).encode()).hexdigest()
    hit = await cache.get_json(key)
    if hit is not None:
        return hit["v"]
    try:
        value = await umami.get(path, params)
    except umami.UmamiError as exc:
        raise HTTPException(exc.status if exc.status in (400, 404, 503) else status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    await cache.set_json(key, {"v": value}, ttl=CACHE_TTL)
    return value


def pct_change(current: float, previous: float) -> float | None:
    """Percent change versus the previous period; None when there is nothing to compare to."""
    if not previous:
        return None
    return round((current - previous) / previous * 100, 1)


def build_stats(stats: dict) -> dict:
    """Umami's flat stats plus its `comparison` block, as value / previous / change."""
    prev = stats.get("comparison") or {}
    out = {}
    for name in ("pageviews", "visitors", "visits", "bounces", "totaltime"):
        value, before = stats.get(name) or 0, prev.get(name) or 0
        out[name] = {"value": value, "prev": before, "change": pct_change(value, before)}

    def rate(block: dict) -> float:
        return round(block["bounces"] / block["visits"] * 100, 1) if block["visits"] else 0.0

    def avg(block: dict) -> float:
        return round(block["totaltime"] / block["visits"], 1) if block["visits"] else 0.0

    now_block = {k: out[k]["value"] for k in ("visits", "bounces", "totaltime")}
    prev_block = {k: out[k]["prev"] for k in ("visits", "bounces", "totaltime")}
    out["bounce_rate"] = {"value": rate(now_block), "prev": rate(prev_block), "change": pct_change(rate(now_block), rate(prev_block))}
    out["avg_visit_seconds"] = {"value": avg(now_block), "prev": avg(prev_block), "change": pct_change(avg(now_block), avg(prev_block))}
    return out


@router.get("/status")
async def web_analytics_status(_: SuperAdminUser) -> dict:
    """Whether Umami is connected, and which sites it tracks (for the site picker)."""
    if not umami.enabled():
        return {"configured": False, "websites": []}
    # Umami's /websites lists only the user's *own* sites; sites shared through a
    # team (how the read-only login is given access) live under /teams/{id}/websites.
    found = {w["id"]: w for w in (await _fetch("websites", {"pageSize": 100})).get("data", [])}
    for team in (await _fetch("teams", {})).get("data", []):
        for w in (await _fetch(f"teams/{team['id']}/websites", {"pageSize": 100})).get("data", []):
            found[w["id"]] = w
    sites = sorted(
        ({"id": w["id"], "name": w["name"], "domain": w["domain"]} for w in found.values()),
        key=lambda w: w["name"].lower(),
    )
    return {"configured": True, "websites": sites}


@router.get("/{website_id}/summary")
async def summary(website_id: uuid.UUID, win: W, _: SuperAdminUser) -> dict:
    """Headline numbers (with the change versus the previous period), the
    pageview/visitor time series, and how many people are on the site right now."""
    base = f"websites/{website_id}"
    stats = await _fetch(f"{base}/stats", win.params())
    series = await _fetch(f"{base}/pageviews", win.params(unit=win.unit, timezone=win.tz))
    # "Right now" ignores the date range and filters: it is the live badge.
    active = await _fetch(f"{base}/active", {})
    return {
        "range": {"start": win.start, "end": win.end, "unit": win.unit},
        "active": active.get("visitors", 0),
        "stats": build_stats(stats),
        "series": {"pageviews": series.get("pageviews", []), "sessions": series.get("sessions", [])},
    }


@router.get("/{website_id}/metrics")
async def metrics(
    website_id: uuid.UUID,
    win: W,
    _: SuperAdminUser,
    type: Annotated[str, Query()],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> dict:
    """One breakdown (pages, referrers, countries, browsers...). Visitors, views,
    visits and bounces per row where Umami offers them; just a count otherwise."""
    if type not in METRIC_TYPES:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"Unknown breakdown: {type}")
    base = f"websites/{website_id}/metrics"
    try:
        rows = await _fetch(f"{base}/expanded", win.params(type=type, limit=limit))
        items = [
            {
                "label": r.get("name") or "(none)",
                "visitors": int(r.get("visitors") or 0),
                "visits": int(r.get("visits") or 0),
                "views": int(r.get("pageviews") or 0),
                "bounces": int(r.get("bounces") or 0),
                "totaltime": int(r.get("totaltime") or 0),
            }
            for r in rows
        ]
    except HTTPException as exc:
        # Some breakdowns (custom events) only exist in the simple form.
        if exc.status_code not in (400, 404):
            raise
        rows = await _fetch(base, win.params(type=type, limit=limit))
        items = [
            {"label": r.get("x") or "(none)", "visitors": int(r.get("y") or 0), "visits": 0, "views": 0, "bounces": 0, "totaltime": 0}
            for r in rows
        ]
    return {"type": type, "items": items}


@router.get("/{website_id}/events")
async def events(
    website_id: uuid.UUID,
    win: W,
    _: SuperAdminUser,
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 25,
    search: Annotated[str | None, Query(max_length=100)] = None,
) -> dict:
    """Event log (page views and custom events) plus the per-event time series."""
    base = f"websites/{website_id}"
    log = await _fetch(f"{base}/events", win.params(page=page, pageSize=page_size, search=search))
    series = await _fetch(f"{base}/events/series", win.params(unit=win.unit, timezone=win.tz))
    return {
        "items": log.get("data", []),
        "count": log.get("count", 0),
        "page": page,
        "page_size": page_size,
        "series": series,
    }


@router.get("/{website_id}/sessions")
async def sessions(
    website_id: uuid.UUID,
    win: W,
    _: SuperAdminUser,
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 25,
    search: Annotated[str | None, Query(max_length=100)] = None,
) -> dict:
    base = f"websites/{website_id}/sessions"
    log = await _fetch(base, win.params(page=page, pageSize=page_size, search=search))
    totals = await _fetch(f"{base}/stats", win.params())
    return {
        "items": log.get("data", []),
        "count": log.get("count", 0),
        "page": page,
        "page_size": page_size,
        "totals": {k: (v or {}).get("value", 0) for k, v in totals.items()},
    }


@router.get("/{website_id}/sessions/{session_id}")
async def session_detail(website_id: uuid.UUID, session_id: uuid.UUID, win: W, _: SuperAdminUser) -> dict:
    """One visitor: who they are (country, device...) and what they did, newest first."""
    base = f"websites/{website_id}/sessions/{session_id}"
    detail = await _fetch(base, {})
    activity = await _fetch(f"{base}/activity", win.params())
    return {"session": detail, "activity": activity}
