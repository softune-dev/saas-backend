"""Deleting Free accounts that never added a product (app/unactivated.py).
Deletion cannot be undone, so each rule has a test of its own.

SAFETY: like test_inactivity.py, these run against the live database but only
ever through `sweep`, which insists on a list of this test's own tenants, and
email and the cache/media cleanup are faked for every test.

Needs migrations/092_unactivated.sql.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from app import inactivity, unactivated, worker
from app.config import settings
from app.db import SessionLocal
from app.models import DeletedAccount, Order, Product, Tenant, TenantUnactivated, User

DAY = timedelta(days=1)
T0 = datetime(2026, 1, 1, tzinfo=UTC)


# --- the rules, with no database ------------------------------------------------


def _warned(stage: int, on_day: float, for_activity: datetime = T0) -> unactivated.Warned:
    return unactivated.Warned(stage, T0 + on_day * DAY, for_activity)


@pytest.mark.parametrize(
    "day, warned, expected",
    [
        # signed up on day 0, never came back: deadline day 7
        (3.9, None, None),
        (4, None, "warn 1"),
        (5.9, _warned(1, 4), None),
        (6, _warned(1, 4), "warn 2"),
        (6.9, _warned(2, 6), None),  # not the deadline yet
        (7, _warned(2, 6.5), None),  # the deadline, but the final notice is not a day old
        (7.5, _warned(2, 6.5), "delete"),
        (7, _warned(2, 6), "delete"),
    ],
)
def test_the_schedule(day, warned, expected):
    assert unactivated.next_step(T0 + day * DAY, T0, T0, warned) == expected


def test_signing_in_pushes_the_deadline_out():
    came_back = T0 + 5 * DAY
    assert unactivated.deadline(T0, T0) == T0 + 7 * DAY
    assert unactivated.deadline(T0, came_back) == T0 + 12 * DAY


def test_but_never_past_three_weeks_from_sign_up():
    keeps_opening_it = T0 + 20 * DAY
    assert unactivated.deadline(T0, keeps_opening_it) == T0 + 21 * DAY
    assert unactivated.deadline(T0, T0 + 200 * DAY) == T0 + 21 * DAY


def test_any_activity_voids_the_earlier_warnings():
    came_back = T0 + 5 * DAY
    old = _warned(2, 6, for_activity=T0)
    # The deadline moved to day 12, and the warnings were for the old one.
    assert unactivated.next_step(T0 + 7.5 * DAY, T0, came_back, old) is None
    assert unactivated.next_step(T0 + 9 * DAY, T0, came_back, old) == "warn 1"


def test_a_worker_that_was_down_does_not_squeeze_the_warnings_together():
    late = T0 + 30 * DAY
    assert unactivated.next_step(late, T0, T0, None) == "warn 1"
    assert unactivated.next_step(late + 0.5 * DAY, T0, T0, _warned(1, 30)) is None
    assert unactivated.next_step(late + 1 * DAY, T0, T0, _warned(1, 30)) == "warn 2"
    assert unactivated.next_step(late + 1.5 * DAY, T0, T0, _warned(2, 31)) is None


def test_deletion_needs_both_warnings():
    assert unactivated.next_step(T0 + 400 * DAY, T0, T0, _warned(1, 390)) == "warn 2"
    assert unactivated.next_step(T0 + 400 * DAY, T0, T0, None) == "warn 1"


def test_the_numbers_are_the_ones_promised():
    assert (unactivated.GRACE, unactivated.CAP) == (7 * DAY, 21 * DAY)
    assert unactivated.MAX_DELETIONS == 20


def test_the_job_is_off_unless_the_server_says_otherwise():
    assert type(settings).model_fields["unactivated_deletion"].default == "off"
    assert hasattr(worker, "unactivated_loop")


# --- the job, on this test's own tenants -----------------------------------------


class Outbox:
    def __init__(self):
        self.sent: list[tuple[str, str]] = []
        self.works = True

    async def __call__(self, to, subject, html_body, text_body, *a, **kw):
        if self.works:
            self.sent.append((to, subject))
        return self.works


@pytest.fixture
def outbox(monkeypatch):
    box = Outbox()
    monkeypatch.setattr(unactivated.mailer, "send_email", box)
    return box


@pytest.fixture(autouse=True)
def cleaned(monkeypatch):
    """Nothing outside the database is touched: records what would have been."""
    calls: list[uuid.UUID] = []

    async def fake(site):
        calls.append(site.tenant_id)

    monkeypatch.setattr(inactivity, "_clean_up", fake)
    return calls


async def _created(account) -> datetime:
    async with SessionLocal() as db:
        return (await db.execute(select(Tenant.created_at).where(Tenant.id == uuid.UUID(account.tenant_id)))).scalar_one()


async def sweep(accounts, *, days: float, mode: str = "on") -> unactivated.Report:
    """The ONLY way these tests run the job: always limited to their tenants.
    `days` is how long after sign-up the run happens (plus five minutes, because
    accounts made one after another sign up a few seconds apart)."""
    assert accounts, "a sweep in tests must name its tenants"
    ids = [uuid.UUID(a.tenant_id) for a in accounts]
    return await unactivated.run(mode=mode, tenant_ids=ids, now=await _created(accounts[0]) + days * DAY + timedelta(minutes=5))


async def _exists(account) -> bool:
    async with SessionLocal() as db:
        return await db.get(Tenant, uuid.UUID(account.tenant_id)) is not None


async def _stage(account) -> int:
    async with SessionLocal() as db:
        row = await db.get(TenantUnactivated, uuid.UUID(account.tenant_id))
        return row.stage if row else 0


async def test_two_warnings_then_deletion(account_factory, outbox, cleaned):
    acct = await account_factory("free")

    for day, stage in ((4, 1), (6, 2)):
        report = await sweep([acct], days=day)
        assert report.warned == [uuid.UUID(acct.tenant_id)] and report.deleted == []
        assert await _stage(acct) == stage and await _exists(acct)

    report = await sweep([acct], days=7.5)

    assert report.deleted == [uuid.UUID(acct.tenant_id)]
    assert not await _exists(acct)
    assert cleaned == [uuid.UUID(acct.tenant_id)]
    assert len(outbox.sent) == 2
    assert outbox.sent[1][1].startswith("Last chance")
    async with SessionLocal() as db:
        kept = (await db.execute(select(DeletedAccount.reason).where(DeletedAccount.tenant_id == uuid.UUID(acct.tenant_id)))).scalars().all()
    assert kept == ["unactivated"]


async def test_report_mode_only_reports(account_factory, outbox):
    acct = await account_factory("free")

    report = await sweep([acct], days=4, mode="report")

    assert report.would == [(uuid.UUID(acct.tenant_id), "warn 1")]
    assert outbox.sent == [] and await _stage(acct) == 0


async def test_the_job_does_nothing_when_off(account_factory, outbox):
    acct = await account_factory("free")

    report = await sweep([acct], days=60, mode="off")

    assert (report.warned, report.deleted, outbox.sent) == ([], [], [])


async def test_a_warning_that_fails_to_send_does_not_count(account_factory, outbox):
    acct = await account_factory("free")
    outbox.works = False

    for day in (4, 6, 8, 30):
        report = await sweep([acct], days=day)
        assert report.warned == [] and report.deleted == []

    assert await _stage(acct) == 0 and await _exists(acct)


async def test_one_product_saves_the_account(account_factory, outbox):
    acct = await account_factory("free")
    for day in (4, 6):
        await sweep([acct], days=day)
    async with SessionLocal() as db:
        db.add(Product(
            tenant_id=uuid.UUID(acct.tenant_id), site_id=uuid.UUID(acct.site_id),
            name="First", slug="first", price_cents=10_000, currency="BDT",
        ))
        await db.commit()

    report = await sweep([acct], days=8)

    assert report.deleted == [] and await _exists(acct)


async def test_an_order_saves_the_account(account_factory, outbox):
    acct = await account_factory("free")
    tid = uuid.UUID(acct.tenant_id)
    # No product, but the store is somehow taking orders: not "never activated".
    async with SessionLocal() as db:
        db.add(Order(tenant_id=tid, site_id=uuid.UUID(acct.site_id), order_number="T-1"))
        await db.commit()

    report = await sweep([acct], days=30)

    assert (report.warned, report.deleted, outbox.sent) == ([], [], [])


async def test_signing_in_after_the_warning_voids_it(account_factory, outbox):
    acct = await account_factory("free")
    created = await _created(acct)
    for day in (4, 6):
        await sweep([acct], days=day)
    async with SessionLocal() as db:
        await db.execute(update(Tenant).where(Tenant.id == uuid.UUID(acct.tenant_id)).values(last_active_at=created + 6.5 * DAY))
        await db.commit()

    report = await sweep([acct], days=8)

    # Back on day 6.5, so the deadline is day 13.5 and the old warnings are void.
    assert report.deleted == [] and report.warned == [] and await _exists(acct)


async def test_keeping_the_dashboard_open_never_saves_an_empty_account(account_factory, outbox):
    acct = await account_factory("free")
    created = await _created(acct)
    async with SessionLocal() as db:
        await db.execute(update(Tenant).where(Tenant.id == uuid.UUID(acct.tenant_id)).values(last_active_at=created + 20 * DAY))
        await db.commit()

    # Active on day 20, which would allow day 27, but day 21 is the hard stop.
    assert (await sweep([acct], days=18)).warned == [uuid.UUID(acct.tenant_id)]
    assert (await sweep([acct], days=20)).warned == [uuid.UUID(acct.tenant_id)]
    assert await _stage(acct) == 2
    report = await sweep([acct], days=21.2)
    assert report.deleted == [uuid.UUID(acct.tenant_id)]


@pytest.mark.parametrize("plan", ["starter", "growth", "business", "demo", "trial"])
async def test_only_free_accounts_are_ever_touched(account_factory, outbox, plan):
    acct = await account_factory(plan)

    report = await sweep([acct], days=500)

    assert (report.warned, report.deleted, outbox.sent) == ([], [], [])
    assert await _exists(acct)


async def test_a_superadmin_account_is_never_touched(account_factory, outbox):
    acct = await account_factory("free")
    async with SessionLocal() as db:
        await db.execute(update(User).where(User.tenant_id == uuid.UUID(acct.tenant_id)).values(is_superadmin=True))
        await db.commit()

    report = await sweep([acct], days=500)

    assert (report.warned, report.deleted, outbox.sent) == ([], [], [])


async def test_a_run_that_wants_too_many_deletions_deletes_none(account_factory, outbox, monkeypatch):
    accounts = [await account_factory("free") for _ in range(3)]
    monkeypatch.setattr(unactivated, "MAX_DELETIONS", 2)
    alerted = []

    async def fake_alert(count, now):
        alerted.append(count)

    monkeypatch.setattr(inactivity, "_alert_capped", fake_alert)
    for day in (4, 6):
        await sweep(accounts, days=day)

    report = await sweep(accounts, days=8)

    assert report.capped and report.deleted == [] and alerted == [3]
    for acct in accounts:
        assert await _exists(acct)
