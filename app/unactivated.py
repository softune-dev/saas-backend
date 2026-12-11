"""Free accounts that never added a product get 7 days, not 30.

Most sign-ups that go nowhere are people who opened the dashboard once and left.
An empty store costs almost nothing to serve (the template containers are
shared), but it clutters the database, the contact list and the live domain, so
it is removed sooner than a store that has real content. The 30-day rule for
everything else stays in app/inactivity.py.

The clock: the account has GRACE (7 days) from sign-up, and signing in again
pushes the deadline out by another GRACE, but never past CAP (21 days) from
sign-up. Without the cap, someone who just keeps opening the dashboard would
never be removed, which is the case this rule exists for.

Warnings: one 3 days before the deadline, a final one 1 day before, deletion at
the deadline and at least 24 hours after the final warning. Like inactivity.py,
every doubt resolves to "keep it": the DELETE re-checks everything itself, a
warning counts only if the email really went out, and a run that wants to delete
many accounts deletes none.

UNACTIVATED_DELETION (app/config.py) is off, report or on, like the 30-day job.
"""

import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import Delete, delete, exists, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app import account_archive, contacts, inactivity, mailer
from app.config import settings
from app.db import SessionLocal
from app.models import Order, Product, Site, Tenant, TenantUnactivated, User

log = logging.getLogger(__name__)

GRACE = timedelta(days=7)
CAP = timedelta(days=21)
# How long before the deadline each warning goes out.
FIRST_WARNING = timedelta(days=3)
FINAL_WARNING = timedelta(days=1)
# If the worker was down, the final warning moves later; they are never squeezed
# into the same run.
MIN_GAP = timedelta(days=1)
FINAL_NOTICE = timedelta(hours=24)
MODES = inactivity.MODES
# Same reasoning as inactivity.MAX_DELETIONS: a spike means a bug, not people.
MAX_DELETIONS = inactivity.MAX_DELETIONS


@dataclass(frozen=True)
class Warned:
    stage: int
    at: datetime
    for_activity: datetime


@dataclass
class Report:
    warned: list[uuid.UUID] = field(default_factory=list)
    deleted: list[uuid.UUID] = field(default_factory=list)
    would: list[tuple[uuid.UUID, str]] = field(default_factory=list)
    capped: bool = False


def deadline(created_at: datetime, last_active_at: datetime | None) -> datetime:
    """When this account is removed if it still has no product. Signing in
    moves it later, up to CAP after sign-up."""
    seen = max(created_at, last_active_at) if last_active_at else created_at
    return min(seen + GRACE, created_at + CAP)


def next_step(
    now: datetime, created_at: datetime, last_active_at: datetime | None, warned: Warned | None
) -> str | None:
    """What is due for one eligible account: "warn 1", "warn 2", "delete" or
    nothing. One step at a time, whatever the delay."""
    due = deadline(created_at, last_active_at)
    # A warning counted before the latest activity is void: the deadline moved.
    stage = warned.stage if warned and warned.for_activity == last_active_at else 0

    if stage == 0:
        return "warn 1" if now >= due - FIRST_WARNING else None
    since = now - warned.at
    if stage == 1:
        return "warn 2" if now >= due - FINAL_WARNING and since >= MIN_GAP else None
    return "delete" if now >= due and since >= FINAL_NOTICE else None


def _eligible() -> tuple:
    """An ordinary Free account (inactivity's rules) with nothing in the store."""
    return (
        *inactivity._eligible(),
        ~exists().where(Product.tenant_id == Tenant.id),
        ~exists().where(Order.tenant_id == Tenant.id),
    )


def delete_unactivated_stmt(tenant_id: uuid.UUID, seen_activity: datetime | None, now: datetime) -> Delete:
    """Re-checks everything inside the DELETE. Between choosing an account and
    deleting it, its owner may log in, add a product, or pay."""
    return (
        delete(Tenant)
        .where(
            Tenant.id == tenant_id,
            *_eligible(),
            Tenant.last_active_at == seen_activity,
            # Never younger than the shortest possible deadline.
            Tenant.created_at <= now - GRACE,
            exists().where(
                TenantUnactivated.tenant_id == Tenant.id,
                TenantUnactivated.stage == 2,
                TenantUnactivated.warned_for == Tenant.last_active_at,
                TenantUnactivated.warned_at <= now - FINAL_NOTICE,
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
    mode = (mode or settings.unactivated_deletion or "off").strip().lower()
    report = Report()
    if mode not in MODES:
        log.error("UNACTIVATED_DELETION=%r is not one of %s; doing nothing", mode, MODES)
        return report
    if mode == "off":
        return report
    now = now or datetime.now(UTC)

    async with SessionLocal() as db:
        stmt = select(Tenant.id, Tenant.created_at, Tenant.last_active_at).where(
            *_eligible(), Tenant.created_at <= now - (GRACE - FIRST_WARNING)
        )
        if tenant_ids is not None:
            stmt = stmt.where(Tenant.id.in_(tenant_ids))
        accounts = (await db.execute(stmt)).all()
        if not accounts:
            return report
        ids = [a.id for a in accounts]
        # Someone who paid once follows the longer rule in app/inactivity.py.
        paid = await contacts.paid_before(db, ids)
        rows = (await db.execute(select(TenantUnactivated).where(TenantUnactivated.tenant_id.in_(ids)))).scalars()
        states = {r.tenant_id: Warned(r.stage, r.warned_at, r.warned_for) for r in rows}

    steps = []
    for a in accounts:
        if a.id in paid:
            continue
        step = next_step(now, a.created_at, a.last_active_at, states.get(a.id))
        if step:
            steps.append((a.id, a.created_at, a.last_active_at, step))

    if mode == "report":
        for tenant_id, created_at, last_active, step in steps:
            report.would.append((tenant_id, step))
            log.info(
                "unactivated (report only): tenant %s, signed up %d days ago, deadline %s: would %s",
                tenant_id, (now - created_at).days, deadline(created_at, last_active).date(), step,
            )
        return report

    for tenant_id, created_at, last_active, step in steps:
        if step != "delete" and await _warn(tenant_id, created_at, last_active, int(step.split()[1]), now):
            report.warned.append(tenant_id)

    doomed = [(t, last) for t, _, last, step in steps if step == "delete"]
    if len(doomed) > MAX_DELETIONS:
        report.capped = True
        await inactivity._alert_capped(len(doomed), now)
    elif doomed:
        report.deleted = await _delete(doomed, now)
    return report


async def _warn(
    tenant_id: uuid.UUID, created_at: datetime, seen_activity: datetime | None, number: int, now: datetime
) -> bool:
    """Sends one warning and records it only if the email really went out. An
    owner we cannot email is therefore never deleted."""
    async with SessionLocal() as db:
        # Still the same empty account? Earlier emails in this run took time.
        still = await db.execute(
            select(Tenant.id).where(Tenant.id == tenant_id, *_eligible(), Tenant.last_active_at == seen_activity)
        )
        if still.scalar_one_or_none() is None:
            return False
        owner = (
            await db.execute(select(User).where(User.tenant_id == tenant_id, User.role == "owner"))
        ).scalars().first()
        if owner is None:
            return False
        email, name = owner.email, owner.full_name

    # The date we can promise: never sooner than the rules allow from today.
    due = deadline(created_at, seen_activity)
    earliest = now + FINAL_NOTICE + (MIN_GAP if number == 1 else timedelta(0))
    delete_on = max(due, earliest)

    subject, html_body, text_body = mailer.unactivated_warning_email(
        name, number=number, delete_on=delete_on.strftime("%d %b %Y")
    )
    if not await mailer.send_email(email, subject, html_body, text_body):
        log.warning("unactivated warning %d for tenant %s was not sent; will retry", number, tenant_id)
        return False

    async with SessionLocal() as db:
        values = {"stage": number, "warned_at": now, "warned_for": seen_activity}
        await db.execute(
            pg_insert(TenantUnactivated)
            .values(tenant_id=tenant_id, **values)
            .on_conflict_do_update(index_elements=[TenantUnactivated.tenant_id], set_=values)
        )
        await db.commit()
    log.info("unactivated: sent warning %d to tenant %s", number, tenant_id)
    return True


async def _delete(doomed: list[tuple[uuid.UUID, datetime | None]], now: datetime) -> list[uuid.UUID]:
    ids = [t for t, _ in doomed]
    async with SessionLocal() as db:
        # Read hostnames before the cascade: afterwards there is nothing to read.
        sites = (await db.execute(select(Site).where(Site.tenant_id.in_(ids)))).scalars().all()
        # The owners are saved to Contacts FIRST. If that fails, nobody is
        # deleted this round.
        try:
            await contacts.upsert_tenants(db, ids, deleted=True)
        except Exception:  # noqa: BLE001
            await db.rollback()
            log.exception("unactivated: couldn't save contacts; nothing deleted this run")
            return []
    deleted: list[uuid.UUID] = []
    for tenant_id, seen_activity in doomed:
        # One transaction each: the record and the deletion happen together or
        # not at all.
        async with SessionLocal() as db:
            try:
                await account_archive.archive(db, tenant_id, "unactivated")
                gone = (await db.execute(delete_unactivated_stmt(tenant_id, seen_activity, now))).scalar_one_or_none()
                if gone is None:
                    await db.rollback()
                    continue
                await db.commit()
                deleted.append(gone)
            except Exception:  # noqa: BLE001 - this one is kept; the others go on
                await db.rollback()
                log.exception("unactivated: couldn't archive and delete tenant %s; kept", tenant_id)

    if deleted:
        log.info("unactivated: deleted %d empty free tenant(s): %s", len(deleted), deleted)
    for site in sites:
        # A spared tenant is live: its media and domains stay.
        if site.tenant_id in deleted:
            await inactivity._clean_up(site)
    return deleted
