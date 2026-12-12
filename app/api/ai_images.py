"""AI image generation — presets, generate/edit, save-to-gallery, and the
manual credit-purchase claim. See app/ai_images.py for the actual Gemini
call + credit ledger, and app/ai_image_presets.py for the preset registry.

Two-step boundary, same shape as every other write in this app: nothing
here trusts a client-supplied price or credit amount — CREDIT_PACKS and the
per-tier credit costs are both server-side constants (app/ai_images.py).
"""

import base64
import io
import re
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.concurrency import run_in_threadpool
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import maintenance, ai_images, ai_log, ai_plan, crud, mailer, media, plan_gate, plans
from app.ai_art_director import art_direct
from app.ai_image_presets import (
    ALWAYS_TEXT_FREE_CATEGORIES,
    FREEFORM_QUALITY_BASELINE,
    NO_TEXT_INSTRUCTION,
    PRESET_CATEGORIES,
    TEXT_RENDER_QUALITY,
    freeform_style_hint,
    get_preset,
    presets_by_category,
)
from app.config import settings
from app.db import get_db
from app.media import IMAGE_MAX_BYTES, IMAGE_MAX_MEGAPIXELS, plan_storage_limit, storage_used_for_plan
from app.models import PaymentClaim, Site, Tenant, User
from app.schemas import (
    CreditPurchaseSubmit,
    EditImageIn,
    GenerateImageIn,
    GeneratedImageOut,
    SaveImageToGalleryIn,
)
from app.security import CurrentUser

router = APIRouter(prefix="/ai/images", tags=["ai-images"], dependencies=[Depends(maintenance.ensure_ai_up)])
DB = Annotated[AsyncSession, Depends(get_db)]


@router.get("/presets")
async def list_presets(user: CurrentUser) -> dict:
    return {
        "categories": PRESET_CATEGORIES,
        "presets_by_category": presets_by_category(),
        "tiers": ai_images.list_tiers(),
    }


@router.get("/balance")
async def get_balance(user: CurrentUser, db: DB) -> dict:
    # The 5 free images used to be spendable only inside the onboarding
    # "Site images" step and died once setup was finished. Nobody found them
    # there (all 132 tenants of the Oct 2026 campaign still had all 5) while
    # every Image-mode attempt failed on "you have 0 credits" — so they are
    # now one shared gift, usable anywhere until spent.
    return {
        "balance": await ai_images.get_balance(db, user.tenant_id),
        "onboarding_free_remaining": await ai_images.get_onboarding_free_remaining(db, user.tenant_id),
    }


async def _business_context_line(db: AsyncSession, tenant_id) -> str:
    """One line of real store context prepended to every generation prompt —
    without this, Gemini has no idea WHOSE product/store it's rendering, so
    a preset like "hero banner for {subject}" produces something generic
    instead of something that actually fits this merchant's business. Reads
    the same site.business JSONB app/ai_tools.py's get_site_info exposes to
    the text assistant; empty fields are just omitted, never invented.
    """
    site = (await db.execute(select(Site).where(Site.tenant_id == tenant_id).limit(1))).scalars().first()
    if site is None:
        return ""
    business = site.business or {}
    name = (business.get("name") or site.name or "").strip()
    description = (business.get("description") or "").strip()
    if not name and not description:
        return ""
    line = f'This image is for "{name}"' if name else "This image is for a Bangladeshi e-commerce store"
    if description:
        line += f", a business that sells {description}"
    line += ". Keep the result on-brand and appropriate for this store — do not invent an unrelated brand name or logo."
    return line


_BENGALI_CHARS = re.compile(r"[ঀ-৿]")


def _clean_copy(value: str | None) -> str:
    """One line, no double quotes — the merchant's own words, kept from
    breaking out of the quoted copy block they're embedded in."""
    return " ".join((value or "").replace('"', "'").split())


def _copy_instruction(payload: GenerateImageIn) -> str:
    """The merchant's exact headline/description/button wording, if they
    gave any. A blank field is "let AI choose" and is simply not mentioned,
    so the preset's text_addon still tells the model to write copy that fits
    the business for every element left blank. Bengali copy gets an explicit
    script instruction — image models otherwise tend to mangle conjuncts or
    swap in Latin letters, which is exactly the failure a Bangla storefront
    can't ship.
    """
    fields = [
        ("headline", _clean_copy(payload.headline)),
        ("supporting line", _clean_copy(payload.description)),
        ("button label", _clean_copy(payload.button_text)),
    ]
    given = [(label, text) for label, text in fields if text]
    if not given:
        return ""
    listed = "; ".join(f'{label} "{text}"' for label, text in given)
    instruction = (
        f"Use EXACTLY this wording, character for character, for these elements: {listed}. "
        "Do not reword, translate, shorten, or add to them. Any text element not "
        "listed here you may still write yourself to fit the business."
    )
    if any(_BENGALI_CHARS.search(text) for _, text in given):
        instruction += (
            " The given copy is in Bengali (Bangla) script: render every letter, "
            "conjunct (juktakkhor), and vowel sign (matra) correctly in a clean, "
            "legible Bengali typeface, and never substitute Latin letters for it."
        )
    return instruction


def _apply_preset(payload: GenerateImageIn) -> str:
    """Builds the base scene prompt (never mentions text) plus, depending on
    payload.include_text, either the preset's own text_addon +
    TEXT_RENDER_QUALITY or NO_TEXT_INSTRUCTION — see app/ai_image_presets.py's
    module docstring for why this split exists (one merchant choice, not a
    fixed per-category rule).
    """
    if payload.preset_id:
        preset = get_preset(payload.preset_id)
        if preset is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Unknown preset")
        subject = (payload.subject or "").strip() or "this product"
        prompt = preset["prompt"].format(subject=subject)
        # A category tile is never a marketing graphic — enforced here too,
        # not just by the frontend hiding the toggle, so a raw API call
        # can't bake text into one either (see ALWAYS_TEXT_FREE_CATEGORIES).
        include_text = payload.include_text and preset["category"] not in ALWAYS_TEXT_FREE_CATEGORIES
        if include_text:
            prompt += f" {preset['text_addon']}"
            copy = _copy_instruction(payload)
            if copy:
                prompt += f" {copy}"
            prompt += f" {TEXT_RENDER_QUALITY}"
        else:
            prompt += f" {NO_TEXT_INSTRUCTION}"
        if payload.prompt and payload.prompt.strip():
            prompt += f"\n\nAdditional instructions from the merchant: {payload.prompt.strip()}"
        return prompt
    if payload.prompt and payload.prompt.strip():
        prompt = payload.prompt.strip()
        # No preset picked — the merchant is generating from their own
        # words. Still worth guiding toward a professional result: match
        # keywords like "event"/"banner"/"social" against a preset
        # category's own composition standards, and always add a baseline
        # quality push either way (see app/ai_image_presets.py's
        # freeform_style_hint/FREEFORM_QUALITY_BASELINE).
        hint = freeform_style_hint(prompt)
        if hint:
            prompt += f" {hint}"
        prompt += f" {FREEFORM_QUALITY_BASELINE}"
        if payload.include_text:
            copy = _copy_instruction(payload)
            if copy:
                prompt += f" {copy}"
            prompt += f" {TEXT_RENDER_QUALITY}"
        else:
            prompt += f" {NO_TEXT_INSTRUCTION}"
        return prompt
    raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Need a preset or a prompt to generate an image.")


async def _resolve_prompt(db: AsyncSession, tenant_id, payload: GenerateImageIn) -> str:
    prompt = _apply_preset(payload)
    context = await _business_context_line(db, tenant_id)
    return f"{context}\n\n{prompt}" if context else prompt


async def _art_directed(
    request: str, context: str, *, aspect_ratio: str, include_text: bool,
    reference: tuple[bytes, str] | None, copy: str = "",
) -> str | None:
    """The art director's brief plus the same text-rendering guard every other
    path ends with, or None to fall back to the merchant's own prompt."""
    brief = await art_direct(
        f"{request} {copy}".strip(), context=context, aspect_ratio=aspect_ratio,
        include_text=include_text, reference=reference,
    )
    if not brief:
        return None
    return f"{brief} {TEXT_RENDER_QUALITY if include_text else NO_TEXT_INSTRUCTION}"


async def build_generation_prompt(db: AsyncSession, tenant_id, payload: GenerateImageIn) -> str:
    """Public entry to the exact prompt pipeline /generate uses (preset +
    copy + business context), so the AI store setup (app/ai_site_setup.py)
    produces images the same way a merchant's own generation would."""
    return await _resolve_prompt(db, tenant_id, payload)


async def _should_use_free(db: AsyncSession, tenant_id, tier: str, requested: bool = False) -> bool:
    """Standard-quality generations spend the free allowance first, wherever
    they're asked for — the merchant never has to know a flag exists. On Free
    the free images are for sign-up only: once setup is done, an image costs a
    credit."""
    if await plan_gate.tenant_plan(db, tenant_id) == "free" and not await ai_plan.onboarding_open(db, tenant_id):
        return False
    if requested:
        return True
    return tier == "standard" and await ai_images.get_onboarding_free_remaining(db, tenant_id) > 0


def _generation_log_input(payload: GenerateImageIn, prompt: str) -> dict:
    """What the operator needs to judge a generation: the exact prompt that
    went to the model plus every knob the merchant set. Reference photos are
    counted, not stored."""
    return {
        "prompt_sent": prompt,
        "merchant_prompt": payload.prompt,
        "subject": payload.subject,
        "preset_id": payload.preset_id,
        "headline": payload.headline,
        "description": payload.description,
        "button_text": payload.button_text,
        "include_text": payload.include_text,
        "reference_images": len(payload.reference_images),
    }


async def _finish_image_log(tracker: ai_log.Tracker, result: GeneratedImageOut) -> None:
    tracker.output = {
        "mime_type": result.mime_type,
        "credits_charged": result.credits_charged,
        "balance_after": result.balance,
        "onboarding_free_remaining": result.onboarding_free_remaining,
    }
    tracker.thumbnail = await ai_log.make_thumbnail(base64.b64decode(result.image_base64))


async def _ensure_generate_allowed(db: AsyncSession, tenant_id, payload: GenerateImageIn) -> None:
    """Images are an AI feature. The one exception is the sign-up door: a Free
    store may spend its free images while onboarding is unfinished, and only
    by asking for them (use_onboarding_free). Credits bought earlier don't
    open it, and neither does a finished onboarding."""
    plan = await plan_gate.tenant_plan(db, tenant_id)
    # Free has the AI chat (5 a day) but never images: every picture is real
    # Gemini money. Credits bought earlier don't open it either.
    if plan != "free" and plans.has_feature(plan, "ai"):
        return
    if (
        payload.use_onboarding_free
        and await ai_plan.onboarding_open(db, tenant_id)
        and await ai_images.get_onboarding_free_remaining(db, tenant_id) > 0
    ):
        return
    _deny_free_images(plan)
    plans.ensure_feature(plan, "ai")


def _deny_free_images(plan: str) -> None:
    if plan == "free":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "AI images are included from the Starter plan.")


async def _direct_freeform(
    db: AsyncSession, tenant_id, payload: GenerateImageIn, prompt: str, tracker: ai_log.Tracker
) -> str:
    """Freeform words get a real design brief (presets are already authored).
    This is a billable Gemini text call, so it runs only AFTER the credit
    charge or the free-image claim has succeeded: with it first, a zero-credit
    account got unlimited art-director calls and a 402 at the end."""
    if payload.preset_id:
        return prompt
    first = payload.reference_images[0] if payload.reference_images else None
    directed = await _art_directed(
        payload.prompt or "", await _business_context_line(db, tenant_id),
        aspect_ratio=payload.aspect_ratio, include_text=payload.include_text,
        reference=(base64.b64decode(first.data_base64), first.mime_type) if first else None,
        copy=_copy_instruction(payload) if payload.include_text else "",
    )
    prompt = directed or prompt
    tracker.input["prompt_sent"] = prompt
    return prompt


@router.post("/generate", response_model=GeneratedImageOut)
async def generate(payload: GenerateImageIn, user: CurrentUser, db: DB) -> GeneratedImageOut:
    """Charges credits BEFORE calling Gemini, refunds them if the call
    fails — a tenant is never left charged for an image they never
    received (see app/ai_images.py's charge_credits/refund_credits
    docstrings for why the ordering is this way round, not the reverse).
    """
    await _ensure_generate_allowed(db, user.tenant_id, payload)
    prompt = await _resolve_prompt(db, user.tenant_id, payload)
    use_free = await _should_use_free(db, user.tenant_id, payload.tier, payload.use_onboarding_free)

    async with ai_log.track(
        "image_generate",
        tenant_id=user.tenant_id,
        user_id=user.user_id,
        input=_generation_log_input(payload, prompt),
        meta={
            "tier": payload.tier,
            "aspect_ratio": payload.aspect_ratio,
            "free_onboarding": use_free,
        },
    ) as tracker:
        if use_free:
            result = await _generate_with_onboarding_free(payload, prompt, user.tenant_id, db, tracker)
        else:
            credits = ai_images.tier_credit_cost(payload.tier)
            balance = await ai_images.charge_credits(
                db, user.tenant_id, credits, reason="generate", reference=payload.preset_id or "custom"
            )
            try:
                prompt = await _direct_freeform(db, user.tenant_id, payload, prompt, tracker)
                reference_images = [
                    (base64.b64decode(r.data_base64), r.mime_type) for r in payload.reference_images
                ]
                image_bytes, mime_type = await ai_images.generate_image(
                    prompt, payload.tier, reference_images or None, payload.aspect_ratio
                )
            except Exception:
                await ai_images.refund_credits(db, user.tenant_id, credits, reference="generate-failed")
                raise
            result = GeneratedImageOut(
                image_base64=base64.b64encode(image_bytes).decode("ascii"),
                mime_type=mime_type,
                credits_charged=credits,
                balance=balance,
            )
        await _finish_image_log(tracker, result)
        return result


async def _generate_with_onboarding_free(
    payload: GenerateImageIn, prompt: str, tenant_id, db: AsyncSession, tracker: ai_log.Tracker
) -> GeneratedImageOut:
    """The free-allowance path: standard tier only, one atomic claim per
    image (see ai_images.claim_onboarding_free), released again if Gemini
    fails. Never touches ai_image_credits — credits_charged is always 0 here.
    """
    if payload.tier != "standard":
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "Free images are generated at standard quality.",
        )
    free_remaining = await ai_images.claim_onboarding_free(db, tenant_id)
    try:
        prompt = await _direct_freeform(db, tenant_id, payload, prompt, tracker)
        reference_images = [
            (base64.b64decode(r.data_base64), r.mime_type) for r in payload.reference_images
        ]
        image_bytes, mime_type = await ai_images.generate_image(
            prompt, payload.tier, reference_images or None, payload.aspect_ratio
        )
    except Exception:
        await ai_images.release_onboarding_free(db, tenant_id)
        raise
    return GeneratedImageOut(
        image_base64=base64.b64encode(image_bytes).decode("ascii"),
        mime_type=mime_type,
        credits_charged=0,
        balance=await ai_images.get_balance(db, tenant_id),
        onboarding_free_remaining=free_remaining,
    )


@router.post("/edit", response_model=GeneratedImageOut)
async def edit(payload: EditImageIn, user: CurrentUser, db: DB) -> GeneratedImageOut:
    """An edit costs the same as generating fresh at that tier — no
    cheaper "just a tweak" price, so there's no way to game the tier
    pricing into a discount loop (see app/ai_images.py's top docstring).
    """
    # Even with credits bought earlier: editing is an AI feature, and the
    # sign-up free images are for /generate only.
    edit_plan = await plan_gate.tenant_plan(db, user.tenant_id)
    _deny_free_images(edit_plan)
    plans.ensure_feature(edit_plan, "ai")
    async with ai_log.track(
        "image_edit",
        tenant_id=user.tenant_id,
        user_id=user.user_id,
        input={"merchant_prompt": payload.prompt, "include_text": payload.include_text},
        meta={"tier": payload.tier, "aspect_ratio": payload.aspect_ratio},
    ) as tracker:
        # An edit is a new image too, so standard-quality edits also come out
        # of the free allowance first (same rule as /generate).
        use_free = await _should_use_free(db, user.tenant_id, payload.tier)
        tracker.meta["free_onboarding"] = use_free
        free_remaining: int | None = None
        if use_free:
            free_remaining = await ai_images.claim_onboarding_free(db, user.tenant_id)
            credits = 0
            balance = await ai_images.get_balance(db, user.tenant_id)
        else:
            credits = ai_images.tier_credit_cost(payload.tier)
            balance = await ai_images.charge_credits(db, user.tenant_id, credits, reason="edit")
        try:
            context = await _business_context_line(db, user.tenant_id)
            source_bytes = base64.b64decode(payload.source_image.data_base64)
            # The director sees the current image, so "make it nicer" becomes a
            # concrete redesign instead of a near-identical re-render.
            instruction = await _art_directed(
                payload.prompt, context, aspect_ratio=payload.aspect_ratio,
                include_text=payload.include_text, reference=(source_bytes, payload.source_image.mime_type),
            )
            if instruction:
                prompt = instruction
            else:
                instruction = payload.prompt
                instruction += f" {TEXT_RENDER_QUALITY}" if payload.include_text else f" {NO_TEXT_INSTRUCTION}"
                prompt = f"{context}\n\n{instruction}" if context else instruction
            tracker.input["prompt_sent"] = prompt
            image_bytes, mime_type = await ai_images.generate_image(
                prompt, payload.tier, [(source_bytes, payload.source_image.mime_type)], payload.aspect_ratio
            )
        except Exception:
            if use_free:
                await ai_images.release_onboarding_free(db, user.tenant_id)
            else:
                await ai_images.refund_credits(db, user.tenant_id, credits, reference="edit-failed")
            raise
        result = GeneratedImageOut(
            image_base64=base64.b64encode(image_bytes).decode("ascii"),
            mime_type=mime_type,
            credits_charged=credits,
            balance=balance,
            onboarding_free_remaining=free_remaining,
        )
        await _finish_image_log(tracker, result)
        return result


@router.post("/save-to-gallery")
async def save_to_gallery(payload: SaveImageToGalleryIn, user: CurrentUser, db: DB) -> dict:
    """Nothing is auto-saved on generate — a merchant only spends storage
    quota on images they actually kept, so this is a deliberate, separate
    action, not a side effect of generate/edit. Same size/dimension/
    storage-quota checks POST /sites/{id}/media applies to a real upload
    (this endpoint has no UploadFile to lean on, since the bytes came from
    Gemini, not a browser file input, so the checks are repeated here
    rather than shared — see app/media.py's own IMAGE_MAX_BYTES/
    IMAGE_MAX_MEGAPIXELS, the same limits either path enforces).
    """
    site = (
        await db.execute(select(Site).where(Site.tenant_id == user.tenant_id).limit(1))
    ).scalars().first()
    if site is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No site found for this account")

    try:
        image_bytes = base64.b64decode(payload.image.data_base64)
    except Exception as exc:  # noqa: BLE001 - any decode failure means "not valid base64"
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid image data") from exc

    if len(image_bytes) > IMAGE_MAX_BYTES:
        raise HTTPException(
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            f"This image is {len(image_bytes) / 1024 / 1024:.1f}MB. Cloudinary's limit "
            f"is {IMAGE_MAX_BYTES // 1024 // 1024}MB.",
        )
    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            width, height = img.size
    except Exception as exc:  # noqa: BLE001 - any decode failure means "not a real image"
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This doesn't look like a valid image.") from exc
    megapixels = (width * height) / 1_000_000
    if megapixels > IMAGE_MAX_MEGAPIXELS:
        raise HTTPException(
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            f"This image is {width}×{height} ({megapixels:.1f} megapixels), over "
            f"Cloudinary's {IMAGE_MAX_MEGAPIXELS} megapixel limit.",
        )

    tenant = (await db.execute(select(Tenant).where(Tenant.id == user.tenant_id))).scalar_one()
    limit = plan_storage_limit(tenant.plan)
    used = await run_in_threadpool(storage_used_for_plan, tenant.plan, site.subdomain)
    if used + len(image_bytes) > limit:
        raise HTTPException(
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            f"Saving this would put you over your {tenant.plan} plan's "
            f"{limit // 1024 // 1024}MB storage limit. Delete unused media or upgrade your plan.",
        )

    return await run_in_threadpool(
        media.upload_image, image_bytes, subdomain=site.subdomain, category=payload.category
    )


@router.post(
    "/purchase-credits", status_code=status.HTTP_202_ACCEPTED,
    # New purchases need AI; a claim already submitted still settles through the
    # payment webhook, which never reads the plan.
    dependencies=[Depends(plan_gate.require_feature("ai"))],
)
async def submit_credit_purchase(payload: CreditPurchaseSubmit, user: CurrentUser, db: DB) -> dict:
    """Same self-serve "I already sent the money" boundary as
    app/api/billing.py's submit_manual_payment — persists a PaymentClaim
    (kind="image_credits", migrations/069) so app/api/public.py's
    bkash_sms_webhook has something to match trx_id against once the real
    deposit SMS arrives, same as a plan purchase. The email is still sent
    as a human-readable fallback for the case the SMS never arrives.
    """
    pack = ai_images.CREDIT_PACKS.get(payload.pack_id)
    if pack is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Unknown credit pack")

    tenant = (await db.execute(select(Tenant).where(Tenant.id == user.tenant_id))).scalar_one()
    claim = PaymentClaim(
        tenant_id=user.tenant_id,
        kind="image_credits",
        pack_id=payload.pack_id,
        credits=pack["credits"],
        amount_cents=pack["price_taka"] * 100,
        sender_number=payload.sender_number.strip(),
        trx_id=payload.trx_id.strip(),
        note=payload.note.strip() if payload.note else None,
    )
    await crud.save(db, claim)
    owner = (
        await db.execute(select(User).where(User.tenant_id == user.tenant_id, User.role == "owner"))
    ).scalars().first()

    subject, html_body, text_body = mailer.credit_purchase_submitted_email(
        tenant_name=tenant.name,
        tenant_slug=tenant.slug,
        owner_name=owner.full_name if owner else None,
        owner_email=owner.email if owner else "—",
        pack_name=pack["name"],
        credits=pack["credits"],
        amount_taka=pack["price_taka"],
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
