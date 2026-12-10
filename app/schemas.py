"""Pydantic request/response models — the API's contract.

Two rules followed throughout:

1. SEPARATE Create / Update / Read models per resource. It looks repetitive but
   prevents a real bug class: a single shared model lets a client PATCH fields
   they must never control (tenant_id, id, created_at). Here those fields simply
   do not exist on the input models, so they cannot be sent.

2. `*Update` models have every field optional, and routers apply them with
   `exclude_unset=True`, so PATCH means "change what I sent" — not "null
   everything I omitted".
"""

import re
import uuid
from datetime import datetime
from typing import Any, Generic, Literal, TypeVar

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    computed_field,
    field_validator,
    model_validator,
)

from app import contact_checks

T = TypeVar("T")


class ORMModel(BaseModel):
    # from_attributes lets a response model be built straight from a SQLAlchemy
    # object without a manual dict conversion step.
    model_config = ConfigDict(from_attributes=True)


class Page(BaseModel, Generic[T]):
    """Envelope for every list endpoint. Consistent shape means the admin panel
    writes ONE pagination component instead of one per resource."""

    items: list[T]
    total: int
    limit: int
    offset: int


# =============================================================================
#  Auth
# =============================================================================


class RegisterIn(BaseModel):
    email: EmailStr
    # max_length=72 matches bcrypt's hard limit — see app/security.py. Rejecting
    # here gives a clear validation error instead of silently truncating.
    password: str = Field(min_length=8, max_length=72)
    full_name: str | None = Field(default=None, max_length=120)
    # The organisation created alongside the first user.
    workspace_name: str = Field(min_length=2, max_length=80)


class GoogleCredentialIn(BaseModel):
    """The ID token (a JWT) Google's Sign-in button gives the browser.
    Verified server-side in app/google_auth.py, never trusted as-is."""

    credential: str = Field(min_length=20, max_length=4096)


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(max_length=72)
    # Blank when RECAPTCHA_SECRET_KEY isn't configured (local dev) — see
    # app/recaptcha.py, which then skips verification entirely rather than
    # locking everyone out for a feature that isn't set up yet.
    recaptcha_token: str = ""
    # Present only on a retry after a "please verify" challenge (v3 scored
    # too low) — see app/recaptcha.py's fallback flow.
    recaptcha_v2_token: str = ""
    # Client-generated, persisted in localStorage (never a cookie) — see
    # app/security.py's hash_device_id. Omitted/unrecognized -> OTP required;
    # a previously-verified device -> skip straight to real tokens.
    device_id: str | None = Field(default=None, max_length=200)


class LoginResultOut(BaseModel):
    """Either real tokens (device already trusted) OR an OTP challenge —
    never both. otp_required tells the frontend which shape it got."""

    otp_required: bool = False
    login_token: str | None = None
    access_token: str | None = None
    refresh_token: str | None = None
    token_type: str = "bearer"
    expires_in: int | None = None


class VerifyLoginOtpIn(BaseModel):
    otp: str = Field(min_length=6, max_length=6)
    device_id: str | None = Field(default=None, max_length=200)
    # Default True: the whole point of this feature is "not every login",
    # so the common case is "yes, remember this browser."
    remember_device: bool = True


class RefreshIn(BaseModel):
    refresh_token: str


class MeUpdate(BaseModel):
    # Email changes need re-verification (not built yet) and role/tenant are
    # controlled elsewhere, so neither belongs on this form.
    full_name: str | None = Field(default=None, max_length=120)
    phone: str | None = Field(default=None, max_length=32)
    timezone: str | None = Field(default=None, max_length=64)
    # No max_length — a preset avatar's generated SVG data: URI runs well
    # past any reasonable "URL" length, and TEXT has no real ceiling anyway.
    avatar_url: str | None = None


class ChangePasswordRequestOtpIn(BaseModel):
    current_password: str = Field(max_length=72)


class ChangePasswordConfirmIn(BaseModel):
    otp: str = Field(min_length=6, max_length=6)
    new_password: str = Field(min_length=8, max_length=72)


class ForgotPasswordRequestOtpIn(BaseModel):
    email: EmailStr
    recaptcha_token: str = ""
    recaptcha_v2_token: str = ""


class ForgotPasswordRequestOtpOut(BaseModel):
    # ALWAYS present, even when the email matches no account — see
    # app/security.py's create_password_reset_token docstring. The
    # frontend always moves to the "enter your code" step; only
    # /forgot-password/confirm's generic error distinguishes a real vs
    # fabricated code, exactly like a genuinely wrong one would.
    reset_token: str


class ForgotPasswordConfirmIn(BaseModel):
    otp: str = Field(min_length=6, max_length=6)
    new_password: str = Field(min_length=8, max_length=72)


class TenantBusinessOut(BaseModel):
    legal_name: str | None = None
    trade_name: str | None = None
    business_type: str | None = None
    trade_license: str | None = None
    tin: str | None = None
    billing_email: str | None = None


class TenantBusinessUpdate(BaseModel):
    legal_name: str | None = Field(default=None, max_length=200)
    trade_name: str | None = Field(default=None, max_length=200)
    business_type: str | None = Field(default=None, max_length=40)
    trade_license: str | None = Field(default=None, max_length=100)
    tin: str | None = Field(default=None, max_length=100)
    billing_email: str | None = Field(default=None, max_length=200)


class TenantNotificationPrefsOut(BaseModel):
    orders: bool
    low_stock: bool
    billing: bool
    marketing: bool


class TenantNotificationPrefsUpdate(BaseModel):
    orders: bool | None = None
    low_stock: bool | None = None
    billing: bool | None = None
    marketing: bool | None = None


class InvoiceOut(ORMModel):
    id: uuid.UUID
    invoice_number: str
    plan: str
    amount_cents: int
    currency: str
    period_label: str
    pdf_url: str | None
    issued_at: datetime


class ManualPaymentSubmit(BaseModel):
    """The self-serve "I sent the money" form on the dashboard's Billing
    page — see app/api/billing.py's submit_manual_payment. Only the plans a
    merchant can actually self-serve upgrade into; "trial"/"demo" aren't
    purchasable and a downgrade isn't something this flow handles."""

    plan: Literal["starter", "growth", "business"]
    # plans.BILLING_MONTHS. Defaults to one month for dashboard tabs opened before
    # the period choice existed.
    months: Literal[1, 3, 6, 12] = 1
    sender_number: str = Field(min_length=6, max_length=20)
    trx_id: str = Field(min_length=3, max_length=40)
    note: str | None = Field(default=None, max_length=500)


class CreditPurchaseSubmit(BaseModel):
    """The self-serve "I sent the money" form for an AI-image credit pack
    — same shape and same reasoning as ManualPaymentSubmit above, just a
    different SKU (credits, not a plan). See app/api/ai_images.py's
    submit_credit_purchase and app/ai_images.py's CREDIT_PACKS for the
    real pack -> credits/price mapping (never trust a client-supplied
    amount)."""

    pack_id: Literal["starter", "popular", "pro"]
    sender_number: str = Field(min_length=6, max_length=20)
    trx_id: str = Field(min_length=3, max_length=40)
    note: str | None = Field(default=None, max_length=500)


class ChatCreditPurchaseSubmit(BaseModel):
    """Same self-serve claim shape as CreditPurchaseSubmit above, for the
    OTHER currency — chat credits (app/chat_credits.py's CHAT_CREDIT_PACKS),
    not image credits. Kept as its own schema rather than a shared one so
    the two can never be confused for each other at the type level."""

    pack_id: Literal["starter", "popular", "pro"]
    sender_number: str = Field(min_length=6, max_length=20)
    trx_id: str = Field(min_length=3, max_length=40)
    note: str | None = Field(default=None, max_length=500)


class ImageDataIn(BaseModel):
    data_base64: str
    mime_type: str = Field(default="image/jpeg", max_length=40)


# Confirmed live against the real API (generationConfig.imageConfig.aspectRatio)
# before this list was written — Gemini rounds to the nearest dimensions it
# actually supports, these five cover square/portrait/landscape/story/wide
# without overwhelming the picker with options nobody needs.
ImageAspectRatio = Literal["1:1", "3:4", "4:3", "9:16", "16:9"]


class GenerateImageIn(BaseModel):
    """POST /ai/images/generate — either preset_id (a canned prompt from
    app/ai_image_presets.py) or a free-form prompt, not both required but
    at least one must resolve to real text (checked in the route). subject
    fills the preset's one {subject} substitution point — e.g. the product
    name, store name, or category name the merchant is generating for.
    reference_images lets a "make a cover photo from my product photo"
    generation ground itself in a real uploaded image, same as an edit."""

    preset_id: str | None = None
    prompt: str | None = Field(default=None, max_length=2000)
    subject: str | None = Field(default=None, max_length=200)
    tier: Literal["standard", "high_res", "premium"] = "standard"
    aspect_ratio: ImageAspectRatio = "1:1"
    reference_images: list[ImageDataIn] = Field(default_factory=list, max_length=3)
    # Merchant's with-text/without-text choice — see app/ai_image_presets.py's
    # TEXT MODEL docstring. Every preset supports both; this is what decides
    # whether its text_addon + TEXT_RENDER_QUALITY get appended, or
    # NO_TEXT_INSTRUCTION instead.
    include_text: bool = True
    # Exact copy the merchant wants rendered on the image (only used when
    # include_text is true). Empty/None for any of them = "let AI choose" —
    # the preset's own text_addon already tells the model to write copy that
    # fits the business, so a blank field is simply not overridden.
    headline: str | None = Field(default=None, max_length=80)
    description: str | None = Field(default=None, max_length=160)
    button_text: str | None = Field(default=None, max_length=30)
    # The onboarding "Site images" step's one-time free allowance (see
    # app/ai_images.py's claim_onboarding_free). Explicit opt-in on purpose:
    # a normal credit-paid generation never silently burns the free units,
    # and an exhausted allowance answers 402 instead of quietly charging.
    use_onboarding_free: bool = False


class EditImageIn(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000)
    tier: Literal["standard", "high_res", "premium"] = "standard"
    aspect_ratio: ImageAspectRatio = "1:1"
    source_image: ImageDataIn
    include_text: bool = True


class SaveImageToGalleryIn(BaseModel):
    image: ImageDataIn
    category: Literal["hero", "products", "categories", "events", "other"] = "other"


class GeneratedImageOut(BaseModel):
    image_base64: str
    mime_type: str
    credits_charged: int
    balance: int
    # What's left of the one-time onboarding allowance after this call.
    onboarding_free_remaining: int = 0


class TokenOut(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int  # seconds — lets the frontend refresh before expiry


class UserOut(ORMModel):
    id: uuid.UUID
    tenant_id: uuid.UUID
    email: str
    full_name: str | None
    phone: str | None
    timezone: str | None
    avatar_url: str | None
    role: str
    is_superadmin: bool
    created_at: datetime


class TenantOut(ORMModel):
    id: uuid.UUID
    slug: str
    name: str
    plan: str
    status: str
    business: TenantBusinessOut
    notifications: TenantNotificationPrefsOut
    # Only meaningful when plan == "trial" — the dashboard's trial badge
    # reads this to show a countdown; null for every other plan.
    trial_expires_at: datetime | None
    # Only meaningful for a paid plan — the Billing page's renewal-due
    # banner reads this the same way TrialBadge reads trial_expires_at.
    # Null for trial/demo.
    plan_renews_at: datetime | None
    # The period last paid for, and when a paid plan dropped to Free.
    plan_months: int = 1
    plan_lapsed_at: datetime | None = None
    created_at: datetime


class PlanLimitsOut(BaseModel):
    products: int | None  # None = unlimited
    storage_bytes: int
    orders_per_month: int | None  # None = unlimited
    stores: int
    ai_per_day: int
    events: int | None  # None = unlimited


class PlanUsageOut(BaseModel):
    products: int
    events: int
    stores: int
    orders_this_month: int
    blocked_this_month: int


class PlanInfoOut(BaseModel):
    key: str
    name: str
    features: list[str]
    limits: PlanLimitsOut
    # null when the usage query failed; the plan itself is still right.
    usage: PlanUsageOut | None
    # {plan: {months: total in cents}}, the only prices the dashboard may show.
    prices: dict[str, dict[int, int]] = {}


class MeOut(BaseModel):
    user: UserOut
    tenant: TenantOut
    # Filled by GET and PATCH /auth/me (app/plan_info.py).
    plan_info: PlanInfoOut | None = None


# =============================================================================
#  Templates
# =============================================================================


class TemplateOut(ORMModel):
    id: uuid.UUID
    key: str
    name: str
    description: str | None
    framework: str
    block_types: list[str]
    thumbnail_url: str | None
    preview_url: str | None
    price_cents: int


# =============================================================================
#  Sites
# =============================================================================

_SUBDOMAIN_RE = r"^[a-z0-9][a-z0-9-]{1,40}[a-z0-9]$"

# Hostnames that would collide with your own infrastructure if a customer took
# them. Blocking at signup is far easier than migrating a customer off one later.
RESERVED_SUBDOMAINS = {
    "www", "api", "admin", "app", "dashboard", "mail", "ftp", "cdn", "static",
    "assets", "blog", "docs", "help", "support", "status", "billing", "auth",
    "login", "test", "staging", "dev", "preview",
}


class SiteCreate(BaseModel):
    template_id: uuid.UUID
    name: str = Field(min_length=1, max_length=120)
    subdomain: str = Field(pattern=_SUBDOMAIN_RE)

    @field_validator("subdomain")
    @classmethod
    def not_reserved(cls, v: str) -> str:
        if v.lower() in RESERVED_SUBDOMAINS:
            raise ValueError(f"'{v}' is reserved. Please choose another subdomain.")
        return v.lower()


class SiteUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    # A REQUEST for a custom domain, not the live value: PATCH /sites/{id} stores it
    # as pending_custom_domain until it is connected (app/domains.py).
    custom_domain: str | None = None
    theme: dict[str, Any] | None = None
    # The sites.theme_rev the client's theme was built on. When sent with
    # `theme`, the write is refused with 409 if the theme has changed since —
    # see migrations/081. Optional so older dashboard tabs and server-side
    # writers (AI setup) keep working.
    theme_rev: int | None = None
    business: dict[str, Any] | None = None
    about: dict[str, Any] | None = None
    seo: dict[str, Any] | None = None
    shipping: dict[str, Any] | None = None
    faqs: list[dict[str, Any]] | None = None
    legal: dict[str, Any] | None = None
    fraud_rules: dict[str, Any] | None = None
    courier_rules: dict[str, Any] | None = None
    # Storefront chat assistant settings (migrations/084). Validated and
    # normalised by app/assistant/schemas.py, which is the only definition of
    # this column's shape.
    assistant: dict[str, Any] | None = None

    @field_validator("assistant")
    @classmethod
    def _valid_assistant(cls, v: dict[str, Any] | None) -> dict[str, Any] | None:
        if v is None:
            return v
        from app.assistant.schemas import AssistantSettings

        return AssistantSettings.model_validate(v).model_dump()

    @field_validator("shipping")
    @classmethod
    def _valid_free_delivery(cls, v: dict[str, Any] | None) -> dict[str, Any] | None:
        # Read at checkout to zero the delivery fee, so a bad value here would
        # change what real customers pay. Money is integer cents; 0 means off.
        if v is None or v.get("free_over_cents") is None:
            return v
        amount = v["free_over_cents"]
        if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
            raise ValueError("Free delivery amount must be a positive number")
        return {**v, "free_over_cents": amount or None}

    @field_validator("custom_domain")
    @classmethod
    def _valid_domain(cls, v: str | None) -> str | None:
        from app.domains import normalize_domain

        return normalize_domain(v)


class SiteSwitchTheme(BaseModel):
    """Change which template renders this site. Every template shares the
    exact same SiteEditorSettings contract (theme-types.ts), so the site's
    existing theme JSON, products, categories, and events all carry over
    unchanged — this only changes which storefront deployment renders
    them. See app/api/sites.py's switch_theme for the domain re-attach
    this triggers."""

    template_id: uuid.UUID


class SiteOut(ORMModel):
    id: uuid.UUID
    tenant_id: uuid.UUID
    template_id: uuid.UUID
    name: str
    subdomain: str
    custom_domain: str | None
    pending_custom_domain: str | None = None
    status: str
    theme: dict
    theme_rev: int = 0
    business: dict
    about: dict
    seo: dict
    shipping: dict
    faqs: list
    legal: dict
    fraud_rules: dict
    courier_rules: dict
    assistant: dict = {}
    screenshot_url: str | None
    published_at: datetime | None
    onboarding_completed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class AssistantQuestionOut(ORMModel):
    id: uuid.UUID
    site_id: uuid.UUID
    question: str
    lang: str
    times_asked: int
    status: str
    first_asked_at: datetime
    last_asked_at: datetime


class AssistantQuestionAnswer(BaseModel):
    """Turn an unanswered question into one of the merchant's written answers.
    `question` lets them tidy the wording first; it defaults to what shoppers typed."""

    answer: str = Field(min_length=1, max_length=800)
    question: str | None = Field(default=None, min_length=2, max_length=200)


class AssistantQuestionPatch(BaseModel):
    # 'answered' is only reachable through the answer endpoint, so a PATCH can
    # never mark a question done without actually creating the answer.
    status: Literal["open", "dismissed"]


class DomainStatusOut(BaseModel):
    """connected=None means the check itself couldn't be answered (no
    Vercel token configured, or the request failed) — distinct from
    connected=False (checked, and DNS genuinely isn't pointed at Vercel
    yet). The dashboard shows a third "unknown" state for None rather than
    a false negative."""

    domain: str
    connected: bool | None
    # True while this is a requested domain that has not connected yet.
    pending: bool = False


class ProvisionStatusOut(BaseModel):
    """Real progress signal for the "building your store" screen right
    after trial signup — see app/api/trial.py's complete(). published is
    always true by the time this is ever polled (POST /trial/complete
    commits it synchronously before returning tokens); domain_attached is
    the one genuinely async step, since JOB_ATTACH_DOMAIN is a queued
    Vercel API call. domain_attached=None means the check itself couldn't
    run (no Vercel token, or a Vite template with nothing to attach) —
    the frontend should treat that the same as done, not keep polling."""

    published: bool
    domain_attached: bool | None


# =============================================================================
#  Pages
# =============================================================================


class PageCreate(BaseModel):
    # "" is the homepage. Anything else is a path segment.
    slug: str = Field(default="", max_length=60, pattern=r"^$|^[a-z0-9][a-z0-9-]*$")
    title: str = Field(min_length=1, max_length=120)
    # Shape is checked against app/blocks.py in the router, not here — the
    # registry is the authority on block shape, and duplicating those rules in
    # Pydantic would guarantee the two drift apart.
    blocks: list[dict[str, Any]] = Field(default_factory=list)
    seo: dict[str, Any] = Field(default_factory=dict)
    sort_order: int = 0


class PageUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    blocks: list[dict[str, Any]] | None = None
    seo: dict[str, Any] | None = None
    is_published: bool | None = None
    sort_order: int | None = None


class PageOut(ORMModel):
    id: uuid.UUID
    site_id: uuid.UUID
    slug: str
    title: str
    blocks: list
    seo: dict
    is_published: bool
    sort_order: int
    updated_at: datetime


# =============================================================================
#  Commerce
# =============================================================================


class CategoryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    slug: str | None = None  # auto-derived from name when omitted
    description: str | None = None
    image_url: str | None = None
    banner_url: str | None = None
    icon: str | None = None
    parent_id: uuid.UUID | None = None
    sort_order: int = 0


class CategoryUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    slug: str | None = None
    description: str | None = None
    image_url: str | None = None
    banner_url: str | None = None
    icon: str | None = None
    parent_id: uuid.UUID | None = None
    sort_order: int | None = None
    is_active: bool | None = None


class CategoryOut(ORMModel):
    id: uuid.UUID
    site_id: uuid.UUID
    parent_id: uuid.UUID | None
    name: str
    slug: str
    description: str | None
    image_url: str | None
    banner_url: str | None
    icon: str | None
    sort_order: int
    is_active: bool
    created_at: datetime


class EventCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    slug: str | None = None  # auto-derived from name when omitted
    description: str | None = Field(default=None, max_length=2000)
    image_url: str | None = None
    cta_label: str = Field(default="Shop now", max_length=40)
    discount_percent: int = Field(ge=1, le=90)
    product_ids: list[uuid.UUID] = Field(default_factory=list)
    is_active: bool = False
    is_popup: bool = False
    image_only: bool = False


class EventUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    slug: str | None = None
    description: str | None = Field(default=None, max_length=2000)
    image_url: str | None = None
    cta_label: str | None = Field(default=None, max_length=40)
    discount_percent: int | None = Field(default=None, ge=1, le=90)
    product_ids: list[uuid.UUID] | None = None
    is_active: bool | None = None
    is_popup: bool | None = None
    image_only: bool | None = None


class EventOut(BaseModel):
    # Not an ORMModel: product_ids/product_count are derived from the
    # products relationship, not real columns — built explicitly by
    # app/api/events.py's _event_out() rather than model_validate(event).
    id: uuid.UUID
    site_id: uuid.UUID
    name: str
    slug: str
    description: str | None
    image_url: str | None
    cta_label: str
    discount_percent: int
    is_active: bool
    is_popup: bool
    image_only: bool
    product_ids: list[uuid.UUID]
    product_count: int
    created_at: datetime


class ProductFeature(BaseModel):
    """One icon-callout on the storefront product page (e.g. "Free
    delivery" / "Worldwide shipping over ৳2,500"). Pydantic validates the
    shape here the same way validate_variants does for attributes.variants —
    this one's simple enough not to need its own module."""

    title: str = Field(min_length=1, max_length=60)
    description: str = Field(default="", max_length=200)
    # lucide-react icon name (kebab-case, e.g. "truck", "shield-check") — the
    # SAME icon library/picker as category icons, so a merchant already knows
    # this control. None means "not chosen yet"; the storefront falls back to
    # a neutral default icon, never a guess from the title text.
    icon: str | None = Field(default=None, max_length=40)


class ProductDeliveryCharge(BaseModel):
    """One delivery-charge option a merchant offers for a product (e.g.
    "Inside Dhaka" for ৳60) — a snapshot of one of the site's shipping
    locations (Site Settings → Shipping) at the time it was added, not a
    live reference. If the merchant later edits that location's price in
    Settings, products that already added it keep the price they had —
    same "snapshot, don't silently reprice" instinct as order_items."""

    name: str = Field(min_length=1, max_length=60)
    charge_cents: int = Field(ge=0)


class ProductCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    slug: str | None = None
    sku: str | None = Field(default=None, max_length=60)
    # Rich HTML from the dashboard's editor — max_length is generous (a
    # product page is not a novel) but exists so no one JSONB-bombs the row.
    description: str | None = Field(default=None, max_length=20_000)
    short_description: str | None = Field(default=None, max_length=300)
    # ge=0 — a negative price is nonsense, and the database CHECK agrees. Both
    # layers guard it: the API gives a friendly 422, the database is the backstop.
    price_cents: int = Field(default=0, ge=0)
    compare_at_cents: int | None = Field(default=None, ge=0)
    cost_price_cents: int | None = Field(default=None, ge=0)
    currency: str = Field(default="USD", min_length=3, max_length=3)
    stock: int = 0
    track_stock: bool = True
    category_id: uuid.UUID | None = None
    images: list[dict[str, Any]] = Field(default_factory=list)
    attributes: dict[str, Any] = Field(default_factory=dict)
    video_url: str | None = Field(default=None, max_length=2000)
    serial_number: str | None = Field(default=None, max_length=100)
    unit: str | None = Field(default=None, max_length=20)
    initial_sold_count: int = Field(default=0, ge=0)
    free_delivery: bool = True
    delivery_charge_cents: int | None = Field(default=None, ge=0)
    delivery_charges: list[ProductDeliveryCharge] = Field(default_factory=list, max_length=10)
    features: list[ProductFeature] = Field(default_factory=list, max_length=8)


class ProductUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    slug: str | None = None
    sku: str | None = Field(default=None, max_length=60)
    description: str | None = Field(default=None, max_length=20_000)
    short_description: str | None = Field(default=None, max_length=300)
    price_cents: int | None = Field(default=None, ge=0)
    compare_at_cents: int | None = Field(default=None, ge=0)
    cost_price_cents: int | None = Field(default=None, ge=0)
    stock: int | None = None
    track_stock: bool | None = None
    category_id: uuid.UUID | None = None
    images: list[dict[str, Any]] | None = None
    attributes: dict[str, Any] | None = None
    is_active: bool | None = None
    video_url: str | None = Field(default=None, max_length=2000)
    serial_number: str | None = Field(default=None, max_length=100)
    unit: str | None = Field(default=None, max_length=20)
    initial_sold_count: int | None = Field(default=None, ge=0)
    free_delivery: bool | None = None
    delivery_charge_cents: int | None = Field(default=None, ge=0)
    delivery_charges: list[ProductDeliveryCharge] | None = Field(default=None, max_length=10)
    features: list[ProductFeature] | None = Field(default=None, max_length=8)


class ProductOut(ORMModel):
    id: uuid.UUID
    site_id: uuid.UUID
    category_id: uuid.UUID | None
    sku: str | None
    name: str
    slug: str
    description: str | None
    short_description: str | None
    price_cents: int
    compare_at_cents: int | None
    # Merchant's own cost basis — dashboard-only, this ProductOut is never
    # used to render a public/storefront response (see _public_product in
    # app/api/public.py, which builds its own dict by hand instead).
    cost_price_cents: int | None
    currency: str
    stock: int
    track_stock: bool
    images: list
    attributes: dict
    is_active: bool
    # Hidden from the store by the Free plan's limit (app/plan_lapse.py).
    plan_hidden: bool = False
    video_url: str | None
    serial_number: str | None
    unit: str | None
    # A merchant-entered starting count, NOT derived from real order history —
    # the storefront adds this to actual completed-order counts to show
    # "X sold" without a brand-new product looking untested. Dashboard UI
    # should label it accordingly so it's never mistaken for real analytics.
    initial_sold_count: int
    free_delivery: bool
    delivery_charge_cents: int | None
    delivery_charges: list[ProductDeliveryCharge]
    features: list[ProductFeature]
    created_at: datetime


class OrderItemIn(BaseModel):
    product_id: uuid.UUID
    quantity: int = Field(ge=1, le=1000)


class OrderCreate(BaseModel):
    # Buyer details as a free-form object: what a florist needs to collect is not
    # what a consultancy needs. Validated shape would fight that variety.
    customer: dict[str, Any] = Field(default_factory=dict)
    items: list[OrderItemIn] = Field(min_length=1)
    shipping_cents: int = Field(default=0, ge=0)
    tax_cents: int = Field(default=0, ge=0)
    notes: str | None = None
    meta: dict[str, Any] = Field(default_factory=dict)
    # "storefront" (the default — a dashboard-entered order not otherwise
    # distinguished) or "pos" (the New Sale / walk-in screen). See
    # migrations/038_order_channel.sql.
    channel: Literal["storefront", "pos"] = "storefront"


# =============================================================================
#  Public checkout — what a real customer submits from the storefront
# =============================================================================
# Deliberately separate from OrderCreate/OrderItemIn above (the dashboard's
# own "create an order manually" endpoint): shipping_cents there is trusted
# from the request because it's an authenticated merchant typing it in. Here
# it must never be — an anonymous visitor could set it to 0. The public
# endpoint (app/api/public.py) computes it server-side from each product's
# own delivery_charges, the same way templates/aurora's CartContext.tsx
# computes it client-side for display, so the number the customer sees on
# the checkout page and the number that gets charged agree.


class PublicOrderItemIn(BaseModel):
    product_id: uuid.UUID
    quantity: int = Field(ge=1, le=100)
    # Matches one of the product's attributes.combinations[].key (see
    # app/products.py). Required by app/api/public.py's create_public_order
    # whenever the product actually has combinations defined — a product
    # with none is unaffected and this stays null, exactly today's behavior.
    variant_key: str | None = Field(default=None, max_length=200)


class AbandonedCheckoutCapture(BaseModel):
    """Sent once a shopper's phone passes validation during checkout, before
    they submit the order — see app/api/public.py's
    capture_abandoned_checkout. Same item shape as PublicOrderCreate; a
    subset of the real cart is fine, this is best-effort visibility, not a
    binding record."""

    phone: str = Field(min_length=1, max_length=40)
    items: list[PublicOrderItemIn] = Field(min_length=1)


class AbandonedCheckoutItemOut(BaseModel):
    product_id: uuid.UUID
    name: str
    quantity: int


class AbandonedCheckoutOut(ORMModel):
    id: uuid.UUID
    phone: str
    items: list[AbandonedCheckoutItemOut]
    subtotal_cents: int
    converted_at: datetime | None
    created_at: datetime
    updated_at: datetime


class PageViewIn(BaseModel):
    """One storefront page load — see app/models.py's PageView. No
    recaptcha here (unlike checkout/contact): a page view isn't a
    meaningful action worth interrupting with a challenge, and the
    generous rate limit on this endpoint is the actual abuse guard."""

    path: str = Field(min_length=1, max_length=500)
    referrer: str | None = Field(default=None, max_length=500)
    session_id: str = Field(min_length=1, max_length=100)


class PublicOrderCreate(BaseModel):
    # Whatever the checkout form collects — name, phone, email, address,
    # city, postal code. Free-form for the same reason OrderCreate.customer
    # is: what one storefront's checkout asks for isn't universal.
    customer: dict[str, Any] = Field(default_factory=dict)
    items: list[PublicOrderItemIn] = Field(min_length=1)
    # Matches one of the delivery_charges names on the ordered products, or
    # null if none of them charge for delivery. Selects WHICH configured
    # charge applies; the actual cents come from the product row, not here.
    delivery_location: str | None = Field(default=None, max_length=120)
    payment_method: str = Field(default="cod", max_length=40)
    # Required for manual payment (bKash/Nagad/Rocket transfer) — the
    # merchant has no other way to match a submitted payment to this order.
    transaction_id: str | None = Field(default=None, max_length=100)
    notes: str | None = Field(default=None, max_length=2000)
    # Client-generated persistent token from the storefront's own
    # localStorage (see templates/*/lib/device.ts's getOrCreateDeviceId) —
    # NOT the analytics-only pageview session_id, a dedicated identity for
    # fraud checks. Optional/backward-compatible: any storefront build that
    # predates this field simply omits it, and the pending-lock/cooldown
    # checks in app/api/public.py no-op when it's absent.
    device_id: str | None = Field(default=None, max_length=200)
    # Meta browser identifiers (the _fbp / _fbc cookies), passed through to the
    # server-side Purchase event so Meta can join it to the ad click. Optional
    # and format-checked: they are echoed to a third party.
    fbp: str | None = Field(default=None, max_length=200, pattern=r"^[A-Za-z0-9._\-]*$")
    fbc: str | None = Field(default=None, max_length=300, pattern=r"^[A-Za-z0-9._\-]*$")
    # Blank when RECAPTCHA_SECRET_KEY isn't configured — see app/recaptcha.py.
    recaptcha_token: str = ""
    # Present only on a retry after a "please verify" challenge (v3 scored
    # too low) — see app/recaptcha.py's fallback flow.
    recaptcha_v2_token: str = ""

    @model_validator(mode="after")
    def manual_needs_transaction_id(self) -> "PublicOrderCreate":
        if self.payment_method == "manual" and not (self.transaction_id or "").strip():
            raise ValueError("Manual payment requires a transaction ID.")
        return self


class PublicOrderItemOut(BaseModel):
    name: str
    quantity: int
    unit_price_cents: int
    total_cents: int
    # Set only when an active Event's discount applied to this line at sale
    # time — read straight from OrderItem's snapshot columns, so it keeps
    # showing correctly even after the event is edited/deleted later.
    event_name: str | None = None
    event_discount_percent: int | None = None


class PublicOrderOut(BaseModel):
    """Deliberately minimal — just enough for a checkout confirmation
    screen. Not ORMModel/OrderOut: this is public-facing, so it should never
    grow a field by inheriting whatever the internal Order model gains."""

    order_number: str
    items: list[PublicOrderItemOut]
    subtotal_cents: int
    shipping_cents: int
    total_cents: int
    currency: str
    delivery_location: str | None
    created_at: datetime


class CourierBulkBookIn(BaseModel):
    """Either an explicit set of orders, or a filter — never both used at
    once (order_ids wins if present). See commerce.py's bulk_book_orders_courier."""

    order_ids: list[uuid.UUID] | None = None
    status: str | None = None
    date_from: datetime | None = None
    date_to: datetime | None = None


class OrderUpdate(BaseModel):
    # Only status and notes. Totals are immutable history — see the comment in
    # migrations/003_commerce.sql about why an order must not be recomputed.
    status: str | None = None
    notes: str | None = None

    @field_validator("status")
    @classmethod
    def valid_status(cls, v: str | None) -> str | None:
        allowed = {"pending", "paid", "fulfilled", "cancelled", "refunded"}
        if v is not None and v not in allowed:
            raise ValueError(f"status must be one of: {', '.join(sorted(allowed))}")
        return v


class OrderItemOut(ORMModel):
    id: uuid.UUID
    product_id: uuid.UUID | None
    name_snapshot: str
    sku_snapshot: str | None
    unit_price_cents: int
    quantity: int
    total_cents: int
    image_url_snapshot: str | None = None


class PlatformContactIn(BaseModel):
    """Landing site's own "Contact Us" — platform-level, not tied to any
    merchant's storefront (that's InquiryCreate below, a separate thing)."""

    first_name: str = Field(min_length=1, max_length=80)
    last_name: str = Field(min_length=1, max_length=80)
    email: EmailStr
    phone: str | None = Field(default=None, max_length=32)
    message: str = Field(min_length=1, max_length=2000)
    recaptcha_token: str = ""
    recaptcha_v2_token: str = ""

    @field_validator("email")
    @classmethod
    def _real_email(cls, value: str) -> str:
        return contact_checks.clean_signup_email(value)

    @field_validator("phone")
    @classmethod
    def _real_phone(cls, value: str | None) -> str | None:
        return _validate_bd_phone(value)


class InquiryCreate(BaseModel):
    """Public — no auth. Shape is deliberately loose: each site's ContactForm
    block declares its own subset of fields (name/email/phone/message/...), so
    validating specific keys here would fight the registry instead of matching
    it. Length caps exist so a malicious visitor can't stuff megabytes into one
    JSONB row."""

    data: dict[str, Any] = Field(default_factory=dict, max_length=20)
    # Blank when RECAPTCHA_SECRET_KEY isn't configured — see app/recaptcha.py.
    recaptcha_token: str = ""
    # Present only on a retry after a "please verify" challenge (v3 scored
    # too low) — see app/recaptcha.py's fallback flow.
    recaptcha_v2_token: str = ""

    @field_validator("data")
    @classmethod
    def bounded_values(cls, v: dict[str, Any]) -> dict[str, Any]:
        for key, value in v.items():
            if isinstance(value, str) and len(value) > 5000:
                raise ValueError(f"'{key}' is too long (max 5000 characters)")
        return v


class InquiryOut(ORMModel):
    id: uuid.UUID
    site_id: uuid.UUID
    data: dict
    status: str
    created_at: datetime


class OrderOut(ORMModel):
    id: uuid.UUID
    site_id: uuid.UUID
    order_number: str
    customer: dict
    customer_id: uuid.UUID | None
    status: str
    subtotal_cents: int
    shipping_cents: int
    tax_cents: int
    total_cents: int
    currency: str
    notes: str | None
    # payment_method / delivery_location / transaction_id — see
    # app/api/public.py's create_public_order for what's actually written
    # here. Merchant-facing only; never exposed on PublicOrderOut.
    meta: dict
    items: list[OrderItemOut]
    channel: str
    device_id: str | None
    # Null only when hidden by the plan (app/basic_plan.py); the column isn't.
    fraud_status: str | None
    fraud_reason: str | None
    ip_address: str | None
    courier_provider: str | None
    courier_consignment_id: str | None
    courier_tracking_code: str | None
    delivery_status: str | None
    created_at: datetime

    @field_validator("ip_address", mode="before")
    @classmethod
    def _stringify_ip(cls, value: object) -> object:
        # Same asyncpg inet -> ipaddress.IPv4Address/IPv6Address coercion as
        # FraudIpBlocklistEntryOut — see that schema's identical validator.
        return str(value) if value is not None else value


# =============================================================================
#  Customers
# =============================================================================
# No CustomerCreate — records are created implicitly the first time a phone
# number places an order (see commerce.py's create_order), never through a
# direct "add a customer" form. Merchants can only rename/annotate one that
# already exists.


class CustomerUpdate(BaseModel):
    name: str | None = None
    email: str | None = None


class CustomerOut(ORMModel):
    id: uuid.UUID
    site_id: uuid.UUID
    phone: str
    name: str | None
    email: str | None
    created_at: datetime
    updated_at: datetime


class RiskScoreSignalsOut(BaseModel):
    previous_orders: int
    delivered: int
    cancelled: int
    # Percent (0-100), or null when there's no resolved (delivered/
    # cancelled) delivery history yet to compute one from.
    delivery_success_rate: int | None
    cod_orders: int
    # Null when there's no current order to compare a device against.
    device_known: bool | None
    ip_blocklisted: bool
    has_open_duplicate_order: bool
    courier_history_available: bool
    confirmed_fraud_history: bool


class RiskScoreOut(BaseModel):
    score: int
    label: str
    signals: RiskScoreSignalsOut


class CustomerDetailOut(CustomerOut):
    # Computed from this customer's linked orders, not stored — see
    # get_customer in app/api/commerce.py. Only orders created after this
    # feature shipped are linked, so totals reflect linked history, not
    # necessarily every order this phone number has ever placed.
    order_count: int
    total_spent_cents: int
    last_order_at: datetime | None
    orders: list[OrderOut]
    # See app/risk_score.py — rule-based, computed fresh on every read, not
    # stored (the underlying signals change on every new order).
    risk_score: RiskScoreOut


# =============================================================================
#  Courier connections
# =============================================================================
# Shape matches dashboard/lib/api/courier.ts's contract exactly — that file
# was the spec this was built against, not the other way around.


class SteadfastConnectIn(BaseModel):
    api_key: str = Field(min_length=1, max_length=200)
    secret_key: str = Field(min_length=1, max_length=200)
    base_url: str | None = None
    label: str | None = Field(default=None, max_length=80)


class RedxConnectIn(BaseModel):
    access_token: str = Field(min_length=1, max_length=1000)
    base_url: str | None = None
    label: str | None = Field(default=None, max_length=80)


class PathaoConnectIn(BaseModel):
    client_id: str = Field(min_length=1, max_length=200)
    client_secret: str = Field(min_length=1, max_length=200)
    username: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=200)
    base_url: str | None = None
    label: str | None = Field(default=None, max_length=80)


class EcourierConnectIn(BaseModel):
    # eCourier's own docs confirm only username + password — no separate API
    # key. See app/api/courier.py's connect_ecourier for why there's no live
    # verification call here (no documented safe/read-only endpoint exists).
    username: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=200)
    label: str | None = Field(default=None, max_length=80)


class CourierConnectionOut(ORMModel):
    id: uuid.UUID
    site_id: uuid.UUID
    provider: str
    status: str
    # Deliberately NOT api_key_encrypted/secret_key_encrypted — those columns
    # have no field here at all, so a future careless edit to this schema
    # can't accidentally leak ciphertext (or worse, plaintext) to the client.
    api_key_hint: str
    label: str | None
    last_verified_at: datetime | None
    created_at: datetime
    updated_at: datetime
    # Shown to the merchant once, then re-shown every time they view this
    # connection — see migrations/058's comment for why re-displaying this
    # (unlike api_key/secret_key) is safe. None for providers that don't
    # support a delivery-status webhook yet.
    webhook_secret: str | None = None

    @computed_field
    @property
    def webhook_url(self) -> str | None:
        if self.webhook_secret is None:
            return None
        from app.config import settings

        return f"{settings.api_base_url}/public/webhooks/{self.provider}/{self.site_id}"


# =============================================================================
#  Payment connections
# =============================================================================
# Shape matches dashboard/lib/api/payments.ts's contract — mirrors the
# courier connection pattern above. Providers with no credentials (cod,
# manual) leave api_key/secret_key unset; only config is used.

PaymentProvider = Literal["cod", "manual", "bkash", "nagad", "sslcommerz", "rocket"]


class PaymentConnectIn(BaseModel):
    label: str | None = Field(default=None, max_length=80)
    # Non-secret settings — which of these apply depends on the provider,
    # validated server-side in app/api/payments.py rather than here, since
    # "required for this provider" isn't expressible per-field in one model
    # shared by six very different providers.
    cod_fee_cents: int | None = Field(default=None, ge=0)
    payment_number: str | None = Field(default=None, max_length=32)
    wallets: list[Literal["bkash", "nagad", "rocket"]] | None = None
    merchant_id: str | None = Field(default=None, max_length=120)
    # Gateway credentials — only meaningful for bkash/nagad/sslcommerz/rocket.
    # api_key/secret_key double as store_id/store_passwd for sslcommerz and
    # app_key/app_secret for bkash — same two slots, different provider's
    # names for them. sandbox defaults True: a newly connected gateway
    # should never point at production money by accident.
    api_key: str | None = Field(default=None, min_length=1, max_length=200)
    secret_key: str | None = Field(default=None, min_length=1, max_length=200)
    sandbox: bool = True
    # bkash only.
    username: str | None = Field(default=None, min_length=1, max_length=200)
    password: str | None = Field(default=None, min_length=1, max_length=200)
    # nagad only — PEM blocks, meaningfully longer than the other fields.
    merchant_private_key: str | None = Field(default=None, min_length=1, max_length=4000)
    nagad_public_key: str | None = Field(default=None, min_length=1, max_length=4000)


class PaymentConnectionOut(ORMModel):
    id: uuid.UUID
    site_id: uuid.UUID
    provider: str
    status: str
    label: str | None
    config: dict
    # Deliberately NOT api_key_encrypted/secret_key_encrypted — same rule as
    # CourierConnectionOut above.
    api_key_hint: str | None
    last_verified_at: datetime | None
    created_at: datetime
    updated_at: datetime


# =============================================================================
#  Marketing connections (Meta Conversions API)
# =============================================================================
# Client-side pixel IDs (Meta Pixel, TikTok Pixel, GTM container) are NOT
# here — they're non-secret and live in sites.seo, read/written through the
# existing SiteUpdate/SiteOut above, same as google_analytics/facebook_pixel.


class MetaCapiConnectIn(BaseModel):
    access_token: str = Field(min_length=1, max_length=500)


class MetaCapiSettingsIn(BaseModel):
    """The test code from Meta Events Manager > Test events (or null to switch
    test mode off). Letters and digits only, so it can't carry anything odd."""

    test_event_code: str | None = Field(default=None, max_length=40, pattern=r"^[A-Za-z0-9]*$")


class MarketingConnectionOut(ORMModel):
    id: uuid.UUID
    site_id: uuid.UUID
    provider: str
    status: str
    # Deliberately NOT access_token_encrypted — same rule as
    # CourierConnectionOut above.
    access_token_hint: str
    # Tracking health, filled in by the worker after each server event.
    test_event_code: str | None = None
    events_sent: int = 0
    events_failed: int = 0
    last_event_at: datetime | None = None
    last_error: str | None = None
    last_error_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


# =============================================================================
#  Superadmin — platform operator, cross-tenant. See app/api/superadmin.py.
# =============================================================================

TenantPlan = Literal["free", "trial", "demo", "starter", "growth", "business"]
TenantStatus = Literal["active", "suspended", "cancelled", "payment_overdue"]


class SuperAdminStatsOut(BaseModel):
    total_tenants: int
    total_users: int
    active_users: int
    new_tenants_7d: int
    tenants_by_plan: dict[str, int]
    tenants_by_status: dict[str, int]
    active_trials: int


class SuperAdminSiteOut(ORMModel):
    """One row per storefront a tenant owns — real subdomain/custom_domain,
    not guessed from the tenant slug. A Business-plan tenant can have up to
    3, so both SuperAdminTenantOut and SuperAdminUserOut carry a list, never
    a single "the" site."""

    id: uuid.UUID
    subdomain: str
    custom_domain: str | None
    status: str
    template_key: str | None
    # The storefront's display name and uploaded logo (theme.logoImage when
    # logoType is "image"), so admin tables can show the brand, not initials.
    name: str | None = None
    logo_url: str | None = None
    pending_custom_domain: str | None = None


class SuperAdminTenantOut(ORMModel):
    id: uuid.UUID
    slug: str
    name: str
    plan: str
    status: str
    created_at: datetime
    # Legal/tax identity — same TenantBusinessOut shape the tenant's own
    # dashboard reads/writes (app/api/auth.py's update_tenant_business), just
    # surfaced read-only here so an operator can see it without DB access.
    business: TenantBusinessOut
    site_count: int
    category_count: int
    product_count: int
    order_count: int
    user_count: int
    # How many Invoice rows exist for this tenant (app/models.py's Invoice —
    # event-triggered at trial-start/plan-change, not a recurring monthly
    # job). Paired with created_at in the dashboard so an operator can spot
    # a tenant whose invoice count looks low for how long they've been
    # active, instead of only seeing a raw signup date.
    invoice_count: int
    # Provider keys present in {payment,courier}_connections for this
    # tenant, regardless of connection status — "added or not", not "still
    # verified". A row existing means someone configured it at some point.
    payment_providers: list[str]
    courier_providers: list[str]
    # Only meaningful when plan == "trial" — null for every other plan.
    trial_expires_at: datetime | None
    # Only meaningful for a paid plan — null for trial/demo. See
    # app/api/superadmin.py's confirm_plan_renewal for how this advances.
    plan_renews_at: datetime | None
    # Real spendable AI-image-generation balance — see app/ai_images.py.
    # Advances only via a confirmed credit-pack purchase or this router's
    # own grant_image_credits, never automatically.
    ai_image_credits: int
    # Real spendable chat-credit balance (spent only once the free daily
    # cap runs out) — see app/chat_credits.py and this router's own
    # grant_chat_credits.
    chat_credits: int
    # The owner User's own last_login_at — "check their activity" without a
    # separate activity-log system; joined in by the router, not a Tenant
    # column.
    owner_last_login_at: datetime | None
    # Which template this tenant's site actually uses — joined from
    # Site.template_id, not a duplicate Tenant-level column (that would be
    # a second source of truth for something a real FK already answers).
    template_key: str | None
    # Real subdomain/custom_domain per site — see SuperAdminSiteOut. This is
    # the actual answer to "what's their live URL," which template_key alone
    # can't tell an operator.
    sites: list[SuperAdminSiteOut] = []


class SuperAdminUserOut(ORMModel):
    id: uuid.UUID
    tenant_id: uuid.UUID
    # Not on the User model itself — the router joins Tenant to fill this in,
    # since a flat user list with only a tenant_id UUID is useless to scan.
    tenant_name: str
    email: str
    full_name: str | None
    # Real column on User (app/models.py) — was collected at signup/account
    # settings but never surfaced here, so an operator had no way to reach a
    # merchant by phone without a DB query.
    phone: str | None
    role: str
    is_active: bool
    is_superadmin: bool
    last_login_at: datetime | None
    created_at: datetime
    # The picture the user chose in their account settings (an upload or one of
    # the preset avatars). None means they never picked one.
    avatar_url: str | None = None
    # Which storefront(s) this user's tenant actually runs — see
    # SuperAdminTenantOut.sites' own comment. Duplicated onto the user here
    # (not just the tenant) because an operator looking at a user is usually
    # trying to answer "whose site is this," not "which tenant owns them."
    sites: list[SuperAdminSiteOut] = []


class SuperAdminAccountCreateIn(BaseModel):
    """A brand new paying customer — tenant + owner login + their one site,
    all together. Mirrors scripts/create_account.py's prompts exactly; this
    endpoint is what replaces running that script by hand."""

    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=8, max_length=72)
    workspace_name: str = Field(min_length=1, max_length=120)
    full_name: str | None = Field(default=None, max_length=120)
    plan: TenantPlan = "starter"
    template_key: str = Field(min_length=1, max_length=60)
    site_name: str = Field(min_length=1, max_length=120)
    subdomain: str = Field(min_length=1, max_length=63)


class SuperAdminUserCreateIn(BaseModel):
    """A second login under an EXISTING tenant (a customer's teammate) — not
    a new customer. Use SuperAdminAccountCreateIn for that."""

    tenant_id: uuid.UUID
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=8, max_length=72)
    full_name: str | None = Field(default=None, max_length=120)
    role: Literal["owner", "admin", "member"] = "member"


class SuperAdminUserUpdate(BaseModel):
    role: Literal["owner", "admin", "member"] | None = None
    is_active: bool | None = None
    is_superadmin: bool | None = None
    # Set only to force-reset a password (e.g. a locked-out customer) — never
    # returned, and the plaintext is never logged/stored past this request.
    new_password: str | None = Field(default=None, min_length=8, max_length=72)


class SuperAdminTenantUpdate(BaseModel):
    plan: TenantPlan | None = None
    status: TenantStatus | None = None


class GrantImageCreditsIn(BaseModel):
    """Superadmin's manual "credits verified, grant them" action — see
    app/api/superadmin.py's grant_image_credits. amount is always positive;
    there's no negative-grant path here on purpose, a correction to an
    over-grant is a support-tracked exception, not a routine action."""

    amount: int = Field(gt=0, le=10000)
    note: str | None = Field(default=None, max_length=200)


class GrantChatCreditsIn(BaseModel):
    """Same shape as GrantImageCreditsIn above, for chat_credits instead —
    see app/api/superadmin.py's grant_chat_credits."""

    amount: int = Field(gt=0, le=100000)
    note: str | None = Field(default=None, max_length=200)


# =============================================================================
#  Trial signup — self-serve, creates a real Tenant+User immediately on
#  plan="trial". Pre-verification state (email/password/OTP/shop basics)
#  lives in Redis, not Postgres — see app/api/trial.py's module docstring.
# =============================================================================


def _validate_bd_phone(value: str | None) -> str | None:
    # All 7 real BD mobile operator prefixes — accepts +8801XXXXXXXXX,
    # 8801XXXXXXXXX, or bare 01XXXXXXXXX (spaces/dashes stripped), always
    # normalizes to the bare 11-digit local form so every stored phone
    # number looks the same regardless of how the frontend sent it. Same
    # pattern as app/api/public.py's own BD phone validator.
    if value is None or not value.strip():
        return None
    digits = re.sub(r"\D", "", value)
    if digits.startswith("880"):
        digits = "0" + digits[3:]
    if not re.match(r"^01[3-9]\d{8}$", digits):
        raise ValueError("Please enter a valid Bangladeshi mobile number (e.g. 01XXXXXXXXX).")
    if contact_checks.is_fake_bd_phone(digits):
        raise ValueError("Please enter your real mobile number.")
    return digits


class TrialStartIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=72)
    full_name: str | None = Field(default=None, max_length=120)
    recaptcha_token: str = ""
    recaptcha_v2_token: str = ""

    @field_validator("email")
    @classmethod
    def _real_email(cls, value: str) -> str:
        return contact_checks.clean_signup_email(value)

    @field_validator("password")
    @classmethod
    def _password_strength(cls, value: str) -> str:
        # Basic, standard rules — not requiring a special character on top:
        # length + mixed case + a digit is the well-understood floor that
        # doesn't make someone give up mid-signup over a password rule.
        # Checked server-side because the frontend's own strength meter is
        # a UX nicety, never the actual enforcement.
        if not any(c.isupper() for c in value):
            raise ValueError("Password needs at least one uppercase letter.")
        if not any(c.islower() for c in value):
            raise ValueError("Password needs at least one lowercase letter.")
        if not any(c.isdigit() for c in value):
            raise ValueError("Password needs at least one number.")
        return value


class TrialSignupTokenOut(BaseModel):
    signup_token: str
    email_verified: bool
    # Only filled in by /trial/details: whether the wizard must now show the SMS
    # code step, and whether this number was already proved (same number kept).
    phone_code_required: bool = False
    phone_verified: bool = False


class TrialResendOtpIn(BaseModel):
    signup_token: str


class TrialVerifyOtpIn(BaseModel):
    signup_token: str
    otp: str = Field(min_length=6, max_length=6)


class TrialPhoneVerifyIn(BaseModel):
    signup_token: str
    otp: str = Field(min_length=6, max_length=6)


class TrialDetailsIn(BaseModel):
    signup_token: str
    shop_name: str = Field(min_length=1, max_length=120)
    # Required: it's how we reach a new merchant, and the step could be skipped.
    phone: str = Field(max_length=32)
    tagline: str | None = Field(default=None, max_length=160)
    # Free string, not a backend enum — same convention as the dashboard's
    # own onboarding (step-shop-basics.tsx's Shop category/niche select),
    # which stores this identical value straight into Site.business.type
    # with no server-side allowlist either. Keeping the option list itself
    # frontend-only means adding a category later needs no backend change.
    category: str | None = Field(default=None, max_length=40)
    # Lead details from the sign-up form, all optional. Social pages are typed
    # free-form (link or username); app/social_links.py decides what is safe
    # to publish. WhatsApp and district are never published.
    whatsapp: str | None = Field(default=None, max_length=32)
    facebook: str | None = Field(default=None, max_length=200)
    instagram: str | None = Field(default=None, max_length=200)
    tiktok: str | None = Field(default=None, max_length=200)
    youtube: str | None = Field(default=None, max_length=200)
    district: str | None = Field(default=None, max_length=60)

    @field_validator("phone")
    @classmethod
    def _phone(cls, value: str) -> str:
        phone = _validate_bd_phone(value)
        if phone is None:
            raise ValueError("Please enter your mobile number.")
        return phone

    @field_validator("whatsapp")
    @classmethod
    def _whatsapp(cls, value: str | None) -> str | None:
        return _validate_bd_phone(value)


class TrialThemeIn(BaseModel):
    """Client-side-only choice until POST /trial/complete — see
    app/api/trial.py. Colors/fonts, not a full theme editor payload; a
    trial site starts from the chosen template's own defaults otherwise."""

    primary_color: str | None = Field(default=None, max_length=20)
    # Maps to Site.theme.displayFont/bodyFont — the same two keys the real
    # theme editor reads (see dashboard/components/themes/editor/
    # editor-types.ts). `font` here is the heading/display choice; keeping
    # the wire name as `font` since that's what the wizard's already-shipped
    # request body calls it, but it must land under `displayFont` in the
    # stored theme, not a `font` key nothing else reads.
    font: str | None = Field(default=None, max_length=60)
    body_font: str | None = Field(default=None, max_length=60)


class TrialAttributionIn(BaseModel):
    """Where a signup came from: the ad click's utm_* and fbclid, kept by the
    landing site (landing/lib/meta.ts) from the first page they landed on.
    Every field optional and length-capped; it's marketing data, not trusted
    for anything else."""

    utm_source: str | None = Field(default=None, max_length=200)
    utm_medium: str | None = Field(default=None, max_length=200)
    utm_campaign: str | None = Field(default=None, max_length=200)
    utm_content: str | None = Field(default=None, max_length=200)
    utm_term: str | None = Field(default=None, max_length=200)
    fbclid: str | None = Field(default=None, max_length=500)
    landing_page: str | None = Field(default=None, max_length=200)
    referrer: str | None = Field(default=None, max_length=300)


class TrialCompleteIn(BaseModel):
    signup_token: str
    template_key: str = Field(min_length=1, max_length=60)
    theme: TrialThemeIn = TrialThemeIn()
    attribution: TrialAttributionIn | None = None


class SuperAdminDemoAccessOut(ORMModel):
    """The outreach list — everyone who's ever asked for the public demo.
    One row per email (request_count/last_requested_at track repeats), not
    one row per click. See migrations/050_demo_access_requests.sql."""

    id: uuid.UUID
    email: str
    ip: str | None
    request_count: int
    first_requested_at: datetime
    last_requested_at: datetime
    # True once this email belongs to a real account, i.e. the lead converted.
    converted: bool = False
    converted_tenant: str | None = None


class DemoAccessIn(BaseModel):
    """Step one of the demo gate: where to mail the code. See
    app/api/demo_access.py. Same recaptcha pattern as trial signup."""

    email: EmailStr
    recaptcha_token: str = ""
    recaptcha_v2_token: str = ""

    @field_validator("email")
    @classmethod
    def _real_email(cls, value: str) -> str:
        return contact_checks.clean_signup_email(value)


class DemoVerifyIn(BaseModel):
    """Step two of the demo gate: the code mailed after DemoAccessIn."""

    email: EmailStr
    otp: str = Field(min_length=6, max_length=6)

    @field_validator("email")
    @classmethod
    def _real_email(cls, value: str) -> str:
        return contact_checks.clean_signup_email(value)


class TrialStatusOut(BaseModel):
    """Lets the frontend resume a signup that got interrupted (closed the
    tab to check email for the OTP, phone locked, etc.) at the right step
    instead of restarting from Account every time — see app/api/trial.py's
    GET /trial/status. Never includes password_hash or otp_hash."""

    signup_token: str
    email: str
    full_name: str | None
    email_verified: bool
    phone_code_required: bool = False
    phone_verified: bool = False
    shop_name: str | None
    phone: str | None
    tagline: str | None
    category: str | None


# =============================================================================
#  Fraud blocklist
# =============================================================================
# Rules (hold_first_high_value / flag_burst_orders / block_blocklist) are NOT
# a separate model — they live in sites.fraud_rules, read/written through the
# existing SiteUpdate/SiteOut above, same as shipping/faqs/legal.


class FraudBlocklistEntryCreate(BaseModel):
    phone: str = Field(min_length=6, max_length=32)
    note: str = Field(default="", max_length=280)


class FraudBlocklistEntryOut(ORMModel):
    id: uuid.UUID
    site_id: uuid.UUID
    phone: str
    note: str
    created_at: datetime


class FraudIpBlocklistEntryCreate(BaseModel):
    # Exact match only, v1 — no CIDR. Validated as a real IP so a merchant
    # can't save an unparseable string the middleware would then silently
    # never match.
    ip_address: str = Field(min_length=3, max_length=45)
    note: str = Field(default="", max_length=280)

    @field_validator("ip_address")
    @classmethod
    def _valid_ip(cls, value: str) -> str:
        import ipaddress

        raw = value.strip()
        if "/" in raw:
            raise ValueError("CIDR ranges aren't supported — enter a single IP address.")
        try:
            ipaddress.ip_address(raw)
        except ValueError as exc:
            raise ValueError("Enter a valid IPv4 or IPv6 address.") from exc
        return raw


class FraudIpBlocklistEntryOut(ORMModel):
    id: uuid.UUID
    site_id: uuid.UUID
    ip_address: str
    note: str
    created_at: datetime

    @field_validator("ip_address", mode="before")
    @classmethod
    def _stringify_ip(cls, value: object) -> object:
        # asyncpg maps Postgres inet to ipaddress.IPv4Address/IPv6Address,
        # not str — coerce here rather than at every read site.
        return str(value) if value is not None else value


class FraudReviewIn(BaseModel):
    decision: Literal["cleared", "confirmed_fraud"]


# =============================================================================
#  Notifications
# =============================================================================
# Created as a side effect of other writes (app/notifications.py's notify())
# — there is no NotificationCreate; the client only lists and marks read.


class NotificationOut(ORMModel):
    id: uuid.UUID
    site_id: uuid.UUID
    type: str
    title: str
    body: str
    link: str | None
    read_at: datetime | None
    created_at: datetime


# =============================================================================
#  Push subscriptions
# =============================================================================
# Shape matches the browser's PushSubscription.toJSON() exactly — see
# dashboard/lib/push.ts, which posts that object's keys/endpoint straight
# through with no reshaping.


class PushSubscriptionKeys(BaseModel):
    p256dh: str
    auth: str


class PushSubscribeIn(BaseModel):
    endpoint: str = Field(min_length=1, max_length=2000)
    keys: PushSubscriptionKeys


class PushUnsubscribeIn(BaseModel):
    endpoint: str = Field(min_length=1, max_length=2000)


# =============================================================================
#  Help Desk
# =============================================================================

TicketPriority = Literal["Low", "Medium", "High"]
TicketStatus = Literal["Open", "In Progress", "Resolved", "Closed"]


class HelpTicketCreate(BaseModel):
    subject: str = Field(min_length=1, max_length=200)
    category: str = Field(min_length=1, max_length=60)
    priority: TicketPriority = "Medium"
    message: str = Field(min_length=1, max_length=5000)


class HelpTicketOut(ORMModel):
    id: uuid.UUID
    tenant_id: uuid.UUID
    user_id: uuid.UUID
    ticket_number: int
    subject: str
    category: str
    priority: str
    status: str
    message: str
    created_at: datetime
    updated_at: datetime
    tenant_logo_url: str | None = None
    user_name: str | None = None
    user_avatar_url: str | None = None

    @computed_field
    @property
    def ticket_number_display(self) -> str:
        # Single source of truth for the "TKT-01001" format — both the
        # dashboard and superadmin panel read this instead of each
        # formatting ticket_number themselves and risking drift.
        return f"TKT-{self.ticket_number:05d}"


class HelpTicketReplyIn(BaseModel):
    message: str = Field(min_length=1, max_length=5000)


class HelpTicketReplyOut(ORMModel):
    id: uuid.UUID
    ticket_id: uuid.UUID
    message: str
    created_at: datetime


class SuperAdminTicketOut(ORMModel):
    id: uuid.UUID
    ticket_number: int
    tenant_id: uuid.UUID
    tenant_name: str
    user_email: str
    subject: str
    category: str
    priority: str
    status: str
    message: str
    created_at: datetime
    updated_at: datetime

    @computed_field
    @property
    def ticket_number_display(self) -> str:
        return f"TKT-{self.ticket_number:05d}"


class SuperAdminTicketUpdate(BaseModel):
    status: str | None = Field(default=None, max_length=40)


# =============================================================================
#  Superadmin — Vercel domain cleanup (app/vercel.py's orphaned_domains_report)
# =============================================================================


class SuperAdminVercelTemplateReport(BaseModel):
    project_id: str
    orphaned: list[str]
    review: list[str]


class SuperAdminVercelOrphansOut(BaseModel):
    # Keyed by template key ("aurora", "bazaar") — a dict, not a list, since
    # the dashboard renders one section per template and needs to look each
    # one up directly.
    templates: dict[str, SuperAdminVercelTemplateReport]


class SuperAdminVercelDetachItem(BaseModel):
    domain: str
    project_id: str


class SuperAdminVercelDetachIn(BaseModel):
    # Explicit list, not "detach everything currently flagged" — the
    # dashboard sends exactly what the admin checked, so a stale/changed
    # server-side re-computation between page-load and click can never
    # detach something the admin never actually saw and approved.
    domains: list[SuperAdminVercelDetachItem] = Field(min_length=1, max_length=200)


class SuperAdminVercelDetachResult(BaseModel):
    domain: str
    success: bool


class SuperAdminVercelDetachOut(BaseModel):
    results: list[SuperAdminVercelDetachResult]
