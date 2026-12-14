"""Self-serve signup: a real store on the Free plan.

The paths still start with /trial/ because the landing site calls them; only
what they create changed.

Creates a REAL Tenant + User immediately (plan="free"), not a staging row
that a superadmin later converts. The only pre-verification state is the
signup itself (email/password/OTP/shop basics) — that lives in Redis
(app/cache.py), keyed by an opaque `signup_token` returned to the client,
TTL settings.trial_signup_ttl_minutes. Abandoned signups just expire; there
is nothing to clean up, unlike the old `leads` table this replaces.

Theme/template choice is NOT sent to the backend until POST /trial/complete
— the frontend wizard holds it in local state only, so browsing themes
never touches the database (see landing's onboarding wizard).

One Free store per email and per phone number (app/free_signup.py).
"""

import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import cache, captcha, crud, free_signup, google_auth, mailer, queue, sms, social_links
from app.config import settings
from app.db import get_db
from app.models import Site, SitePage, Tenant, User
from app.ratelimit import _client_ip, rate_limit
from app.schemas import (
    GoogleCredentialIn,
    TrialCompleteIn,
    TrialDetailsIn,
    TrialResendOtpIn,
    TrialSignupTokenOut,
    TrialStartIn,
    TrialStatusOut,
    TrialVerifyOtpIn,
)
from app.security import generate_otp, hash_otp, hash_password

router = APIRouter(prefix="/trial", tags=["trial"])
DB = Annotated[AsyncSession, Depends(get_db)]

_OTP_TTL_MINUTES = 10
_OTP_MAX_ATTEMPTS = 5
_PROFILE_FIELDS = ("whatsapp", "facebook", "instagram", "tiktok", "youtube", "district")


def _redis_key(signup_token: str) -> str:
    return f"trial-signup:{signup_token}"


async def _load_pending(
    signup_token: str, *, not_found_status: int = status.HTTP_400_BAD_REQUEST
) -> dict:
    raw = await cache.client().get(_redis_key(signup_token))
    if raw is None:
        raise HTTPException(
            not_found_status,
            "This signup has expired or wasn't found — please start again.",
        )
    return json.loads(raw)


async def _save_pending(signup_token: str, data: dict) -> None:
    await cache.client().set(
        _redis_key(signup_token),
        json.dumps(data),
        ex=settings.trial_signup_ttl_minutes * 60,
    )


async def _queue_otp_email(to_email: str, otp: str, full_name: str | None) -> None:
    # Queued, not awaited inline — a real SMTP send measured ~6-7 seconds,
    # which made this feel hung behind a "Creating account..." spinner. Same
    # pattern the old leads.py used.
    subject, html_body, text_body = mailer.otp_email(otp, full_name)
    await queue.publish(
        queue.JOB_SEND_EMAIL,
        {"to": to_email, "subject": subject, "html_body": html_body, "text_body": text_body},
    )


@router.post(
    "/start",
    response_model=TrialSignupTokenOut,
    dependencies=[Depends(rate_limit("trial-start", limit=10, window_seconds=600))],
)
async def start(payload: TrialStartIn, request: Request, db: DB) -> dict:
    await captcha.enforce(payload.recaptcha_token, "trial_start", _client_ip(request), payload.recaptcha_v2_token)

    existing = await db.execute(select(User.id).where(User.email == payload.email))
    if existing.scalar_one_or_none():
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "An account with that email already exists. Try logging in instead.",
        )

    await free_signup.ensure_free_month_unused(db, email=payload.email)

    otp = generate_otp()
    signup_token = secrets.token_urlsafe(24)
    await _save_pending(
        signup_token,
        {
            "email": payload.email,
            "password_hash": hash_password(payload.password),
            "full_name": payload.full_name,
            "otp_hash": hash_otp(otp),
            "otp_expires_at": (datetime.now(UTC) + timedelta(minutes=_OTP_TTL_MINUTES)).isoformat(),
            "otp_attempts": 0,
            "email_verified": False,
        },
    )
    await _queue_otp_email(payload.email, otp, payload.full_name)
    return {"signup_token": signup_token, "email_verified": False}


@router.post(
    "/google",
    response_model=TrialSignupTokenOut,
    dependencies=[Depends(rate_limit("trial-google", limit=10, window_seconds=600))],
)
async def start_with_google(payload: GoogleCredentialIn, db: DB) -> dict:
    """Same as /start, but the account step is "Continue with Google":
    Google has verified the email, so the signup starts already verified and
    skips the OTP; the wizard goes straight on to the shop details.

    The account still gets a password hash, a random one nobody knows, so
    the users table stays as it is. They sign in with Google, or set a real
    password any time with "Forgot password"."""
    identity = await google_auth.verify(payload.credential)

    existing = await db.execute(select(User.id).where(User.email == identity.email))
    if existing.scalar_one_or_none():
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "An account with that email already exists. Try logging in instead.",
        )

    signup_token = secrets.token_urlsafe(24)
    await _save_pending(
        signup_token,
        {
            "email": identity.email,
            "password_hash": hash_password(secrets.token_urlsafe(32)),
            "full_name": identity.full_name,
            "email_verified": True,
            "auth_provider": "google",
        },
    )
    return {"signup_token": signup_token, "email_verified": True}


@router.get("/status/{signup_token}", response_model=TrialStatusOut)
async def status_(signup_token: str) -> dict:
    """Resume check — called on the wizard's mount so someone who verified
    their email, then closed the tab (e.g. to go check their inbox for the
    OTP in the first place) and came back, lands back on the step they left
    instead of redoing Account+OTP from scratch. 404 means the signup
    expired or never existed — the frontend's cue to clear its stored
    signup_token and start clean, not a broken state to recover from."""
    pending = await _load_pending(signup_token, not_found_status=status.HTTP_404_NOT_FOUND)
    return {
        "signup_token": signup_token,
        "email": pending["email"],
        "full_name": pending.get("full_name"),
        "email_verified": pending["email_verified"],
        "phone_code_required": sms.enabled(),
        "phone_verified": bool(pending.get("phone_verified")),
        "shop_name": pending.get("shop_name"),
        "phone": pending.get("phone"),
        "tagline": pending.get("tagline"),
        "category": pending.get("category"),
    }


@router.post(
    "/resend-otp",
    response_model=TrialSignupTokenOut,
    dependencies=[Depends(rate_limit("trial-resend-otp", limit=5, window_seconds=600))],
)
async def resend_otp(payload: TrialResendOtpIn) -> dict:
    pending = await _load_pending(payload.signup_token)
    if pending["email_verified"]:
        return {"signup_token": payload.signup_token, "email_verified": True}

    otp = generate_otp()
    pending["otp_hash"] = hash_otp(otp)
    pending["otp_expires_at"] = (datetime.now(UTC) + timedelta(minutes=_OTP_TTL_MINUTES)).isoformat()
    pending["otp_attempts"] = 0
    await _save_pending(payload.signup_token, pending)

    await _queue_otp_email(pending["email"], otp, pending["full_name"])
    return {"signup_token": payload.signup_token, "email_verified": False}


@router.post(
    "/verify-otp",
    response_model=TrialSignupTokenOut,
    dependencies=[Depends(rate_limit("trial-verify-otp", limit=10, window_seconds=600))],
)
async def verify_otp(payload: TrialVerifyOtpIn) -> dict:
    pending = await _load_pending(payload.signup_token)
    if pending["email_verified"]:
        return {"signup_token": payload.signup_token, "email_verified": True}

    invalid = HTTPException(status.HTTP_400_BAD_REQUEST, "Incorrect or expired code.")

    if pending["otp_attempts"] >= _OTP_MAX_ATTEMPTS:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "Too many attempts — request a new code."
        )
    pending["otp_attempts"] += 1

    otp_expires_at = datetime.fromisoformat(pending["otp_expires_at"])
    if datetime.now(UTC) > otp_expires_at or not secrets.compare_digest(
        pending["otp_hash"], hash_otp(payload.otp)
    ):
        await _save_pending(payload.signup_token, pending)
        raise invalid

    pending["email_verified"] = True
    pending["otp_hash"] = None
    pending["otp_expires_at"] = None
    await _save_pending(payload.signup_token, pending)
    return {"signup_token": payload.signup_token, "email_verified": True}


@router.patch("/details", response_model=TrialSignupTokenOut)
async def update_details(payload: TrialDetailsIn, db: DB) -> dict:
    pending = await _load_pending(payload.signup_token)
    if not pending["email_verified"]:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Verify your email first.")
    await free_signup.ensure_phone_available(db, payload.phone)
    await free_signup.ensure_free_month_unused(db, phone=payload.phone)

    # A code only vouches for the number it was sent to. Typing a different one
    # here must not inherit the old verification.
    if payload.phone != pending.get("phone"):
        for key in ("phone_verified", "phone_otp_hash", "phone_otp_expires_at", "phone_otp_attempts"):
            pending.pop(key, None)

    pending["shop_name"] = payload.shop_name
    pending["phone"] = payload.phone
    pending["tagline"] = payload.tagline
    pending["category"] = payload.category
    for field in _PROFILE_FIELDS:
        pending[field] = (getattr(payload, field) or "").strip() or None
    await _save_pending(payload.signup_token, pending)
    return {
        "signup_token": payload.signup_token,
        "email_verified": True,
        "phone_code_required": sms.enabled(),
        "phone_verified": bool(pending.get("phone_verified")),
    }


@router.post(
    "/complete",
    dependencies=[Depends(rate_limit("trial-complete", limit=5, window_seconds=600))],
)
async def complete(payload: TrialCompleteIn, db: DB) -> dict:
    pending = await _load_pending(payload.signup_token)
    if not pending["email_verified"]:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Verify your email first.")
    if not pending.get("shop_name"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Shop details are required first.")
    if not pending.get("phone"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Please add your mobile number first.")

    # Before the phone lock below, so an unverified request never takes it.
    # Off (blank SMS settings) means the step does not exist yet: sign-up is
    # exactly what it was, which is also how local dev and the tests run.
    if sms.enabled() and not pending.get("phone_verified"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Please verify your mobile number first.")

    # Unique subdomain from the shop name — same increment-on-collision
    # pattern crud.create_tenant_owner_and_site already uses for the
    # workspace slug, done here too since Site.subdomain has its own unique
    # constraint that function doesn't otherwise guard against.
    base = crud.slugify(pending["shop_name"], "shop")
    subdomain = base
    for n in range(2, 100):
        taken = await db.execute(select(Site.id).where(Site.subdomain == subdomain))
        if not taken.scalar_one_or_none():
            break
        subdomain = f"{base}-{n}"

    # siteName/tagline live in Site.theme, NOT Site.business — that's what
    # the dashboard's own Setup -> Shop identity step (and the theme
    # editor's Brand panel) actually render (see
    # dashboard/components/onboarding/steps/step-shop-basics.tsx's
    # `s.siteName`/`s.tagline`, bound to draftSettings which mirrors
    # Site.theme). Writing these into Site.business instead was a real bug
    # — the collected shop name/tagline silently never showed up anywhere.
    theme_overrides = {"siteName": pending["shop_name"]}
    if pending.get("tagline"):
        theme_overrides["tagline"] = pending["tagline"]
    if payload.theme.primary_color:
        theme_overrides["primaryColor"] = payload.theme.primary_color
    # displayFont/bodyFont, NOT "font" — that's the actual field name the
    # theme editor and onboarding's Colors-and-fonts step read (see
    # dashboard/components/onboarding/steps/step-brand.tsx's
    # `s.displayFont`/`s.bodyFont`). Writing to "font" was a real bug: the
    # heading font chosen during signup silently never appeared anywhere
    # past the wizard itself, and the body font wasn't even sent.
    if payload.theme.font:
        theme_overrides["displayFont"] = payload.theme.font
    if payload.theme.body_font:
        theme_overrides["bodyFont"] = payload.theme.body_font

    # Phone genuinely belongs on Site.business (customer-facing contact
    # info — Site Settings -> Contact reads it from here), separate from
    # Tenant.business (legal/tax identity, unrelated). `type` is the same
    # field the dashboard's own onboarding writes for its "Shop category /
    # niche" question (step-shop-basics.tsx) — reusing it here means the
    # dashboard already has it, nothing to re-ask.
    business_overrides = {}
    if pending.get("phone"):
        business_overrides["phone"] = pending["phone"]
    if pending.get("category"):
        business_overrides["type"] = pending["category"]
    # Site.business is sent to every storefront visitor, so only the social
    # pages go in it (the footer shows them).
    if socials := social_links.public_socials(pending):
        business_overrides["socials"] = socials

    # The lock lasts until create_tenant_owner_and_site commits.
    await free_signup.lock_phone(db, pending["phone"])
    await free_signup.ensure_phone_available(db, pending["phone"])
    await free_signup.ensure_free_month_unused(db, email=pending["email"], phone=pending["phone"])

    user, site = await crud.create_tenant_owner_and_site(
        db,
        email=pending["email"],
        password_hash=pending["password_hash"],
        full_name=pending.get("full_name"),
        phone=pending.get("phone"),
        workspace_name=pending["shop_name"],
        plan="free",
        template_key=payload.template_key,
        site_name=pending["shop_name"],
        subdomain=subdomain,
        site_theme_overrides=theme_overrides,
        site_business_overrides=business_overrides or None,
    )

    # Auto-publish — a new merchant should see a live site the moment
    # they land in the dashboard, not have to find and click Publish first
    # with nothing but a template default in it. Same steps
    # POST /sites/{id}/publish takes (app/api/sites.py), minus the
    # publish-cooldown check (this site is seconds old) and the "you just
    # published" notification (nothing to tell them about their own signup).
    pages = (
        await db.execute(select(SitePage).where(SitePage.site_id == site.id))
    ).scalars().all()
    for page in pages:
        page.is_published = True
    site.status = "published"
    site.published_at = datetime.now(UTC)
    site.seo = {**(site.seo or {}), "noindex": False}

    # What they typed on the sign-up form, kept private in Tenant.settings
    # for follow-up: WhatsApp and district must never reach the storefront.
    profile = {f: pending[f] for f in _PROFILE_FIELDS if pending.get(f)}
    if profile:
        tenant = await db.get(Tenant, user.tenant_id)
        if tenant is not None:
            tenant.settings = {**(tenant.settings or {}), "signup_profile": profile}

    # Which ad brought them (utm_*, fbclid), so a signup can be tied back to
    # the campaign later. Kept in Tenant.settings, no column of its own.
    if payload.attribution:
        attribution = payload.attribution.model_dump(exclude_none=True)
        if attribution:
            tenant = await db.get(Tenant, user.tenant_id)
            if tenant is not None:
                tenant.settings = {**(tenant.settings or {}), "signup_attribution": attribution}
    # The tokens returned below sign them in, so this is their first login. A
    # plain value, not func.now(): a SQL expression would expire the attribute
    # and need a refresh before anything reads it.
    user.last_login_at = datetime.now(UTC)
    if pending.get("phone_verified"):
        user.phone_verified_at = datetime.now(UTC)
    await db.commit()

    await cache.invalidate_site(site.subdomain, site.custom_domain)
    await queue.publish(queue.JOB_REVALIDATE_SITE, {"site_id": str(site.id), "paths": ["/"]})
    await queue.publish(queue.JOB_GENERATE_SITEMAP, {"site_id": str(site.id)})
    await queue.publish(queue.JOB_CAPTURE_SCREENSHOT, {"site_id": str(site.id)})

    await cache.drop(_redis_key(payload.signup_token))

    # No invoice: the store is free. Invoices start with a paid plan.

    subject, html_body, text_body = mailer.welcome_email(user.full_name)
    await queue.publish(
        queue.JOB_SEND_EMAIL,
        {"to": user.email, "subject": subject, "html_body": html_body, "text_body": text_body},
    )
    # WhatsApp welcome — see app/whatsapp.py. Only fires if they gave a
    # phone number during signup and WhatsApp is configured; the handler
    # itself no-ops otherwise, so no branch is needed here.
    await queue.publish(
        queue.JOB_SEND_WHATSAPP_WELCOME,
        {"phone": pending.get("phone"), "full_name": user.full_name},
    )

    from app.api.auth import _tokens  # local import: avoids a circular import at module load

    return _tokens(user).model_dump()
