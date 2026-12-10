"""The superadmin Web analytics page (app/api/superadmin_web_analytics.py).

No test talks to a real Umami: the pure pieces (time window, filters, the change
arithmetic) are called directly, and the Umami client runs against a fake
transport. The one DB-backed check is the isolation one: a merchant must not be
able to see that these routes exist."""

import httpx
import pytest
from fastapi import HTTPException

from app import umami
from app.api import superadmin_web_analytics as swa
from app.config import settings


def _window(**kw) -> swa.Window:
    return swa.Window(**{"range": "7d", "start": None, "end": None, "tz": "Asia/Dhaka", "filter": None, **kw})


def test_preset_range_is_aligned_to_the_minute_so_repeat_views_share_a_cache_entry():
    w = _window(range="7d")
    assert w.end % swa.MINUTE_MS == 0
    assert w.end - w.start == 7 * 86400 * 1000


def test_time_buckets_follow_the_span():
    assert _window(range="24h").unit == "hour"
    assert _window(range="7d").unit == "day"
    assert _window(range="90d").unit == "day"
    assert _window(range="12m").unit == "month"


def test_custom_range_must_run_forwards():
    with pytest.raises(HTTPException) as err:
        _window(range="custom", start=2_000_000, end=1_000_000)
    assert err.value.status_code == 422
    with pytest.raises(HTTPException):
        _window(range="custom", start=None, end=None)


def test_only_known_filters_are_forwarded():
    w = _window(filter=["country:BD", "browser:chrome"])
    assert w.filters == {"country": "BD", "browser": "chrome"}
    assert w.params()["country"] == "BD"
    with pytest.raises(HTTPException):
        _window(filter=["password:x"])
    with pytest.raises(HTTPException):
        _window(filter=["country:"])  # a key with no value is not a filter


def test_stats_carry_change_versus_the_previous_period():
    out = swa.build_stats({
        "pageviews": 150, "visitors": 60, "visits": 80, "bounces": 20, "totaltime": 4000,
        "comparison": {"pageviews": 100, "visitors": 0, "visits": 100, "bounces": 50, "totaltime": 2000},
    })
    assert out["pageviews"] == {"value": 150, "prev": 100, "change": 50.0}
    assert out["visitors"]["change"] is None  # nothing before it: no percent to show
    assert out["bounce_rate"]["value"] == 25.0 and out["bounce_rate"]["prev"] == 50.0
    assert out["avg_visit_seconds"]["value"] == 50.0


def test_stats_with_no_visits_do_not_divide_by_zero():
    out = swa.build_stats({"pageviews": 0, "visitors": 0, "visits": 0, "bounces": 0, "totaltime": 0, "comparison": {}})
    assert out["bounce_rate"]["value"] == 0.0 and out["avg_visit_seconds"]["value"] == 0.0


async def test_unknown_breakdown_is_refused_before_umami_is_asked():
    with pytest.raises(HTTPException) as err:
        await swa.metrics(
            "00000000-0000-0000-0000-000000000000", _window(), None, type="../../users", limit=20
        )
    assert err.value.status_code == 422


# --- the Umami client -----------------------------------------------------


@pytest.fixture
def umami_conf(monkeypatch):
    monkeypatch.setattr(settings, "umami_url", "https://umami.test")
    monkeypatch.setattr(settings, "umami_username", "reader")
    monkeypatch.setattr(settings, "umami_password", "pw")
    monkeypatch.setattr(umami, "_token", None)


_REAL_CLIENT = httpx.AsyncClient  # kept at import time: patching twice must not wrap a patch


def _fake_http(monkeypatch, handler):
    monkeypatch.setattr(
        umami.httpx, "AsyncClient", lambda **kw: _REAL_CLIENT(transport=httpx.MockTransport(handler), **kw)
    )


async def test_client_logs_in_once_and_reuses_the_token(umami_conf, monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, json={"token": "t1"})
        assert request.headers["authorization"] == "Bearer t1"
        return httpx.Response(200, json={"visitors": 3})

    _fake_http(monkeypatch, handler)
    assert await umami.get("websites/x/active") == {"visitors": 3}
    assert await umami.get("websites/x/active") == {"visitors": 3}
    assert seen.count("/api/auth/login") == 1


async def test_client_logs_in_again_when_the_token_has_expired(umami_conf, monkeypatch):
    monkeypatch.setattr(umami, "_token", "stale")
    state = {"logins": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            state["logins"] += 1
            return httpx.Response(200, json={"token": "fresh"})
        if request.headers["authorization"] == "Bearer stale":
            return httpx.Response(401)
        return httpx.Response(200, json=[])

    _fake_http(monkeypatch, handler)
    assert await umami.get("websites") == []
    assert state["logins"] == 1


async def test_wrong_credentials_and_unreachable_server_become_umami_errors(umami_conf, monkeypatch):
    _fake_http(monkeypatch, lambda request: httpx.Response(401))
    with pytest.raises(umami.UmamiError):
        await umami.get("websites")

    def boom(request):
        raise httpx.ConnectError("down")

    _fake_http(monkeypatch, boom)
    with pytest.raises(umami.UmamiError) as err:
        await umami.get("websites")
    assert err.value.status == 502


async def test_unconfigured_client_says_so(monkeypatch):
    monkeypatch.setattr(settings, "umami_url", "")
    with pytest.raises(umami.UmamiError) as err:
        await umami.get("websites")
    assert err.value.status == 503


# --- isolation --------------------------------------------------------------


async def test_routes_are_hidden_from_merchants(account):
    paths = (
        "/superadmin/web-analytics/status",
        "/superadmin/web-analytics/00000000-0000-0000-0000-000000000000/summary",
        "/superadmin/web-analytics/00000000-0000-0000-0000-000000000000/sessions",
    )
    for path in paths:
        assert (await account.get(path)).status_code == 404
