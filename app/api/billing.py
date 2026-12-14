"""Invoices — read-only from the dashboard's own tenant. Nothing here
creates an invoice; that only happens at trial start (app/api/trial.py) or
a manual plan change (app/api/superadmin.py) — see migrations/053's own
docstring on why invoices are event-triggered, not a recurring billing job.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import contacts, crud, free_month, invoices as invoices_module, mailer, plans
from app.config import settings
from app.db import get_db
from app.models import Invoice, PaymentClaim, Site, Tenant, User
from app.schemas import FreeMonthOut, InvoiceOut, ManualPaymentSubmit, Page
from app.security import CurrentUser

router = APIRouter(prefix="/billing", tags=["billing"])
DB = Annotated[AsyncSession, Depends(get_db)]


@router.get("/free-month", response_model=FreeMonthOut)
async def free_month_status(user: CurrentUser, db: DB) -> dict:
    """What the dashboard needs to show the countdown or the lock screen. Open
    to locked stores (app/free_month.py's LOCKED_ALLOWED)."""
    tenant = (await db.execute(select(Tenant).where(Tenant.id == user.tenant_id))).scalar_one()
    ends = tenant.free_ends_at if tenant.plan == "free" else None
    pending = (
        await db.execute(
            select(PaymentClaim.id)
            .where(PaymentClaim.tenant_id == user.tenant_id, PaymentClaim.status == "pending")
            .limit(1)
        )
    ).first()
    paid = bool(await contacts.paid_before(db, [user.tenant_id])) if ends else False
    return {
        "free_ends_at": ends,
        "locked": free_month.is_locked(tenant.plan, ends) and not user.is_superadmin,
        "delete_on": free_month.delete_on(ends, paid) if ends else None,
        "payment_pending": pending is not None,
    }


@router.get("/invoices", response_model=Page[InvoiceOut])
async def list_invoices(user: CurrentUser, db: DB) -> dict:
    rows, total = await crud.list_scoped(
        db, Invoice, user.tenant_id, order_by=Invoice.issued_at.desc(), limit=100,
    )
    return {"items": rows, "total": total, "limit": 100, "offset": 0}


@router.post("/manual-payment", status_code=status.HTTP_202_ACCEPTED)
async def submit_manual_payment(payload: ManualPaymentSubmit, user: CurrentUser, db: DB) -> dict:
    """The dashboard Billing page's self-serve "I already sent the money"
    step — there's still no payment gateway (see
    dashboard/components/billing/billing-data.ts's own docstring).

    Persists a PaymentClaim (migrations/068) so app/api/public.py's
    bkash_sms_webhook has something to match trx_id against once the real
    deposit SMS arrives — that's what actually upgrades Tenant.plan now,
    automatically. The email is still sent as a human-readable fallback (two
    copies — SUPPORT and settings.billing_notify_email — see
    mailer.manual_payment_submitted_email's own docstring for why both), for
    the case the SMS never arrives (wrong number, claim mistyped, etc.) and
    someone has to look at it by hand.
    """
    tenant = (await db.execute(select(Tenant).where(Tenant.id == user.tenant_id))).scalar_one()
    # Priced here, never by the client: the SMS has to match this to the cent.
    amount_cents = plans.period_price(payload.plan, payload.months)
    claim = PaymentClaim(
        tenant_id=user.tenant_id,
        kind="plan",
        plan=payload.plan,
        months=payload.months,
        amount_cents=amount_cents,
        sender_number=payload.sender_number.strip(),
        trx_id=payload.trx_id.strip(),
        note=payload.note.strip() if payload.note else None,
    )
    await crud.save(db, claim)
    owner = (
        await db.execute(
            select(User).where(User.tenant_id == user.tenant_id, User.role == "owner")
        )
    ).scalars().first()
    site = (
        await db.execute(select(Site).where(Site.tenant_id == user.tenant_id).limit(1))
    ).scalars().first()

    subject, html_body, text_body = mailer.manual_payment_submitted_email(
        tenant_name=tenant.name,
        tenant_slug=tenant.slug,
        current_plan=tenant.plan,
        owner_name=owner.full_name if owner else None,
        owner_email=owner.email if owner else "—",
        site_subdomain=site.subdomain if site else None,
        requested_plan_name=invoices_module.PLAN_NAMES.get(payload.plan, payload.plan)
        + (f" for {payload.months} months" if payload.months > 1 else ""),
        amount_taka=amount_cents // 100,
        sender_number=payload.sender_number.strip(),
        trx_id=payload.trx_id.strip(),
        note=payload.note.strip() if payload.note else None,
    )
    sent_support = await mailer.send_email(mailer.SUPPORT, subject, html_body, text_body)
    sent_copy = await mailer.send_email(settings.billing_notify_email, subject, html_body, text_body)
    if not sent_support and not sent_copy:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            "Couldn't send this right now — email support@softunebd.com directly with your Transaction ID.",
        )
    return {"received": True}
