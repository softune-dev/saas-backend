"""One free month, then pay or be locked and deleted. Deletion cannot be undone,
so each rule has a test of its own.

SAFETY: these run against the live database. The sweep is only ever called with
a list of this test's own tenants, and email and media clean-up are faked.

The tests that use an account need migrations/096_free_month.sql.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, select, update

from app import free_month, free_month_sweep as sweep, free_signup, order_limit
from app.config import settings
from app.db import SessionLocal
from app.models import DeletedAccount, PaymentClaim, Tenant

DAY = timedelta(days=1)
END = datetime(2026, 3, 1, tzinfo=UTC)


# --- the rules, with no database ------------------------------------------------


def test_only_a_free_store_with_a_passed_date_is_locked():
    now = END
    assert free_month.is_locked("free", END, now)
    assert not free_month.is_locked("free", END + DAY, now)
    assert not free_month.is_locked("free", None, now)
    # A paying store keeps its old date and must never be locked by it.
    for plan in ("starter", "growth", "business", "demo"):
        assert not free_month.is_locked(plan, END - 300 * DAY, now)


def test_a_former_payer_gets_longer_before_deletion():
    assert free_month.delete_on(END, False) == END + 7 * DAY
    assert free_month.delete_on(END, True) == END + 30 * DAY


def _warned(stage: int, days_from_end: float, for_end: datetime = END) -> sweep.Warned:
    return sweep.Warned(stage, END + days_from_end * DAY, for_end)


@pytest.mark.parametrize(
    "day, paid, warned, expected",
    [
        # free month: day 23, day 27, the lock, the day before deletion
        (-7.1, False, None, None),
        (-7, False, None, "warn 1"),
        (-3, False, _warned(1, -7), "warn 2"),
        (0, False, _warned(2, -3), "warn 3"),
        (5.9, False, _warned(3, 0), None),
        (6, False, _warned(3, 0), "warn 4"),
        (6.9, False, _warned(4, 6), None),
        (7, False, _warned(4, 6), "delete"),
        # former payer: 7 days and 1 day before deletion on day 30
        (0, True, None, None),
        (23, True, None, "warn 1"),
        (29, True, _warned(1, 23), "warn 2"),
        (30, True, _warned(2, 29), "delete"),
    ],
)
def test_the_schedule(day, paid, warned, expected):
    assert sweep.next_step(END + day * DAY, END, paid, warned) == expected


def test_a_late_worker_never_skips_to_deletion():
    late = END + 100 * DAY
    assert sweep.next_step(late, END, False, None) == "warn 1"
    assert sweep.next_step(late, END, False, sweep.Warned(1, late, END)) is None
    assert sweep.next_step(late, END, False, sweep.Warned(4, late, END)) is None  # not a day old


def test_moving_the_date_voids_the_earlier_warnings():
    old = _warned(4, 6, for_end=END - 30 * DAY)
    assert sweep.next_step(END + 7 * DAY, END, False, old) == "warn 1"


async def test_a_locked_store_can_still_pay(monkeypatch):
    async def past(tenant_id):
        return datetime.now(UTC) - DAY

    monkeypatch.setattr(free_month, "deadline_of", past)
    for path in ("/auth/me", "/billing/manual-payment", "/help/tickets"):
        await free_month.ensure_unlocked(uuid.uuid4(), path)
    for path in ("/sites", "/ai/chat", "/billingx"):
        with pytest.raises(Exception) as refused:
            await free_month.ensure_unlocked(uuid.uuid4(), path)
        assert refused.value.status_code == 403
        assert refused.value.detail["code"] == "store_locked"


# --- against the database ---------------------------------------------------------


@pytest.fixture
def outbox(monkeypatch):
    sent: list[str] = []

    async def send(to, subject, html_body, text_body):
        sent.append(subject)
        return True

    monkeypatch.setattr(sweep.mailer, "send_email", send)

    async def no_clean_up(site):
        return None

    monkeypatch.setattr(sweep, "_clean_up", no_clean_up)
    return sent


async def _set_end(tenant_id: str, end: datetime) -> None:
    async with SessionLocal() as db:
        await db.execute(update(Tenant).where(Tenant.id == uuid.UUID(tenant_id)).values(free_ends_at=end))
        await db.commit()
    await free_month.forget(uuid.UUID(tenant_id))


async def _exists(tenant_id: str) -> bool:
    async with SessionLocal() as db:
        return (await db.execute(select(Tenant.id).where(Tenant.id == uuid.UUID(tenant_id)))).first() is not None


async def test_signing_up_starts_the_month(account_factory):
    acct = await account_factory("free")
    status = (await acct.get("/billing/free-month")).json()
    ends = datetime.fromisoformat(status["free_ends_at"])
    assert timedelta(days=29) < ends - datetime.now(UTC) <= timedelta(days=30)
    assert status["locked"] is False


async def test_the_lock_closes_dashboard_and_shop_and_paying_opens_them(account_factory, client):
    acct = await account_factory("free")
    async with SessionLocal() as db:
        from app.models import Site

        await db.execute(update(Site).where(Site.id == uuid.UUID(acct.site_id)).values(status="published"))
        await db.commit()
    await _set_end(acct.tenant_id, datetime.now(UTC) - DAY)

    refused = await acct.get("/sites")
    assert refused.status_code == 403 and refused.json()["detail"]["code"] == "store_locked"
    assert (await acct.get("/auth/me")).status_code == 200
    assert (await acct.get("/billing/free-month")).json()["locked"] is True
    assert (await client.get(f"/public/site/{acct.subdomain}")).status_code == 404

    async with SessionLocal() as db:
        await db.execute(update(Tenant).where(Tenant.id == uuid.UUID(acct.tenant_id)).values(plan="starter"))
        await db.commit()
    await free_month.forget(uuid.UUID(acct.tenant_id))
    assert (await acct.get("/sites")).status_code == 200


async def test_four_warnings_then_deletion_then_no_second_month(account_factory, outbox):
    acct = await account_factory("free")
    tid = uuid.UUID(acct.tenant_id)
    end = datetime.now(UTC) + 7 * DAY
    await _set_end(acct.tenant_id, end)
    try:
        for day in (-7, -3, 0, 6):
            report = await sweep.run(mode="on", tenant_ids=[tid], now=end + day * DAY)
            assert report.warned == [tid]
        assert await _exists(acct.tenant_id)
        report = await sweep.run(mode="on", tenant_ids=[tid], now=end + 7 * DAY)
        assert report.deleted == [tid] and len(outbox) == 4
        assert not await _exists(acct.tenant_id)
        async with SessionLocal() as db:
            with pytest.raises(Exception) as refused:
                await free_signup.ensure_free_month_unused(db, email=acct.email)
            assert refused.value.status_code == 409
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(DeletedAccount).where(DeletedAccount.tenant_id == tid))
            await db.commit()


async def test_a_payment_waiting_for_us_stops_everything(account_factory, outbox):
    acct = await account_factory("free")
    tid = uuid.UUID(acct.tenant_id)
    await _set_end(acct.tenant_id, datetime.now(UTC) - 100 * DAY)
    async with SessionLocal() as db:
        db.add(PaymentClaim(tenant_id=tid, kind="plan", plan="starter", months=1, amount_cents=49_900,
                            sender_number="01700000000", trx_id=uuid.uuid4().hex[:10]))
        await db.commit()
    report = await sweep.run(mode="on", tenant_ids=[tid])
    assert report.warned == [] and report.deleted == [] and outbox == []


async def test_report_and_off_change_nothing(account_factory, outbox):
    acct = await account_factory("free")
    tid = uuid.UUID(acct.tenant_id)
    await _set_end(acct.tenant_id, datetime.now(UTC) - 100 * DAY)
    assert (await sweep.run(mode="report", tenant_ids=[tid])).would == [(tid, "warn 1")]
    await sweep.run(mode="off", tenant_ids=[tid])
    assert outbox == [] and await _exists(acct.tenant_id)


@pytest.mark.parametrize("left,expected", [(timedelta(seconds=40), 40), (timedelta(days=9), None)])
async def test_a_cached_storefront_does_not_outlive_the_free_month(monkeypatch, left, expected):
    now = datetime(2026, 12, 15, 12, tzinfo=UTC)
    tenant = order_limit.TenantPlan(uuid.uuid4(), "free")
    monkeypatch.setattr(order_limit, "_now", lambda: now)

    async def load(db, tenant_id):
        return tenant

    async def still_open(db, tenant, month=None):
        return True

    monkeypatch.setattr(order_limit, "load_tenant", load)
    monkeypatch.setattr(order_limit, "is_open", still_open)

    class Db:
        async def execute(self, stmt):
            return type("R", (), {"scalar_one_or_none": lambda _: now + left})()

    _, ttl = await order_limit.storefront_flags(Db(), tenant.id)
    assert ttl == (expected or settings.cache_ttl_seconds)
