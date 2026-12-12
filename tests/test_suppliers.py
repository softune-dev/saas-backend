"""The public supplier form, and who may read what it collects."""

import pytest
from sqlalchemy import delete, text

from app.db import SessionLocal
from app.models import SupplierApplication

FORM = {
    "business_name": "Test Fixture Traders",
    "contact_name": "Fixture",
    "phone": "+880 1700-000000",
    "district": "Dhaka",
    "category": "Fashion",
}


async def _table_exists() -> bool:
    async with SessionLocal() as db:
        return bool(await db.scalar(text("select to_regclass('supplier_applications') is not null")))


async def test_list_is_superadmin_only(account):
    assert (await account.get("/superadmin/suppliers")).status_code == 404


async def test_bad_phone_is_refused(client):
    res = await client.post("/public/supplier-applications", json={**FORM, "phone": "12345"})
    assert res.status_code == 422


async def test_application_is_saved_with_a_clean_phone(client, monkeypatch):
    if not await _table_exists():
        pytest.skip("migration 094 has not been run")

    async def _no_mail(*args, **kwargs):
        return None

    monkeypatch.setattr("app.queue.publish", _no_mail)
    try:
        assert (await client.post("/public/supplier-applications", json=FORM)).status_code == 204
        async with SessionLocal() as db:
            phone = await db.scalar(
                text("select phone from supplier_applications where business_name = :n"),
                {"n": FORM["business_name"]},
            )
        assert phone == "01700000000"
    finally:
        async with SessionLocal() as db:
            await db.execute(
                delete(SupplierApplication).where(SupplierApplication.business_name == FORM["business_name"])
            )
            await db.commit()
