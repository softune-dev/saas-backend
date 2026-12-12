"""Maintenance switches (app/maintenance.py, migrations/093).

The public read must work with or without the migration. The switching tests
need migration 093 and skip themselves until it has run, so they never fail a
fresh checkout for a table that simply is not there yet.
"""

import pytest
from sqlalchemy import select, update

from app import maintenance
from app.db import SessionLocal
from app.models import PlatformStatus


async def _table_ready() -> bool:
    try:
        async with SessionLocal() as db:
            rows = (await db.execute(select(PlatformStatus.key))).scalars().all()
        return {"dashboard", "ai"} <= set(rows)
    except Exception:  # noqa: BLE001
        return False


async def _set_ai(enabled: bool, message: str = "") -> None:
    async with SessionLocal() as db:
        await db.execute(update(PlatformStatus).where(PlatformStatus.key == "ai").values(enabled=enabled, message_en=message))
        await db.commit()
    await maintenance.forget()


async def test_public_status_is_open_and_never_errors(client):
    response = await client.get("/platform/status")
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"dashboard", "ai"}
    assert set(body["ai"]) == {"enabled", "message_en", "message_bn", "back_at"}


async def test_switch_endpoints_are_superadmin_only(account):
    assert (await account.get("/superadmin/maintenance")).status_code == 404
    body = {"enabled": True, "message_en": "x", "message_bn": "", "back_at": None}
    assert (await account.client.put("/superadmin/maintenance/ai", json=body, headers=account.headers)).status_code == 404


async def test_ai_routes_answer_503_with_the_message_while_in_maintenance(account):
    if not await _table_ready():
        pytest.skip("migration 093 not run yet")
    try:
        await _set_ai(True, "Back at noon")
        response = await account.get("/ai/images/presets")
        assert response.status_code == 503
        assert response.json()["detail"] == "Back at noon"
    finally:
        await _set_ai(False, "")
    assert (await account.get("/ai/images/presets")).status_code == 200
