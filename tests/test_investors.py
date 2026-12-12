"""The public investor form, and who may read what it collects."""

import pytest
from sqlalchemy import delete, text

from app.db import SessionLocal
from app.models import InvestorInquiry

FORM = {
    "name": "Test Fixture Investor",
    "email": "fixture@softune-test-fixtures.dev",
    "message": "Automated test message, safe to delete.",
}


async def test_list_is_superadmin_only(account):
    assert (await account.get("/superadmin/investors")).status_code == 404


async def test_a_message_is_saved(client, monkeypatch):
    async with SessionLocal() as db:
        if not await db.scalar(text("select to_regclass('investor_inquiries') is not null")):
            pytest.skip("migration 095 has not been run")

    async def _no_mail(*args, **kwargs):
        return None

    monkeypatch.setattr("app.queue.publish", _no_mail)
    try:
        assert (await client.post("/public/investor-inquiries", json=FORM)).status_code == 204
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(InvestorInquiry).where(InvestorInquiry.name == FORM["name"]))
            await db.commit()
