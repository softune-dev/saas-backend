"""SQLAlchemy models — the Python mirror of migrations/*.sql.

IMPORTANT: these classes do NOT create tables. The SQL files in migrations/ are
the source of truth for schema, indexes and constraints (that's where the real
database engineering lives — expression indexes, partial indexes, INCLUDE
columns and triggers have no clean ORM equivalent).

These models exist only so Python can query and write those tables in a typed
way. If you change a column here, change the matching SQL file too, or the two
will drift.
"""

import uuid
from datetime import date, datetime

from sqlalchemy import (
    ARRAY,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    Table,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, CITEXT, INET, JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


def _pk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


def _created() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


def _updated() -> Mapped[datetime]:
    # server_default only. The database trigger maintains this column, so we
    # deliberately do NOT set onupdate= here — that would let Python overwrite
    # the trigger's value and hide drift between app writes and manual SQL edits.
    return mapped_column(DateTime(timezone=True), server_default=func.now())


class TimestampMixin:
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


# =============================================================================
#  Accounts
# =============================================================================


class Tenant(Base, TimestampMixin):
    __tablename__ = "tenants"

    id: Mapped[uuid.UUID] = _pk()
    slug: Mapped[str] = mapped_column(CITEXT, unique=True)
    name: Mapped[str] = mapped_column(Text)
    plan: Mapped[str] = mapped_column(Text, default="demo")
    status: Mapped[str] = mapped_column(Text, default="active")
    settings: Mapped[dict] = mapped_column(JSONB, default=dict)
    # Legal/tax identity for billing & invoicing — distinct from any site's
    # customer-facing Site.business (contact info shown on the storefront).
    business: Mapped[dict] = mapped_column(JSONB, default=dict)
    # Only set when plan == "trial" (see migrations/047). Login is blocked
    # once trial_expires_at passes (app/api/auth.py); a background sweep
    # (app/worker.py) hard-deletes the tenant settings.trial_grace_days
    # after that. A real purchase just changes `plan` away from "trial" —
    # no separate "recovered" flag needed, the sweep then ignores it.
    trial_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    trial_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Set once app/worker.py's notify_ended_trials sweep actually sends the
    # trial-ended email (migrations/060) — guards against re-sending it on
    # every hourly sweep tick for the same still-expired, not-yet-deleted
    # trial.
    trial_ended_notified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Only meaningful for a paid plan (starter/growth/business) — the next
    # date the merchant owes payment. Anchored to the ORIGINAL purchase
    # date: app/api/superadmin.py's confirm_plan_renewal always advances
    # this by exactly one calendar month from its own previous value, never
    # from whenever a late payment actually lands, so the due date never
    # drifts (migrations/065). Null for trial/demo.
    plan_renews_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Same one-guard-per-reminder pattern as trial_ended_notified_at above —
    # both cleared back to NULL every time plan_renews_at advances, so a new
    # cycle gets fresh reminders. See app/worker.py's notify_upcoming_renewals
    # / notify_plan_overdue.
    plan_renewal_reminded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    plan_overdue_notified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # When app/worker.py's sweep_overdue_plans actually set status =
    # "payment_overdue" — the anchor the 1-month abandoned-account deletion
    # sweep counts from, deliberately NOT plan_renews_at itself (that would
    # silently shrink the deletion window by however many grace days
    # already elapsed reaching suspension). A paying customer's data gets a
    # full extra month here, never the trial's 7 days.
    plan_overdue_since: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    plan_deletion_warned_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Real purchasable balance for AI image generation (app/ai_images.py) —
    # deliberately separate from the daily-reset text-chat counter
    # (ai_per_day in app/plans.py, Redis-only, no column at all). Every change also
    # writes an AiImageCreditTransaction row (migrations/066) so the
    # balance is always auditable, never just trusted.
    ai_image_credits: Mapped[int] = mapped_column(Integer, default=0)
    # Real purchasable balance for TEXT chat requests beyond the free daily
    # cap (see app/chat_credits.py and app/ai.py's _check_ai_access, which
    # falls back to spending from this — one credit per request — instead
    # of a hard 429 once the daily counter is exhausted). Same "separate
    # table, always auditable" shape as ai_image_credits above; kept as its
    # own column/ledger (migrations/067) rather than sharing one, since a
    # text request and an image generation are priced on wildly different
    # scales.
    chat_credits: Mapped[int] = mapped_column(Integer, default=0)
    # One-time free AI image allowance for the onboarding "Site images" step
    # (migrations/071). A countdown claimed atomically in
    # app/ai_images.py's claim_onboarding_free — deliberately NOT part of
    # ai_image_credits, so paid credits and this gift never mix in the ledger.
    onboarding_free_images_remaining: Mapped[int] = mapped_column(Integer, default=0)
    # When the merchant last did something real (migrations/087), so a later
    # sweep can tell an abandoned free store from a live one. Server default
    # now(): existing tenants' clocks start when the migration ran.
    # The period last paid for, so a reminder quotes the same price, and when a
    # paid plan dropped to Free (app/plan_lapse.py). See migrations/088.
    plan_months: Mapped[int] = mapped_column(SmallInteger, default=1, server_default=text("1"))
    plan_lapsed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_active_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    users: Mapped[list["User"]] = relationship(back_populates="tenant")

    # Notification email toggles live under settings["notifications"] —
    # not a real column, so TenantOut (from_attributes) needs this property
    # to read it the same way it reads a real one. Defaults ("on" for
    # orders/low_stock/billing, "off" for marketing) apply to every tenant
    # that's never touched the Account -> Notifications page, so real
    # emails send correctly from day one rather than only after a settings
    # page has been opened once.
    @property
    def notifications(self) -> dict:
        defaults = {"orders": True, "low_stock": True, "billing": True, "marketing": False}
        return {**defaults, **(self.settings or {}).get("notifications", {})}


class User(Base, TimestampMixin):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    email: Mapped[str] = mapped_column(CITEXT, unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
    full_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Personal contact number — distinct from Site Settings → Contact Info's
    # business phone/whatsapp (Site.business), which is customer-facing.
    # This one is for account-level contact (e.g. a future 2FA/security
    # alert channel), so it lives on the user, not the site.
    phone: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Either a real Cloudinary URL (uploaded or picked from the site's media
    # library) or a generated data: URI for one of the picker's preset
    # silhouette avatars — both are just plain URL strings from here on,
    # so nothing downstream needs to special-case which kind it is.
    avatar_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    # IANA name (e.g. "Asia/Dhaka") — lets order timestamps and notification
    # digests render in the merchant's own local time instead of UTC/browser
    # guesswork. Free text for now, matching Site.business's other loosely
    # typed fields; a picker can validate against a real IANA list later.
    timezone: Mapped[str | None] = mapped_column(Text, nullable=True)
    role: Mapped[str] = mapped_column(Text, default="owner")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Platform-level flag, unrelated to `role` (which is per-tenant: owner/
    # admin/member). Grants access to /superadmin/* only — see that router's
    # module docstring. Never used by any tenant-scoped query.
    is_superadmin: Mapped[bool] = mapped_column(Boolean, default=False)
    last_login_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Set when the owner typed the SMS code at sign-up (migrations/091). NULL
    # means "never proved it": every account that signed up before the SMS
    # step, plus any sign-up while SMS was switched off.
    phone_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Device-remembered login 2FA — see migrations/044. Hashed, short-lived,
    # attempt-capped, same instinct as the trial signup OTP in app/api/trial.py.
    login_otp_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    login_otp_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    login_otp_attempts: Mapped[int] = mapped_column(Integer, default=0)
    # Separate columns from login_otp_* above — a password change requested
    # mid-login-OTP-challenge must not stomp on (or be stomped by) that
    # in-progress code. See migrations/052.
    password_otp_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    password_otp_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    password_otp_attempts: Mapped[int] = mapped_column(Integer, default=0)

    tenant: Mapped["Tenant"] = relationship(back_populates="users")


# =============================================================================
#  Sites
# =============================================================================


class Template(Base, TimestampMixin):
    __tablename__ = "templates"

    id: Mapped[uuid.UUID] = _pk()
    key: Mapped[str] = mapped_column(CITEXT, unique=True)
    name: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    framework: Mapped[str] = mapped_column(Text, default="nextjs")
    block_types: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list)
    default_theme: Mapped[dict] = mapped_column(JSONB, default=dict)
    default_pages: Mapped[list] = mapped_column(JSONB, default=list)
    preview_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    thumbnail_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    price_cents: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Legacy: which Vercel project served this template's sites. Nothing reads
    # it any more (the AWS router picks the template); the column stays until a
    # migration drops it. Not exposed in TemplateOut.
    vercel_project_id: Mapped[str | None] = mapped_column(Text, nullable=True)


class Site(Base, TimestampMixin):
    __tablename__ = "sites"

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    template_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("templates.id", ondelete="RESTRICT")
    )
    name: Mapped[str] = mapped_column(Text)
    subdomain: Mapped[str] = mapped_column(CITEXT, unique=True)
    custom_domain: Mapped[str | None] = mapped_column(CITEXT, nullable=True)
    # Requested but not yet connected; never used to serve a site. Promoted to
    # custom_domain by app/domains.py once Vercel confirms it (migrations/075).
    pending_custom_domain: Mapped[str | None] = mapped_column(CITEXT, nullable=True)
    pending_domain_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    status: Mapped[str] = mapped_column(Text, default="draft")
    theme: Mapped[dict] = mapped_column(JSONB, default=dict)
    # Goes up on every theme change, bumped by a database trigger
    # (migrations/081) — never assigned from Python. The editor sends back
    # the rev it read so a stale copy can't overwrite a newer theme.
    theme_rev: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    business: Mapped[dict] = mapped_column(JSONB, default=dict)
    # Dedicated About Us page content — {heading, image, paragraphs: str[]}.
    # Deliberately separate from theme.tagline (short strapline shown site-
    # wide) and business.description (one-line SEO/contact blurb): this is
    # the merchant's actual longer-form story, editable from its own Site
    # Settings section rather than overloading either of those.
    about: Mapped[dict] = mapped_column(JSONB, default=dict)
    seo: Mapped[dict] = mapped_column(JSONB, default=dict)
    shipping: Mapped[dict] = mapped_column(JSONB, default=dict)
    faqs: Mapped[list] = mapped_column(JSONB, default=list)
    legal: Mapped[dict] = mapped_column(JSONB, default=dict)
    # Checkout rules evaluated against the CURRENT order only (no order
    # history needed) — see dashboard/components/fraud/fraud-data.ts's
    # FRAUD_RULES for the exact shape: {rule_id: {enabled, value?}}.
    fraud_rules: Mapped[dict] = mapped_column(JSONB, default=dict)
    # Courier automation, e.g. {"auto_book": {"enabled": true, "provider":
    # "steadfast"}} — see migrations/059 and app/courier_booking.py.
    courier_rules: Mapped[dict] = mapped_column(JSONB, default=dict)
    # Storefront chat assistant settings (migrations/084). {} = all defaults,
    # which means ON; shape is enforced by app/assistant/schemas.py.
    assistant: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Mobile-viewport screenshot of the live storefront, captured by the
    # worker right after a publish (see queue.JOB_CAPTURE_SCREENSHOT) — shown
    # on the Themes page card. System-generated, not a merchant upload, so it
    # lives outside media.py's VALID_CATEGORIES and never counts against the
    # plan's storage quota.
    screenshot_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Set once by StepFinish's own publish action (dashboard onboarding
    # wizard) — never inferred from `status`, since a trial signup already
    # publishes the site before the merchant ever opens the wizard. This is
    # the only honest "did they actually finish Setup" signal.
    onboarding_completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    template: Mapped["Template"] = relationship(lazy="joined")
    pages: Mapped[list["SitePage"]] = relationship(
        back_populates="site", cascade="all, delete-orphan"
    )


class SitePage(Base, TimestampMixin):
    __tablename__ = "site_pages"
    __table_args__ = (UniqueConstraint("site_id", "slug", name="uq_site_pages_site_slug"),)

    id: Mapped[uuid.UUID] = _pk()
    site_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sites.id", ondelete="CASCADE")
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    slug: Mapped[str] = mapped_column(CITEXT)
    title: Mapped[str] = mapped_column(Text)
    blocks: Mapped[list] = mapped_column(JSONB, default=list)
    seo: Mapped[dict] = mapped_column(JSONB, default=dict)
    is_published: Mapped[bool] = mapped_column(Boolean, default=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)

    site: Mapped["Site"] = relationship(back_populates="pages")


# =============================================================================
#  Commerce
# =============================================================================


class Category(Base, TimestampMixin):
    __tablename__ = "categories"
    __table_args__ = (UniqueConstraint("site_id", "slug", name="uq_categories_site_slug"),)

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sites.id", ondelete="CASCADE")
    )
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("categories.id", ondelete="SET NULL"), nullable=True
    )
    name: Mapped[str] = mapped_column(Text)
    slug: Mapped[str] = mapped_column(CITEXT)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    image_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Wide cover image for the shop page's per-category banner — separate
    # from image_url, which is the small thumbnail used in listings/cards.
    banner_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    # A lucide-react icon name (e.g. "Truck"), not an uploaded image — only
    # templates with an icon-driven category directory (e.g. Bazaar) render
    # this; others ignore it.
    icon: Mapped[str | None] = mapped_column(Text, nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class Product(Base, TimestampMixin):
    __tablename__ = "products"
    __table_args__ = (UniqueConstraint("site_id", "slug", name="uq_products_site_slug"),)

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sites.id", ondelete="CASCADE")
    )
    category_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("categories.id", ondelete="SET NULL"), nullable=True
    )
    sku: Mapped[str | None] = mapped_column(CITEXT, nullable=True)
    name: Mapped[str] = mapped_column(Text)
    slug: Mapped[str] = mapped_column(CITEXT)
    # Sanitized HTML from the dashboard's rich text editor, not plain text.
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # SEO/search-snippet length — kept separate from description so a <meta>
    # tag never ends up rendering a chunk of rich HTML.
    short_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    price_cents: Mapped[int] = mapped_column(Integer, default=0)
    compare_at_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Merchant's own cost basis — optional, never exposed on any public/
    # storefront endpoint (see migrations/036_product_cost_price.sql).
    cost_price_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    stock: Mapped[int] = mapped_column(Integer, default=0)
    track_stock: Mapped[bool] = mapped_column(Boolean, default=True)
    images: Mapped[list] = mapped_column(JSONB, default=list)
    attributes: Mapped[dict] = mapped_column(JSONB, default=dict)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Uploaded Cloudinary video URL or a pasted external link (YouTube etc).
    video_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    serial_number: Mapped[str | None] = mapped_column(Text, nullable=True)
    unit: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Merchant-entered "starting" sold count for social proof — not a real
    # sales figure, see ProductOut's comment in schemas.py.
    initial_sold_count: Mapped[int] = mapped_column(Integer, default=0)
    free_delivery: Mapped[bool] = mapped_column(Boolean, default=True)
    # Kept but not on the store: the tenant lapsed to Free with more products
    # than it allows. Set only by app/plan_lapse.py, never by a merchant.
    plan_hidden: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    delivery_charge_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # [{name, charge_cents}, ...] — multiple delivery-charge options a
    # merchant can offer for this product (e.g. "Inside Dhaka" / "Outside
    # Dhaka"), each a snapshot of one of the site's shipping locations at
    # the time it was added. The storefront checkout lets a customer pick
    # among whichever of these apply to everything in their cart.
    delivery_charges: Mapped[list] = mapped_column(JSONB, default=list)
    # [{title, description}, ...] — icon callouts on the storefront product
    # page. Empty list (not omitted) means "nothing to show", same honesty
    # rule as everything else added this pass.
    features: Mapped[list] = mapped_column(JSONB, default=list)


# Pure association table (no extra columns — membership is the only fact
# it records), declared before Event so `secondary="event_products"` in
# Event.products resolves without relying on later mapper-configure-time
# string lookup.
event_products = Table(
    "event_products",
    Base.metadata,
    Column("event_id", UUID(as_uuid=True), ForeignKey("events.id", ondelete="CASCADE"), primary_key=True),
    Column("product_id", UUID(as_uuid=True), ForeignKey("products.id", ondelete="CASCADE"), primary_key=True),
)


class Event(Base, TimestampMixin):
    """A merchant sale/promo campaign (e.g. "Summer Sale") applying
    discount_percent to whichever real products it's bound to via
    event_products. A product may belong to only one ACTIVE event at a
    time — enforced in app/api/events.py, not here (see migrations/
    055_events.sql's own comment): draft/inactive events must stay free to
    list any products without conflict."""

    __tablename__ = "events"
    __table_args__ = (UniqueConstraint("site_id", "slug", name="uq_events_site_slug"),)

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sites.id", ondelete="CASCADE")
    )
    name: Mapped[str] = mapped_column(Text)
    slug: Mapped[str] = mapped_column(CITEXT)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    image_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    cta_label: Mapped[str] = mapped_column(Text, default="Shop now")
    discount_percent: Mapped[int] = mapped_column(SmallInteger)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False)
    # At most one true per site (migrations/062's partial unique index) —
    # the storefront popup modal, independent of homepage curation.
    is_popup: Mapped[bool] = mapped_column(Boolean, default=False)
    # True = render just the image everywhere this event appears (homepage
    # Events section card, popup modal) — no title, description, or CTA
    # button. Lets a merchant use a pre-designed promo banner image as the
    # whole event, text baked into the artwork instead of layered by the
    # storefront.
    image_only: Mapped[bool] = mapped_column(Boolean, default=False)

    # lazy="selectin": listing N events must not fire N+1 queries for each
    # one's bound product ids (the dashboard list shows a product count).
    products: Mapped[list["Product"]] = relationship(
        secondary=event_products, lazy="selectin"
    )


class Customer(Base, TimestampMixin):
    __tablename__ = "customers"
    __table_args__ = (
        UniqueConstraint("site_id", "phone", name="uq_customers_site_phone"),
    )

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sites.id", ondelete="CASCADE")
    )
    # Dedup key, not email — these are COD-heavy stores where phone is
    # collected on every order and email frequently isn't.
    phone: Mapped[str] = mapped_column(Text)
    name: Mapped[str | None] = mapped_column(Text, nullable=True)
    email: Mapped[str | None] = mapped_column(Text, nullable=True)


class Order(Base, TimestampMixin):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("site_id", "order_number", name="uq_orders_site_number"),
    )

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sites.id", ondelete="CASCADE")
    )
    order_number: Mapped[str] = mapped_column(Text)
    customer: Mapped[dict] = mapped_column(JSONB, default=dict)
    # Nullable and SET NULL on delete — order history is immutable (see
    # CLAUDE.md rule 8), so deleting a customer record must never delete or
    # orphan the orders it's linked to; the order's own `customer` JSONB
    # snapshot above still has everything needed to render the past order.
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("customers.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(Text, default="pending")
    subtotal_cents: Mapped[int] = mapped_column(Integer, default=0)
    shipping_cents: Mapped[int] = mapped_column(Integer, default=0)
    tax_cents: Mapped[int] = mapped_column(Integer, default=0)
    total_cents: Mapped[int] = mapped_column(Integer, default=0)
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    meta: Mapped[dict] = mapped_column(JSONB, default=dict)
    # "storefront" (real customer checkout, app/api/public.py) or "pos" (a
    # merchant-entered walk-in sale, app/api/commerce.py) — see
    # migrations/038_order_channel.sql.
    channel: Mapped[str] = mapped_column(Text, default="storefront")
    # Fraud-review metadata (migrations/056) — not order totals/line items,
    # so touching these doesn't conflict with CLAUDE.md rule 8's immutable
    # order history. device_id: client-generated token from the storefront's
    # checkout (see templates/*/lib/device.ts), used for the pending-lock and
    # cooldown checks in app/api/public.py — null for POS orders and for any
    # order placed before this shipped.
    device_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    # clear | flagged | cleared | confirmed_fraud — see app/fraud.py's
    # evaluate_soft_flags for what sets "flagged", and app/api/fraud.py's
    # review endpoint for the merchant-driven transitions out of it.
    fraud_status: Mapped[str] = mapped_column(Text, default="clear")
    fraud_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Requesting IP at checkout (migrations/057) — lets a merchant actually
    # discover which IP to add to the fraud IP blocklist from an order,
    # instead of the blocklist being unusable without an external source
    # for the address. Null for POS orders and orders placed before this
    # shipped, same as device_id above.
    ip_address: Mapped[str | None] = mapped_column(INET, nullable=True)
    # Courier booking + delivery outcome (migrations/058) — set once a
    # merchant books this order with a connected courier (app/steadfast.py's
    # create_consignment) and updated by that courier's webhook
    # (app/api/public.py's steadfast_webhook) as the parcel moves. All null
    # until booked. courier_consignment_id is the courier's own opaque id for
    # the shipment, indexed separately (see migrations/058) since the webhook
    # looks an order up by this alone.
    courier_provider: Mapped[str | None] = mapped_column(Text, nullable=True)
    courier_consignment_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    courier_tracking_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    delivery_status: Mapped[str | None] = mapped_column(Text, nullable=True)

    # lazy="selectin": loads all items for all orders in ONE extra query rather
    # than one query per order (the classic N+1 problem). For a list of 50
    # orders that is 2 queries instead of 51.
    items: Mapped[list["OrderItem"]] = relationship(
        back_populates="order", cascade="all, delete-orphan", lazy="selectin"
    )


class AbandonedCheckout(Base, TimestampMixin):
    """Captured as soon as a shopper enters a valid phone during checkout,
    before they submit the order — see migrations/061 and
    app/api/public.py's capture_abandoned_checkout. Data capture only, no
    automated follow-up message; a merchant sees these in the dashboard and
    can reach out (e.g. WhatsApp/call) themselves."""

    __tablename__ = "abandoned_checkouts"
    __table_args__ = (
        UniqueConstraint("site_id", "phone", name="uq_abandoned_checkouts_site_phone"),
    )

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sites.id", ondelete="CASCADE")
    )
    phone: Mapped[str] = mapped_column(Text)
    # [{product_id, quantity}, ...] — resolved against live products for
    # display, not a name/price snapshot (this isn't immutable order
    # history, see the migration's own comment).
    items: Mapped[list] = mapped_column(JSONB, default=list)
    subtotal_cents: Mapped[int] = mapped_column(Integer, default=0)
    converted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class Inquiry(Base):
    __tablename__ = "inquiries"

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sites.id", ondelete="CASCADE")
    )
    data: Mapped[dict] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(Text, default="new")
    created_at: Mapped[datetime] = _created()


class AssistantQuestion(Base, TimestampMixin):
    """A shopper question the store assistant could not answer (migrations/085).
    One row per distinct question per site; repeats raise `times_asked`.
    Answering one turns it into a written answer in sites.assistant.qa."""

    __tablename__ = "assistant_questions"
    __table_args__ = (
        UniqueConstraint("site_id", "question_key", name="uq_assistant_questions_site_key"),
        CheckConstraint("lang IN ('en', 'bn')", name="assistant_questions_lang_check"),
        CheckConstraint("status IN ('open', 'answered', 'dismissed')", name="assistant_questions_status_check"),
    )

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sites.id", ondelete="CASCADE")
    )
    question: Mapped[str] = mapped_column(Text)
    question_key: Mapped[str] = mapped_column(Text)
    lang: Mapped[str] = mapped_column(Text, default="en")
    times_asked: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    status: Mapped[str] = mapped_column(Text, default="open", server_default="open")
    first_asked_at: Mapped[datetime] = _created()
    last_asked_at: Mapped[datetime] = _created()


class OrderItem(Base):
    __tablename__ = "order_items"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_order_items_qty"),
    )

    id: Mapped[uuid.UUID] = _pk()
    order_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("orders.id", ondelete="CASCADE")
    )
    product_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("products.id", ondelete="SET NULL"), nullable=True
    )
    name_snapshot: Mapped[str] = mapped_column(Text)
    sku_snapshot: Mapped[str | None] = mapped_column(Text, nullable=True)
    unit_price_cents: Mapped[int] = mapped_column(Integer)
    # Cost at the time this was sold, not today's cost — order history is
    # immutable (CLAUDE.md rule 8), same reasoning as the snapshots above.
    # Null when the product had no cost set at sale time.
    cost_price_cents_snapshot: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Product photo at sale time (migrations/083), for the Orders table.
    image_url_snapshot: Mapped[str | None] = mapped_column(Text, nullable=True)
    quantity: Mapped[int] = mapped_column(Integer)
    total_cents: Mapped[int] = mapped_column(Integer)
    # Which Event's discount (if any) applied to this line at sale time —
    # plain text/number, not a FK, same reasoning as name_snapshot/
    # sku_snapshot above: the receipt must keep showing the right discount
    # even after the event is later edited or deleted (CLAUDE.md rule 8).
    event_name_snapshot: Mapped[str | None] = mapped_column(Text, nullable=True)
    event_discount_percent_snapshot: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    # Human-readable selected variant combination at sale time, e.g. "Color:
    # Navy, Size: M" — null for a product with no variants. Same immutable-
    # history reasoning as every other *_snapshot column here (CLAUDE.md
    # rule 8): a past order has to keep showing what was actually bought
    # even after the product's variant combinations are later edited or
    # removed. See migrations/070 and app/products.py's combinations shape.
    variant_snapshot: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = _created()

    order: Mapped["Order"] = relationship(back_populates="items")


class CourierConnection(Base, TimestampMixin):
    """A site's own courier merchant account (Steadfast/Pathao/RedX), never a
    shared platform key. See migrations/012_courier_connections.sql — that
    file is the real source of truth for constraints/indexes.

    Credentials live only as Fernet ciphertext (app/courier_crypto.py).
    api_key_hint is the sole credential fragment ever safe to serialize.
    """

    __tablename__ = "courier_connections"
    __table_args__ = (
        UniqueConstraint("site_id", "provider", name="uq_courier_connections_site_provider"),
    )

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sites.id", ondelete="CASCADE")
    )
    provider: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="connected")
    label: Mapped[str | None] = mapped_column(Text, nullable=True)
    api_key_encrypted: Mapped[str] = mapped_column(Text)
    secret_key_encrypted: Mapped[str] = mapped_column(Text)
    # Fernet ciphertext of a small JSON blob — only Pathao uses this (its
    # username/password beyond the client_id/client_secret pair the two
    # columns above already hold). See migrations/039.
    extra_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    api_key_hint: Mapped[str] = mapped_column(Text)
    base_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Bearer token the courier's own delivery-status webhook must present
    # (migrations/058) — generated once at connect time, shown to the
    # merchant so they can paste it into the courier's panel alongside the
    # webhook URL. Not Fernet-encrypted like the columns above; see that
    # migration's comment for why this one is lower-stakes.
    webhook_secret: Mapped[str | None] = mapped_column(Text, nullable=True)


class PaymentConnection(Base, TimestampMixin):
    """A site's own storefront payment method (COD, manual bKash/Nagad
    instructions, or a gateway merchant account). See
    migrations/009_payments_and_fraud.sql — that file is the real source of
    truth for constraints/indexes.

    cod/manual have no credentials — `config` holds their real settings
    instead. Gateway providers (bkash/nagad/sslcommerz/rocket) use the
    encrypted columns, reusing app/courier_crypto.py's Fernet key (same
    trust boundary as courier credentials). api_key_hint is the sole
    credential fragment ever safe to serialize.
    """

    __tablename__ = "payment_connections"
    __table_args__ = (
        UniqueConstraint("site_id", "provider", name="uq_payment_connections_site_provider"),
    )

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sites.id", ondelete="CASCADE")
    )
    provider: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="connected")
    label: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Non-secret settings: cod_fee_cents, payment_number, wallets, merchant_id
    # — whichever apply to this provider. Never api_key/secret_key.
    config: Mapped[dict] = mapped_column(JSONB, default=dict)
    api_key_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    secret_key_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Fernet ciphertext of a small JSON blob — bKash's username/password and
    # Nagad's PEM keypair don't fit the two columns above. See migrations/042.
    extra_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    api_key_hint: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Null for every provider except bkash — see app/bkash.py, the first
    # payment provider with a real credential-verification call.
    last_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class MarketingConnection(Base, TimestampMixin):
    """A site's own marketing/tracking integration credential — currently
    just Meta Conversions API (server-side Purchase events). See
    migrations/035_marketing_connections.sql.

    The client-side pixel IDs (Meta Pixel, TikTok Pixel, GTM container) live
    in Site.seo instead — they're not secrets, they're visible in every
    page's HTML source. Only the CAPI access token needs encryption, reusing
    app/courier_crypto.py's Fernet key (same trust boundary as courier/
    payment credentials). access_token_hint is the sole credential fragment
    ever safe to serialize.
    """

    __tablename__ = "marketing_connections"
    __table_args__ = (
        UniqueConstraint("site_id", "provider", name="uq_marketing_connections_site_provider"),
    )

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sites.id", ondelete="CASCADE")
    )
    provider: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="connected")
    access_token_encrypted: Mapped[str] = mapped_column(Text)
    access_token_hint: Mapped[str] = mapped_column(Text)
    # Tracking health and Meta test mode (migrations/086). Written by the worker
    # after each server event, shown in the dashboard.
    test_event_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    events_sent: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    events_failed: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_error_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class FraudBlocklistEntry(Base):
    """A merchant-maintained phone number blocklist — not a computed risk
    score. There is no order-history data to score a customer against yet
    (see the fraud page's design notes); this is the one thing that works
    with zero history, since the merchant already knows the number is bad.

    Base only, not TimestampMixin: entries are add/delete only, never
    updated in place, so there's no updated_at column or trigger for one
    (see migrations/009_payments_and_fraud.sql).
    """

    __tablename__ = "fraud_blocklist"
    __table_args__ = (
        UniqueConstraint("site_id", "phone", name="uq_fraud_blocklist_site_phone"),
    )

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sites.id", ondelete="CASCADE")
    )
    phone: Mapped[str] = mapped_column(Text)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = _created()


class FraudIpBlocklistEntry(Base):
    """A merchant-maintained IP blocklist — exact-match only (see
    app/schemas.py's FraudIpBlocklistEntryCreate; CIDR ranges are
    deliberately not supported in v1 to avoid a merchant fat-fingering a
    whole ISP's shared/NAT pool into an unexplained outage).

    Unlike the phone blocklist (checked only at checkout), this one is
    enforced by app/main.py's ip_block middleware on EVERY /public/* request
    for the site — blocks browsing entirely, not just order submission.

    Base only, not TimestampMixin: entries are add/delete only, same as
    FraudBlocklistEntry above.
    """

    __tablename__ = "fraud_ip_blocklist"
    __table_args__ = (
        UniqueConstraint("site_id", "ip_address", name="uq_fraud_ip_blocklist_site_ip"),
    )

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sites.id", ondelete="CASCADE")
    )
    ip_address: Mapped[str] = mapped_column(INET)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = _created()


class PageView(Base):
    """One storefront page load — real visitor/traffic data, see
    migrations/037_page_views.sql. Fired best-effort from the client (see
    app/api/public.py's log_page_view); never blocks a page render.

    Base only, not TimestampMixin: rows are insert-only, never updated.

    session_id is a random id the storefront generates once into
    localStorage — not a real identity, just enough to count unique
    visitors, never PII or a cookie-consent-grade tracking mechanism.
    """

    __tablename__ = "page_views"

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sites.id", ondelete="CASCADE")
    )
    path: Mapped[str] = mapped_column(Text)
    referrer: Mapped[str | None] = mapped_column(Text, nullable=True)
    session_id: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()


class Notification(Base):
    """Dashboard bell notifications — created as a side effect of another
    write (order arrives, site published/unpublished), see
    app/notifications.py's notify(). Base only, not TimestampMixin: the only
    mutation is read_at going from null to a timestamp, set directly by the
    API — no separate updated_at/trigger needed for that.

    Site-scoped, not tenant-wide: the dashboard always operates against one
    currentSite, same as Orders/Analytics/etc (see
    migrations/019_notifications.sql).
    """

    __tablename__ = "notifications"

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sites.id", ondelete="CASCADE")
    )
    type: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text, default="")
    link: Mapped[str | None] = mapped_column(Text, nullable=True)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = _created()


class PushSubscription(Base):
    """One browser's Web Push subscription for one site — see
    app/push.py and migrations/020_push_subscriptions.sql. Base only: a
    subscription is created or deleted, never updated in place."""

    __tablename__ = "push_subscriptions"
    __table_args__ = (
        UniqueConstraint("endpoint", name="uq_push_subscriptions_endpoint"),
    )

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sites.id", ondelete="CASCADE")
    )
    endpoint: Mapped[str] = mapped_column(Text)
    p256dh: Mapped[str] = mapped_column(Text)
    auth: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()


class HelpTicket(Base, TimestampMixin):
    """Support ticket for the Help Desk page. Tenant-scoped, not site-scoped
    — support is handled at the account level even if a tenant has multiple
    sites. Reply flow is email-only, deliberately not a live chat thread —
    see HelpTicketReply and app/api/superadmin.py's reply_to_ticket.
    """

    __tablename__ = "help_tickets"

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    # Human-readable, sequential — see migrations/045. NOT the primary key;
    # `id` is still what every FK/lookup uses, this is purely display.
    # server_default (not a Python-side default) — without it SQLAlchemy
    # sends an explicit NULL on insert instead of omitting the column and
    # letting Postgres's own nextval() default apply (confirmed the hard
    # way: a NOT NULL violation on every ticket creation without this).
    ticket_number: Mapped[int] = mapped_column(
        Integer, unique=True, server_default=text("nextval('help_ticket_number_seq')")
    )
    subject: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(Text)
    priority: Mapped[str] = mapped_column(Text, default="Medium")
    status: Mapped[str] = mapped_column(Text, default="Open")
    message: Mapped[str] = mapped_column(Text)


class HelpTicketReply(Base):
    """A superadmin's reply — always emailed to the ticket's owner
    (app/mailer.py's ticket_reply_email) the moment it's created. Stored
    here only as the superadmin panel's own paper trail, not a chat
    thread the customer sees in-app. No TimestampMixin: nothing here is
    ever updated after creation."""

    __tablename__ = "help_ticket_replies"

    id: Mapped[uuid.UUID] = _pk()
    ticket_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("help_tickets.id", ondelete="CASCADE")
    )
    message: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class OrderCounter(Base):
    """One row per site — an atomically-incrementing order number source.

    Replaces counting existing orders (see crud.next_order_number's
    docstring for why that doesn't scale). No TimestampMixin: this row is
    only ever incremented via UPDATE ... RETURNING, never read/displayed.
    """

    __tablename__ = "order_counters"

    site_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sites.id", ondelete="CASCADE"), primary_key=True
    )
    next_number: Mapped[int] = mapped_column(Integer, default=1000)


class TenantOrderMonth(Base):
    """Orders per tenant per calendar month (migrations/087): the counter a
    free plan's monthly order limit is enforced against. `month` is the first
    day of the month; `blocked` counts orders refused once the limit was hit.
    The composite PK also serves the tenant FK, so no extra index."""

    __tablename__ = "tenant_order_months"
    __table_args__ = (
        CheckConstraint("orders >= 0", name="tenant_order_months_orders_check"),
        CheckConstraint("blocked >= 0", name="tenant_order_months_blocked_check"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True
    )
    month: Mapped[date] = mapped_column(Date, primary_key=True)
    orders: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    blocked: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))


class InvoiceCounter(Base):
    """Same shape as OrderCounter, keyed on tenant_id instead of site_id —
    invoices are billed per-tenant (one subscription), not per-site."""

    __tablename__ = "invoice_counters"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True
    )
    next_number: Mapped[int] = mapped_column(Integer, default=1000)


class Invoice(Base):
    """One row per issued invoice — event-triggered (trial start, or a
    manual plan change by the team), not a recurring billing-cycle job; see
    migrations/053 for why. `plan`/`amount_cents`/`tenant_business_snapshot`
    are all captured AT ISSUE TIME and never touched again even if the
    tenant's plan or business info later changes — same immutability
    principle as order_items' *_snapshot columns (CLAUDE.md rule 8). No
    TimestampMixin: issued_at is the only timestamp an invoice needs, and it
    never gets an updated_at since invoices are never edited."""

    __tablename__ = "invoices"
    __table_args__ = (CheckConstraint("months IN (1, 3, 6, 12)", name="invoices_months_check"),)

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    invoice_number: Mapped[str] = mapped_column(Text)
    plan: Mapped[str] = mapped_column(Text)
    amount_cents: Mapped[int] = mapped_column(Integer)
    months: Mapped[int] = mapped_column(SmallInteger, default=1, server_default=text("1"))
    currency: Mapped[str] = mapped_column(Text, default="BDT")
    period_label: Mapped[str] = mapped_column(Text)
    tenant_business_snapshot: Mapped[dict] = mapped_column(JSONB, default=dict)
    # Cloudinary URL — set by the worker once JOB_GENERATE_INVOICE_PDF
    # renders and uploads the PDF; null in the gap between the row being
    # created and that job draining.
    pdf_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    issued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )


class DeletedAccount(Base):
    """What is kept after an account or store is deleted (migrations/090,
    app/account_archive.py). No foreign key to tenants: it must outlive them."""

    __tablename__ = "deleted_accounts"

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    reason: Mapped[str] = mapped_column(Text)
    email: Mapped[str | None] = mapped_column(Text, nullable=True)
    full_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    phone: Mapped[str | None] = mapped_column(Text, nullable=True)
    shop_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    subdomain: Mapped[str | None] = mapped_column(Text, nullable=True)
    custom_domain: Mapped[str | None] = mapped_column(Text, nullable=True)
    plan: Mapped[str | None] = mapped_column(Text, nullable=True)
    ever_paid: Mapped[bool] = mapped_column(Boolean, default=False)
    snapshot: Mapped[dict] = mapped_column(JSONB)
    deleted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TenantInactivity(Base):
    """The inactivity warnings sent to one Free account (migrations/090,
    app/inactivity.py). `warned_for` is the last_active_at they belong to."""

    __tablename__ = "tenant_inactivity"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True
    )
    stage: Mapped[int] = mapped_column(SmallInteger)
    warned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    warned_for: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TenantUnactivated(Base):
    """The warnings sent to one Free account that never added a product
    (migrations/092, app/unactivated.py). `warned_for` is the last_active_at
    they belong to."""

    __tablename__ = "tenant_unactivated"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True
    )
    stage: Mapped[int] = mapped_column(SmallInteger)
    warned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    warned_for: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PaymentClaim(Base):
    """One row per "I already sent the money" submission — a plan upgrade
    from the dashboard Billing page (app/api/billing.py's
    submit_manual_payment), or an AI image/chat credit-pack purchase
    (app/api/ai_images.py's submit_credit_purchase, app/api/ai.py's
    submit_chat_credit_purchase) — see migrations/068 and 069's own
    docstrings. Matched by trx_id against a real deposit SMS relayed to
    app/api/public.py's bkash_sms_webhook, which is what flips status to
    "verified" and applies the purchase automatically instead of waiting on
    a human to read the notification email.

    `kind` picks which fields are meaningful: 'plan' uses `plan`, nothing
    else; 'image_credits'/'chat_credits' use `pack_id`+`credits`, not
    `plan` — enforced by migrations/069's payment_claims_kind_fields_check
    so the webhook's branch-by-kind logic never reads a NULL it didn't
    expect.

    No TimestampMixin: created_at is set once at submission and never
    touched again; verified_at is its own separate one-shot timestamp, not
    an updated_at."""

    __tablename__ = "payment_claims"
    __table_args__ = (
        CheckConstraint("months IN (1, 3, 6, 12)", name="payment_claims_months_check"),
    )

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    kind: Mapped[str] = mapped_column(Text, default="plan")
    plan: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Only set for kind in ('image_credits', 'chat_credits') — which
    # CREDIT_PACKS/CHAT_CREDIT_PACKS entry, and how many credits it resolves
    # to (never re-derived from pack_id at grant time, same "never trust a
    # recomputation of a price/amount that could drift" reasoning as
    # everywhere else money is involved — this is the server-priced amount
    # from submission time).
    pack_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    credits: Mapped[int | None] = mapped_column(Integer, nullable=True)
    amount_cents: Mapped[int] = mapped_column(Integer)
    # How many months a plan claim pays for (migrations/088).
    months: Mapped[int] = mapped_column(SmallInteger, default=1, server_default=text("1"))
    sender_number: Mapped[str] = mapped_column(Text)
    trx_id: Mapped[str] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, default="pending")
    # Raw SMS body that matched this claim — kept as the audit trail for why
    # an automated upgrade happened, same instinct as order_items' *_snapshot
    # columns: if a merchant disputes it later, the actual evidence is here,
    # not just a boolean.
    matched_sms: Mapped[str | None] = mapped_column(Text, nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )


class AiImageCreditTransaction(Base):
    """One row per change to Tenant.ai_image_credits — purchase, manual
    grant, a generate/edit spend, or a refund when a generate call failed
    after credits were already deducted. See migrations/066's own
    docstring for why this exists instead of just trusting the column.
    No TimestampMixin: this row is never edited after creation, an
    updated_at would be meaningless."""

    __tablename__ = "ai_image_credit_transactions"

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    delta: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(Text)
    balance_after: Mapped[int] = mapped_column(Integer)
    reference: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )


class ChatCreditTransaction(Base):
    """One row per change to Tenant.chat_credits — purchase, manual grant,
    a spend (one request past the free daily cap), or a refund. Same
    "separate table, always auditable" shape as AiImageCreditTransaction
    above (migrations/067). No TimestampMixin, same reasoning as that
    class."""

    __tablename__ = "chat_credit_transactions"

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    delta: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(Text)
    balance_after: Mapped[int] = mapped_column(Integer)
    reference: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )


class OAuthClient(Base):
    """An app allowed to ask merchants for access (ChatGPT registers itself
    with Dynamic Client Registration). Global, not tenant-owned. See
    migrations/080 and app/oauth_server.py."""

    __tablename__ = "oauth_clients"

    id: Mapped[uuid.UUID] = _pk()
    client_id: Mapped[str] = mapped_column(Text, unique=True)
    client_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    redirect_uris: Mapped[list[str]] = mapped_column(ARRAY(Text))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )


class OAuthCode(Base):
    """One-time authorization code (hash only), single use, 10 minutes."""

    __tablename__ = "oauth_codes"

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    client_id: Mapped[str] = mapped_column(Text)
    code_hash: Mapped[str] = mapped_column(Text, unique=True)
    redirect_uri: Mapped[str] = mapped_column(Text)
    code_challenge: Mapped[str] = mapped_column(Text)
    resource: Mapped[str] = mapped_column(Text)
    scope: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )


class OAuthToken(Base):
    """An access/refresh token pair a merchant approved (hashes only), bound
    to one tenant and to the MCP address it was issued for."""

    __tablename__ = "oauth_tokens"

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    client_id: Mapped[str] = mapped_column(Text)
    access_hash: Mapped[str] = mapped_column(Text, unique=True)
    refresh_hash: Mapped[str] = mapped_column(Text, unique=True)
    resource: Mapped[str] = mapped_column(Text)
    scope: Mapped[str] = mapped_column(Text)
    access_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    refresh_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )


class AiAgentChange(Base):
    """One change the AI assistant made to a store, kept so it can be undone.
    See migrations/078 for the `undo` shapes; written and read only by
    app/ai_agent_tools.py."""

    __tablename__ = "ai_agent_changes"

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sites.id", ondelete="CASCADE")
    )
    tool: Mapped[str] = mapped_column(Text)
    summary: Mapped[str] = mapped_column(Text)
    undo: Mapped[dict] = mapped_column(JSONB, default=dict)
    undone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )


class AiUsageLog(Base):
    """One row per AI call (chat, text generation, theme suggestion, image
    generate/edit) — the request, the response, tokens and latency, so the
    operator can audit what the AI actually did. See migrations/072 for the
    per-kind shapes and why generated image bytes are not kept. Written by
    app/ai_log.py, read only through /superadmin/ai. No TimestampMixin: a log
    row is never edited."""

    __tablename__ = "ai_usage_logs"

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE")
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    kind: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="ok")
    model: Mapped[str | None] = mapped_column(Text, nullable=True)
    input: Mapped[dict] = mapped_column(JSONB, default=dict)
    output: Mapped[dict] = mapped_column(JSONB, default=dict)
    meta: Mapped[dict] = mapped_column(JSONB, default=dict)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    thumbnail: Mapped[str | None] = mapped_column(Text, nullable=True)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    gemini_calls: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )


class SystemHealthSample(Base):
    """One row per API process per minute: request count, 5xx count, latency
    percentiles, slowest routes and a ping of the database / Redis / RabbitMQ.
    Written by app/metrics.py's sampler, read only through /superadmin/health
    to draw load and latency curves. See migrations/073."""

    __tablename__ = "system_health_samples"

    id: Mapped[uuid.UUID] = _pk()
    sampled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )
    requests: Mapped[int] = mapped_column(Integer, default=0)
    errors_5xx: Mapped[int] = mapped_column(Integer, default=0)
    p50_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    p95_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    db_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    redis_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rabbit_ok: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    queue_depth: Mapped[int | None] = mapped_column(Integer, nullable=True)
    top_routes: Mapped[list] = mapped_column(JSONB, default=list)


class EmailCampaign(Base):
    """One operator-sent marketing email (superadmin "Email campaigns").
    audience records the filter used and recipient_count how many people it
    resolved to at send time. Each recipient was queued as its own
    JOB_SEND_EMAIL, so delivery per recipient is not tracked here. See
    migrations/074. No TimestampMixin: a campaign is never edited."""

    __tablename__ = "email_campaigns"

    id: Mapped[uuid.UUID] = _pk()
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    subject: Mapped[str] = mapped_column(Text)
    headline: Mapped[str] = mapped_column(Text, default="")
    body: Mapped[str] = mapped_column(Text)
    cta_label: Mapped[str | None] = mapped_column(Text, nullable=True)
    cta_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    audience: Mapped[dict] = mapped_column(JSONB, default=dict)
    recipient_count: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(Text, default="sent")
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )


class AdminAuditLog(Base):
    """One action a platform operator took in /superadmin. target_id is
    plain text (no FK) so the row outlives what it describes. Written by
    app/audit.py. See migrations/076. No TimestampMixin: never edited."""

    __tablename__ = "admin_audit_logs"

    id: Mapped[uuid.UUID] = _pk()
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    actor_email: Mapped[str] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text)
    target_type: Mapped[str] = mapped_column(Text)
    target_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    target_label: Mapped[str | None] = mapped_column(Text, nullable=True)
    details: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )


class MarketingContact(Base):
    """A person we may contact again, kept forever (migrations/077). Has NO
    foreign keys on purpose: deleting a tenant cascades through every table
    except this one, so the person survives their account. tenant_id is only a
    remembered pointer. Written by app/contacts.py. unsubscribed_at is an
    opt-out that no sync may clear."""

    __tablename__ = "marketing_contacts"

    id: Mapped[uuid.UUID] = _pk()
    email: Mapped[str] = mapped_column(CITEXT, unique=True)
    full_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    phone: Mapped[str | None] = mapped_column(Text, nullable=True)
    shop_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    subdomain: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str] = mapped_column(Text, default="signup")
    lifecycle: Mapped[str] = mapped_column(Text, default="trial")
    plan: Mapped[str | None] = mapped_column(Text, nullable=True)
    ever_paid: Mapped[bool] = mapped_column(Boolean, default=False)
    tenant_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    signed_up_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    converted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    account_deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    unsubscribed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )


class DemoAccessRequest(Base):
    """One row per email that's ever asked for the public demo — an
    outreach list, not a click log (see migrations/050). No TimestampMixin:
    first/last_requested_at below cover it, an updated_at would just
    duplicate last_requested_at."""

    __tablename__ = "demo_access_requests"

    id: Mapped[uuid.UUID] = _pk()
    email: Mapped[str] = mapped_column(CITEXT, unique=True)
    ip: Mapped[str | None] = mapped_column(Text, nullable=True)
    request_count: Mapped[int] = mapped_column(Integer, default=1)
    first_requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )
    last_requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )


class TrustedDevice(Base):
    """A browser this user has already OTP-verified — see
    migrations/044_login_otp_and_trusted_devices.sql. No TimestampMixin:
    created_at/last_used_at/expires_at below cover everything this row
    needs, an updated_at would never differ from last_used_at."""

    __tablename__ = "trusted_devices"
    __table_args__ = (
        UniqueConstraint("user_id", "device_hash", name="uq_trusted_devices_user_device"),
    )

    id: Mapped[uuid.UUID] = _pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    device_hash: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PayDevice(Base, TimestampMixin):
    """A merchant phone paired with Softune Pay (migrations/082). It posts the
    payment SMS it receives; see app/pay_matching.py and app/api/pay.py.
    token_hash is SHA-256 of the phone's secret token, never the token."""

    __tablename__ = "pay_devices"

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"))
    site_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("sites.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(Text, default="Android phone")
    token_hash: Mapped[str] = mapped_column(Text, unique=True)
    app_version: Mapped[str | None] = mapped_column(Text, nullable=True)
    sim_carrier: Mapped[str | None] = mapped_column(Text, nullable=True)
    sim_number: Mapped[str | None] = mapped_column(Text, nullable=True)
    providers: Mapped[list] = mapped_column(JSONB, default=lambda: ["bkash", "nagad", "rocket"])
    watching: Mapped[bool] = mapped_column(Boolean, default=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PaySms(Base):
    """One payment SMS a paired phone sent in (migrations/082), matched or not.
    Unique per (site, provider, trx_id): a transaction can pay one order once."""

    __tablename__ = "pay_sms"
    __table_args__ = (UniqueConstraint("site_id", "provider", "trx_id", name="uq_pay_sms_site_trx"),)

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"))
    site_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("sites.id", ondelete="CASCADE"))
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pay_devices.id", ondelete="SET NULL"), nullable=True
    )
    provider: Mapped[str] = mapped_column(Text)
    trx_id: Mapped[str] = mapped_column(CITEXT)
    amount_cents: Mapped[int] = mapped_column(Integer)
    sender_number: Mapped[str | None] = mapped_column(Text, nullable=True)
    raw_text: Mapped[str] = mapped_column(Text)
    sms_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    status: Mapped[str] = mapped_column(Text, default="unmatched")
    order_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("orders.id", ondelete="SET NULL"), nullable=True
    )
    matched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = _created()


class PlatformStatus(Base):
    """One maintenance switch: 'dashboard' or 'ai'. Two seeded rows, edited
    from /superadmin. See migrations/093 and app/maintenance.py."""

    __tablename__ = "platform_status"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    message_en: Mapped[str] = mapped_column(Text, default="")
    message_bn: Mapped[str] = mapped_column(Text, default="")
    back_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))
    updated_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)


class SupplierApplication(Base):
    """A would-be dropship supplier who filled in the landing form (mig. 094)."""

    __tablename__ = "supplier_applications"

    id: Mapped[uuid.UUID] = _pk()
    business_name: Mapped[str] = mapped_column(Text)
    contact_name: Mapped[str] = mapped_column(Text)
    phone: Mapped[str] = mapped_column(Text)
    email: Mapped[str | None] = mapped_column(Text, nullable=True)
    district: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(Text)
    message: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(Text, default="new")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class InvestorInquiry(Base):
    """A message from the landing investor page (mig. 095)."""

    __tablename__ = "investor_inquiries"

    id: Mapped[uuid.UUID] = _pk()
    name: Mapped[str] = mapped_column(Text)
    email: Mapped[str] = mapped_column(Text)
    phone: Mapped[str | None] = mapped_column(Text, nullable=True)
    organization: Mapped[str | None] = mapped_column(Text, nullable=True)
    message: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="new")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
