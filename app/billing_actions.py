"""Shared plan-upgrade logic used by both a human (Superadmin's manual plan
change / confirm-renewal actions in app/api/superadmin.py) and the automated
bKash/bank SMS webhook (app/api/public.py's bkash_sms_webhook). Keeping this
in one place means an auto-verified payment produces exactly the same
tenant/invoice state a person clicking the button in Superadmin would have
produced — not a second, slightly-different code path.
"""

import calendar
import logging
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import cache, crud, free_month, invoices as invoices_module, plan_lapse, plans, queue
from app.db import SessionLocal
from app.models import Invoice, Site, Tenant

log = logging.getLogger(__name__)


async def refresh_storefronts(tenant_id) -> None:
    """Call after ANY write to tenant.plan. The public site config and the
    assistant index are cached per host and now depend on the plan (Free hides
    tracking ids and gateways), so a cached copy from the old plan must not be
    served until the TTL runs out. Every site of the tenant, since the plan is
    per tenant. Best-effort: a cache or queue hiccup must never fail a plan
    change that is already saved. Its own session, because a failed read here
    would need a rollback, and that expires every row the caller still has to
    read for its confirmation email."""
    try:
        # A locked dashboard must open the moment the plan changes.
        await free_month.forget(tenant_id)
        async with SessionLocal() as own:
            sites, _ = await crud.list_scoped(own, Site, tenant_id)
        for site in sites:
            await cache.invalidate_site(site.subdomain, site.custom_domain)
            await queue.publish(queue.JOB_REVALIDATE_SITE, {"site_id": str(site.id)})
    except Exception:
        log.exception("plan change: could not refresh the stores of tenant %s", tenant_id)


async def lock_tenant(db: AsyncSession, tenant_id) -> Tenant | None:
    """The tenant, read again with its row locked until the next commit.

    Every change of plan or renewal date goes through this. Without it a payment
    verified while the worker drops the tenant to Free compares against the plan
    it loaded earlier, sees "no change", and leaves a merchant who just paid on
    Free; and two payments verified together would both extend the same date,
    losing one. NO KEY UPDATE, so shoppers' orders are not held up."""
    return (
        await db.execute(
            select(Tenant)
            .where(Tenant.id == tenant_id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


def add_months(dt: datetime, months: int) -> datetime:
    """Advances by calendar months, keeping the day of the month where possible
    (Jan 31 + 1 month -> Feb 28/29, not Mar 3). One jump, not month by month:
    Jan 31 + 3 must be Apr 30, not Apr 28. See migrations/065's docstring on
    why a naive +30 days drifts."""
    index = dt.year * 12 + dt.month - 1 + months
    year, month = index // 12, index % 12 + 1
    day = min(dt.day, calendar.monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


def next_renewal(
    old_plan: str,
    renews_at: datetime | None,
    now: datetime,
    *,
    new_plan: str | None = None,
    months: int = 1,
) -> datetime:
    """The next renewal date, given the plan the tenant had BEFORE this payment.

    Moving between two paid plans with time left: the unused time is worth
    what it was paid for, so it is turned into time on the new plan at the
    ratio of the two monthly prices. Carrying it over one to one would let a
    year of Starter plus one month of Business buy thirteen months of Business.

    A paying tenant staying on its plan advances from its own date, never from
    "today", so paying a few days late doesn't move the due day (migrations/065).
    A tenant that was not on a paid plan (free after a lapse, trial, demo) may
    still carry a date from an earlier paid period: advancing that would charge
    them for months they did not have, and leave them overdue, then locked out,
    right after paying. They start from now. A date still in the future is time
    already paid for and is kept.
    """
    if renews_at is None or (old_plan not in plans.PAID_PLANS and renews_at < now):
        return add_months(now, months)
    changing = new_plan is not None and new_plan != old_plan
    if changing and old_plan in plans.PAID_PLANS and new_plan in plans.PAID_PLANS and renews_at > now:
        unused = (renews_at - now) * plans.period_price(old_plan) // plans.period_price(new_plan)
        return add_months(now, months) + unused
    return add_months(renews_at, months)


async def apply_paid_plan(
    db: AsyncSession, tenant: Tenant, plan: str, *, months: int = 1, amount_cents: int | None = None
) -> Invoice:
    """Puts a tenant onto a paid plan and issues the invoice for it — covers
    both a first-time purchase/upgrade (different plan, or coming off
    trial/demo) and a same-plan renewal, same as
    app/api/superadmin.py's update_tenant + confirm_plan_renewal do by hand.

    The renewal date is next_renewal's decision. `amount_cents` is what was
    really paid (the claim's own amount), so an invoice can't change because a
    price did between submitting and confirming.
    """
    tenant = await lock_tenant(db, tenant.id)
    now = datetime.now(UTC)
    tenant.plan_renews_at = next_renewal(
        tenant.plan, tenant.plan_renews_at, now, new_plan=plan, months=months
    )
    tenant.plan = plan
    tenant.plan_months = months
    tenant.plan_lapsed_at = None
    tenant.plan_renewal_reminded_at = None
    tenant.plan_overdue_notified_at = None
    tenant.plan_overdue_since = None
    tenant.plan_deletion_warned_at = None
    if tenant.status == "payment_overdue":
        tenant.status = "active"
    tenant = await crud.save(db, tenant)
    # First thing after the plan is saved: a failure below must not leave a paid
    # store with products hidden.
    await plan_lapse.restore(tenant.id)

    invoice = Invoice(
        tenant_id=tenant.id,
        invoice_number=await crud.next_invoice_number(db, tenant.id),
        plan=tenant.plan,
        amount_cents=plans.period_price(plan, months) if amount_cents is None else amount_cents,
        months=months,
        currency="BDT",
        period_label=invoices_module.period_label(now, months),
        tenant_business_snapshot=tenant.business,
    )
    await crud.save(db, invoice)
    await queue.publish(queue.JOB_GENERATE_INVOICE_PDF, {"invoice_id": str(invoice.id)})
    await refresh_storefronts(tenant.id)
    return invoice
