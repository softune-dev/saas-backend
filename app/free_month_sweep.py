"""Warns, then deletes, stores that stayed locked after the free month.

Deletion cannot be undone, so every doubt resolves to "keep it": the DELETE
re-checks everything itself, a warning counts only if the email really went
out, a payment waiting for confirmation stops everything, and a run that wants
to delete many stores deletes none.

FREE_MONTH_DELETION (app/config.py) is off, report or on. It exists because a
developer's worker talks to the live database. Locking does not depend on it
(app/free_month.py).
"""

import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from fastapi.concurrency import run_in_threadpool
from sqlalchemy import Delete, delete, exists, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import account_archive, cache, contacts, free_month, free_month_mail, mailer, media
from app.config import settings
from app.db import SessionLocal
from app.models import PaymentClaim, Site, Tenant, TenantFreeMonthWarning, User

log = logging.getLogger(__name__)

# If the worker was down, warnings move later. They are never squeezed together.
MIN_GAP = timedelta(days=1)
FINAL_NOTICE = timedelta(hours=24)
# More than this at once looks like a bug, not an ad campaign's worth of people.
MAX_DELETIONS = 50
MODES = ("off", "report", "on")

_alerted_on = None  # the day the owner was last told a run was stopped


@dataclass(frozen=True)
class Warned:
    stage: int
    at: datetime
    for_end: datetime


@dataclass
class Report:
    warned: list[uuid.UUID] = field(default_factory=list)
    deleted: list[uuid.UUID] = field(default_factory=list)
    # Filled in report mode: (tenant, "warn 1" ... "delete").
    would: list[tuple[uuid.UUID, str]] = field(default_factory=list)
    capped: bool = False


def schedule(free_ends_at: datetime, paid_before: bool) -> list[datetime]:
    """When each warning falls due. A former payer hears of the lock from the
    lapse email (app/plan_lapse.py), so their warnings are only about deletion."""
    gone = free_month.delete_on(free_ends_at, paid_before)
    if paid_before:
        return [gone - timedelta(days=7), gone - timedelta(days=1)]
    return [
        free_ends_at - timedelta(days=7),
        free_ends_at - timedelta(days=3),
        free_ends_at,
        gone - timedelta(days=1),
    ]


def next_step(now: datetime, free_ends_at: datetime, paid_before: bool, warned: Warned | None) -> str | None:
    """What is due for one eligible store: "warn N", "delete" or nothing. One
    step at a time, whatever the delay."""
    due = schedule(free_ends_at, paid_before)
    # Warnings for an earlier end date are void: the date was moved.
    stage = warned.stage if warned and warned.for_end == free_ends_at else 0
    if stage < len(due):
        spaced = stage == 0 or now - warned.at >= MIN_GAP
        return f"warn {stage + 1}" if now >= due[stage] and spaced else None
    ready = now >= free_month.delete_on(free_ends_at, paid_before) and now - warned.at >= FINAL_NOTICE
    return "delete" if ready else None


def _eligible() -> tuple:
    """Only an ordinary Free store with a date and nothing waiting on us."""
    return (
        Tenant.plan == "free",
        Tenant.status == "active",
        Tenant.free_ends_at.is_not(None),
        ~exists().where(User.tenant_id == Tenant.id, User.is_superadmin.is_(True)),
        # Money sent and not yet confirmed.
        ~exists().where(PaymentClaim.tenant_id == Tenant.id, PaymentClaim.status == "pending"),
    )


def delete_expired_stmt(tenant_id: uuid.UUID, seen_end: datetime, paid_before: bool, now: datetime) -> Delete:
    """Re-checks everything inside the DELETE. Between choosing a store and
    deleting it, its owner may pay, send a claim, or be given more time."""
    lock = free_month.PAID_LOCK_PERIOD if paid_before else free_month.LOCK_PERIOD
    return (
        delete(Tenant)
        .where(
            Tenant.id == tenant_id,
            *_eligible(),
            Tenant.free_ends_at == seen_end,
            Tenant.free_ends_at <= now - lock,
            exists().where(
                TenantFreeMonthWarning.tenant_id == Tenant.id,
                TenantFreeMonthWarning.stage == len(schedule(seen_end, paid_before)),
                TenantFreeMonthWarning.warned_for == Tenant.free_ends_at,
                TenantFreeMonthWarning.warned_at <= now - FINAL_NOTICE,
            ),
        )
        .returning(Tenant.id)
        .execution_options(synchronize_session=False)
    )


async def run(
    *, mode: str | None = None, tenant_ids: list[uuid.UUID] | None = None, now: datetime | None = None
) -> Report:
    """One pass. `tenant_ids` limits it to those accounts (an empty list means
    none); tests always pass it, so they cannot touch a real store."""
    mode = (mode or settings.free_month_deletion or "off").strip().lower()
    report = Report()
    if mode not in MODES:
        log.error("FREE_MONTH_DELETION=%r is not one of %s; doing nothing", mode, MODES)
        return report
    if mode == "off":
        return report
    now = now or datetime.now(UTC)

    async with SessionLocal() as db:
        stmt = select(Tenant.id, Tenant.free_ends_at).where(*_eligible())
        if tenant_ids is not None:
            stmt = stmt.where(Tenant.id.in_(tenant_ids))
        accounts = (await db.execute(stmt)).all()
        if not accounts:
            return report
        ids = [a.id for a in accounts]
        paid = await contacts.paid_before(db, ids)
        rows = (
            await db.execute(select(TenantFreeMonthWarning).where(TenantFreeMonthWarning.tenant_id.in_(ids)))
        ).scalars()
        states = {r.tenant_id: Warned(r.stage, r.warned_at, r.warned_for) for r in rows}

    steps = []
    for account in accounts:
        step = next_step(now, account.free_ends_at, account.id in paid, states.get(account.id))
        if step:
            steps.append((account.id, account.free_ends_at, account.id in paid, step))

    if mode == "report":
        # Every deadline, not only what is due today: on launch day nothing is
        # due, and the owner reads this before switching deletion on.
        due_now = {t: step for t, _, _, step in steps}
        for account in sorted(accounts, key=lambda a: a.free_ends_at):
            log.info(
                "free month (report only): tenant %s ends %s, deletes %s%s",
                account.id,
                account.free_ends_at.date(),
                free_month.delete_on(account.free_ends_at, account.id in paid).date(),
                f", would {due_now[account.id]} now" if account.id in due_now else "",
            )
        report.would = list(due_now.items())
        return report

    for tenant_id, ends, paid_before, step in steps:
        if step != "delete" and await _warn(tenant_id, ends, paid_before, int(step.split()[1]), now):
            report.warned.append(tenant_id)

    doomed = [(t, e, p) for t, e, p, step in steps if step == "delete"]
    if len(doomed) > MAX_DELETIONS:
        report.capped = True
        await _alert_capped(len(doomed), now)
    elif doomed:
        report.deleted = await _delete(doomed, now)
    return report


async def _still_eligible(db: AsyncSession, tenant_id: uuid.UUID, seen_end: datetime) -> bool:
    found = await db.execute(
        select(Tenant.id).where(Tenant.id == tenant_id, *_eligible(), Tenant.free_ends_at == seen_end)
    )
    return found.scalar_one_or_none() is not None


async def _warn(tenant_id: uuid.UUID, ends: datetime, paid_before: bool, number: int, now: datetime) -> bool:
    """Sends one warning and records it only if the email really went out. An
    owner we cannot email is therefore never deleted."""
    async with SessionLocal() as db:
        # Earlier emails in this run took time.
        if not await _still_eligible(db, tenant_id, ends):
            return False
        owner = (
            await db.execute(select(User).where(User.tenant_id == tenant_id, User.role == "owner"))
        ).scalars().first()
        if owner is None:
            return False
        email, name = owner.email, owner.full_name

    # The date we can promise: never sooner than the rules allow from today.
    left = len(schedule(ends, paid_before)) - number
    delete_on = max(free_month.delete_on(ends, paid_before), now + FINAL_NOTICE + MIN_GAP * left)
    subject, html_body, text_body = free_month_mail.warning_email(
        name,
        locked=ends <= now,
        locks_on=ends.strftime("%d %b %Y"),
        delete_on=delete_on.strftime("%d %b %Y"),
    )
    if not await mailer.send_email(email, subject, html_body, text_body):
        log.warning("free month warning %d for tenant %s was not sent; will retry", number, tenant_id)
        return False

    async with SessionLocal() as db:
        values = {"stage": number, "warned_at": now, "warned_for": ends}
        await db.execute(
            pg_insert(TenantFreeMonthWarning)
            .values(tenant_id=tenant_id, **values)
            .on_conflict_do_update(index_elements=[TenantFreeMonthWarning.tenant_id], set_=values)
        )
        await db.commit()
    log.info("free month: sent warning %d to tenant %s", number, tenant_id)
    return True


async def _delete(doomed: list[tuple[uuid.UUID, datetime, bool]], now: datetime) -> list[uuid.UUID]:
    ids = [t for t, _, _ in doomed]
    async with SessionLocal() as db:
        # Read hostnames before the cascade: afterwards there is nothing to read.
        sites = (await db.execute(select(Site).where(Site.tenant_id.in_(ids)))).scalars().all()
        # The owners are saved to Contacts FIRST. If that fails, nobody is
        # deleted this round.
        try:
            await contacts.upsert_tenants(db, ids, deleted=True)
        except Exception:  # noqa: BLE001
            await db.rollback()
            log.exception("free month: couldn't save contacts; nothing deleted this run")
            return []

    deleted: list[uuid.UUID] = []
    for tenant_id, ends, paid_before in doomed:
        # One transaction each: the record and the deletion happen together or
        # not at all. The reason also blocks a second free month
        # (app/free_signup.py).
        async with SessionLocal() as db:
            try:
                await account_archive.archive(db, tenant_id, "free_expired")
                gone = (
                    await db.execute(delete_expired_stmt(tenant_id, ends, paid_before, now))
                ).scalar_one_or_none()
                if gone is None:
                    await db.rollback()
                    continue
                await db.commit()
                deleted.append(gone)
            except Exception:  # noqa: BLE001 - this one is kept; the others go on
                await db.rollback()
                log.exception("free month: couldn't archive and delete tenant %s; kept", tenant_id)

    if deleted:
        log.info("free month: deleted %d unpaid store(s): %s", len(deleted), deleted)
    for site in sites:
        # A spared tenant is live: its media and domains stay.
        if site.tenant_id in deleted:
            await _clean_up(site)
    return deleted


async def _clean_up(site: Site) -> None:
    """What the database cascade cannot reach: cache and media."""
    await cache.invalidate_site(site.subdomain, site.custom_domain)
    await run_in_threadpool(media.delete_site_folder, site.subdomain)


async def _alert_capped(count: int, now: datetime) -> None:
    """Tells the owner a run was stopped, at most once a day."""
    global _alerted_on
    log.error("free month: %d stores due for deletion (limit %d); deleted NONE", count, MAX_DELETIONS)
    if _alerted_on == now.date():
        return
    subject, html_body, text_body = free_month_mail.run_stopped_email(count, MAX_DELETIONS)
    if await mailer.send_email(settings.billing_notify_email, subject, html_body, text_body):
        _alerted_on = now.date()
