"""Typed settings loaded from .env — the single place env vars are read.

Nothing else in the codebase calls os.environ. That means a missing or malformed
variable fails loudly at startup with a clear message, instead of surfacing as a
confusing None deep inside a request three days later.
"""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # --- app ---
    app_env: str = "development"
    debug: bool = True
    port: int = 8000

    # --- auth ---
    secret_key: str = Field(min_length=32)
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 14

    # --- database ---
    supabase_url: str = ""
    supabase_anon_key: str = ""
    supabase_service_role_key: str = ""
    database_url: str
    direct_url: str = ""

    # --- cache ---
    redis_url: str = "redis://localhost:6379/0"
    cache_ttl_seconds: int = 300

    # --- queue ---
    rabbitmq_url: str = "amqp://guest:guest@localhost:5672/"
    queue_name: str = "saas_jobs"

    # --- misc ---
    cors_origins: str = "http://localhost:3000"
    revalidate_secret: str = ""
    # Bearer token the phone-side SMS-forwarding app (e.g. MacroDroid) sends
    # to app/api/public.py's bkash_sms_webhook — same shared-secret pattern
    # as CourierConnection.webhook_secret, just one value for the whole
    # account rather than per-connection, since there's exactly one phone.
    bkash_sms_webhook_secret: str = ""
    site_base_domain: str = "vercel.app"

    # Where THIS backend is publicly reachable — gateway checkout callbacks
    # (bKash/SSLCommerz/Nagad redirecting the customer's browser, or posting
    # an IPN) need a real, internet-reachable URL to come back to, which is
    # never the storefront's own domain (that's a static Next.js app, no
    # server-side route to receive these). See app/api/public.py's payment
    # init/callback endpoints.
    api_base_url: str = "https://api.softunebd.com"

    # --- ChatGPT plugin / MCP server (app/mcp_server.py, app/oauth_server.py) ---
    # Where the merchant is sent to approve a connection (the consent page).
    dashboard_url: str = "https://dashboard.softunebd.com"
    # Short access tokens limit what a leaked one is worth; ChatGPT silently
    # swaps in a new one with the refresh token.
    mcp_access_token_minutes: int = 60
    mcp_refresh_token_days: int = 30
    # Per-store ceiling on tool calls, so one connected account (or a
    # looping model) can't hammer the database. Writes are far fewer.
    mcp_calls_per_minute: int = 60
    mcp_writes_per_hour: int = 60
    # Hosts a connected ChatGPT's image download links may come from
    # (app/mcp_images.py). Suffix match, https only. Check a real link's host
    # in the logs after the first live test and tighten if it is narrower.
    mcp_image_hosts: list[str] = ["oaiusercontent.com", "openai.com", "chatgpt.com"]
    # OpenAI keeps files in regional Azure storage accounts named
    # oaisdmntpr<region> (seen: centralus, nznorth). A pattern, not a list, so a
    # new region doesn't break uploads; deliberately NOT all of
    # blob.core.windows.net, which anyone can create accounts in. The residual
    # risk is someone registering an oaisdmntpr* account: the worst they get is
    # the merchant's own ChatGPT fetching an image they host (still size- and
    # format-checked), never our network.
    mcp_image_host_patterns: list[str] = [r"^oaisdmntpr[a-z0-9]{2,30}\.blob\.core\.windows\.net$"]

    # --- AWS storefront edge (app/api/edge.py, deploy/aws/storefront-router) ---
    # Shared secret the storefront router sends as X-Edge-Secret when it asks
    # which template serves a host. Blank refuses every request (fail closed):
    # that endpoint returns each store's IP blocklist.
    edge_secret: str = ""
    # Where a merchant's own domain must point. `edge_ip` is the A-record value
    # for a root domain; `edge_cname` is the CNAME target for a subdomain (it is
    # a DNS-only A record to the same IP, so the IP can change in one place).
    # app/edge_check.py uses edge_ip to tell "DNS points at us" apart from
    # "DNS points somewhere else".
    edge_ip: str = "52.74.180.187"
    edge_cname: str = "stores.softunebd.com"

    # --- media (Cloudinary) ---
    # See app/media.py for how these are used. Left blank-able rather than
    # required: the rest of the API must keep working for anyone who hasn't
    # set up media storage yet, and app/media.py raises its own clear error
    # only when an upload is actually attempted without them.
    cloudinary_cloud_name: str = ""
    cloudinary_api_key: str = ""
    cloudinary_api_secret: str = ""
    # Root folder every site's media lives under, e.g. "softune". Final layout
    # is {root}/{site-subdomain}/{hero|products|categories|other}/.
    cloudinary_root_folder: str = "softune"

    # --- courier integrations ---
    # Fernet key encrypting courier API credentials at rest (see
    # app/courier_crypto.py) — a merchant's Steadfast/Pathao/RedX secret key
    # is as sensitive as a payment credential and must never sit in the
    # database as plaintext. Blank-able for the same reason as the Cloudinary
    # keys above: the rest of the API keeps working, and only an actual
    # courier-connect attempt fails, with a message telling you what's missing.
    courier_credentials_key: str = ""

    # --- web push (browser push notifications for new orders) ---
    # Generated once per deployment (see app/push.py's module docstring for
    # the one-off generation command) — the private key signs push messages
    # so only this server can send to a subscribed browser; the public key
    # ships to the dashboard (NEXT_PUBLIC_VAPID_PUBLIC_KEY) so it can create
    # a subscription in the first place. Blank-able like the other
    # integration keys: without them, notify()/push just skips sending.
    vapid_public_key: str = ""
    vapid_private_key: str = ""
    vapid_subject: str = "mailto:support@softunebd.com"

    # --- AI theme assistant (Gemini) ---
    # Blank-able like the keys above: the rest of the API keeps working, and
    # only the AI-suggest endpoint (app/api/ai.py) fails, with a clear
    # message, until this is set. Server-side only — never sent to the
    # browser, unlike Cloudinary's keys which the SDK needs client-adjacent.
    gemini_api_key: str = ""

    # --- WhatsApp Business Platform (Meta Cloud API) ---
    # Softunebd's OWN business number, sending FROM the platform TO a new
    # merchant — not a per-tenant integration (contrast Site.business.whatsapp,
    # a merchant's own contact-info field for their storefront visitors).
    # whatsapp_access_token must be a permanent System User token, not a
    # personal user token (those expire in ~60 days and silently break
    # sending). Blank-able like every other integration key above: the
    # welcome-message job just logs and skips until these are set.
    whatsapp_phone_number_id: str = ""
    whatsapp_access_token: str = ""

    # --- SMS one-time codes (BulkSMSBD) ---
    # Proves a new merchant holds the mobile number they signed up with (see
    # app/sms.py). Blank-able like every key above, and blank means the phone
    # step is skipped entirely, so the API can ship before the provider has
    # approved the account. sms_sender_id is the number BulkSMSBD assigns to
    # the account (you cannot choose your own); the key never leaves the server.
    sms_api_key: str = ""
    sms_sender_id: str = ""
    sms_api_url: str = "https://bulksmsbd.net/api/smsapi"

    # --- Web analytics (self-hosted Umami, read by the superadmin page) ---
    # The API logs in as a dedicated read-only Umami user and keeps the token in
    # memory (app/umami.py). Blank-able like every key above: blank means the
    # superadmin Web analytics page shows "not connected" instead of erroring.
    # umami_url is the public address, e.g. https://analytics.softunebd.com.
    umami_url: str = ""
    umami_username: str = ""
    umami_password: str = ""

    # --- reCAPTCHA (login, checkout, contact form) ---
    # Same blank-able convention: unset locally, verification just skips
    # (see app/recaptcha.py) instead of failing every request until it's set.
    # Server-side only — the SITE key (public, safe in the browser) lives in
    # NEXT_PUBLIC_RECAPTCHA_SITE_KEY (dashboard and both storefront templates).
    recaptcha_secret_key: str = ""
    # Sign in with Google (app/google_auth.py). The OAuth 2.0 *Web* client ID
    # from Google Cloud Console; public, the browser button uses it too
    # (served to the frontends by GET /auth/providers). Empty = Google
    # sign-in is off and the buttons stay hidden.
    google_client_id: str = ""
    # A SEPARATE key, registered as "v2 Checkbox" in the reCAPTCHA admin
    # console (v3 and v2 are different site/secret key pairs, even for the
    # same domain) — used only as a fallback when v3 scores a request too
    # low to auto-approve. Blank means no fallback exists: a low v3 score is
    # then a straight rejection, same as before this existed.
    recaptcha_v2_secret_key: str = ""
    # Cloudflare Turnstile secret for the platform's own forms (sign-up, login,
    # forgot password, demo access, platform contact; see app/captcha.py).
    # Server-side only; the public site key is NEXT_PUBLIC_TURNSTILE_SITE_KEY in
    # the landing and dashboard builds. Blank = those forms keep using reCAPTCHA.
    turnstile_secret_key: str = ""
    # Flash-Lite, not Pro — this only ever suggests a handful of theme fields
    # or answers store questions via read-only tools, not deep reasoning, so
    # the cheapest tier is the right default. Uses the "-latest" alias, not a
    # dated snapshot: Google retires dated Flash snapshots within months, and
    # a 404 here means the whole assistant breaks until someone notices and
    # bumps this string. Overridable per-deployment if you want a pinned id.
    gemini_model: str = "gemini-flash-lite-latest"
    # Simple per-tenant-per-day cap (see app/ai.py) so a single site can't
    # run up a surprise bill. Generous enough for real iterative use.
    ai_suggestions_per_tenant_per_day: int = 50

    # --- AI image generation (app/ai_images.py) — a real purchasable
    # credit balance, NOT covered by ai_suggestions_per_tenant_per_day
    # above (that's the free daily text-chat counter). Google's per-image
    # cost differs sharply by model/tier, confirmed live against the real
    # API before these were chosen (see this settings' own credit counts
    # for the ~5x markup math): Flash-Image-Preview standard res is the
    # cheap default; the same model at higher requested resolution costs
    # more per call; the Pro/"Nano Banana Pro" tier costs noticeably more
    # still for real quality gains, not upsell padding. 1 credit = ৳10 face
    # value (dashboard/components/ai-image/*'s own docstring mirrors this
    # number — keep the two in sync by hand).
    ai_image_model_standard: str = "gemini-3.1-flash-image-preview"
    ai_image_model_premium: str = "gemini-3-pro-image-preview"
    ai_image_credits_standard: int = 5
    ai_image_credits_high_res: int = 10
    ai_image_credits_premium: int = 15
    # One-time free generations a brand-new merchant gets for the onboarding
    # "Site images" step (hero/why-choose-us/about), standard tier only and
    # never charged against ai_image_credits (see app/ai_images.py's
    # claim_onboarding_free). 5 = the three core slots plus two retries.
    # migrations/071's one-off backfill hardcodes the same 5 — change both.
    #
    # 0 = OFF, and it is the default: every generation is real Gemini money
    # (about 0.3 USD of images per sign-up at 5), and a paid ad wave brings
    # many sign-ups that never come back. It is also the kill switch: 0 closes
    # the allowance for EVERY store, including ones created while it was 5
    # (see ai_images.get_onboarding_free_remaining). Free stores then upload
    # their own photos; AI images stay a paid-plan feature.
    onboarding_free_images: int = 0
    # Art-director step (app/ai_art_director.py): a cheap text call that turns a
    # vague request ("make it nicer") into a concrete design brief before the
    # image model sees it. Measured on one banner: flat colour block without it,
    # editorial layout with it. Costs a fraction of a cent per image.
    ai_art_director_enabled: bool = True
    ai_art_director_model: str = "gemini-2.5-flash"

    # --- AI store setup (app/ai_site_setup.py) ---
    # Writes every word of a new storefront in one call: a "big task", so it
    # gets 2.5 Flash WITH thinking — strong, and ~$0.30/$2.50 per 1M tokens.
    # It used to be "gemini-flash-latest", which now resolves to 3.8 Flash at
    # 2.5x the input price and 1.5x the output price for no gain here. One
    # call per setup run, runs capped per tenant (ai_site_setup_max_runs).
    # Falls back to gemini_model if Google rejects this id.
    ai_site_builder_model: str = "gemini-2.5-flash"
    ai_site_setup_max_runs: int = 3

    # --- AI agent (app/ai_agent.py) ---
    # Picked by measurement, not by name (Oct 2026): the real agent loop was
    # run on the real merchant scenarios with each candidate model and real
    # token usage priced from ai.google.dev. 2.5 Flash with thinking off
    # handled 7/7 and was the CHEAPEST at ~$0.0013 per message, because
    # Gemini implicitly caches the repeated prompt+tools prefix on it (cached
    # input bills at a tenth). A Starter store using all 15 messages/day for
    # a month costs ~$0.57 (~৳70) — sustainable against a ৳499 plan. 3.8
    # Flash cost ~6.5x that and wasn't better. Thinking tokens bill as output,
    # so chat runs with thinking off; reasoning-heavy work (store setup, the
    # audit) uses ai_site_builder_model / ai_audit_model instead.
    ai_chat_model: str = "gemini-2.5-flash"
    # None = the model's default; 0 = no thinking (2.5 models only).
    ai_chat_thinking_budget: int | None = 0
    # Used if Google rejects ai_chat_model (2.5 Flash-Lite was already closed
    # to new accounts, so this can happen): 3.1 Flash-Lite also handled 7/7 in
    # the same test at ~$0.0018 per message.
    ai_chat_fallback_model: str = "gemini-3.1-flash-lite"
    # The deep store audit (not built yet): a big task, same reasoning as the
    # store setup — never Argon or 3.8 for this.
    ai_audit_model: str = "gemini-2.5-flash"
    ai_chat_max_tool_rounds: int = 6

    # --- trial signup / demo access (app/api/trial.py, app/api/public.py) ---
    # Real SMTP send via Hostinger's mail server — the OTP email is the
    # first thing this codebase actually sends (see app/mailer.py); nothing
    # before this sent real email. Blank-able like every other integration
    # key: the rest of the API keeps working, and only the signup endpoint
    # fails, with a clear message, until this is set.
    smtp_host: str = "smtp.hostinger.com"
    smtp_port: int = 465
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from_email: str = "support@softunebd.com"
    smtp_from_name: str = "Softune"
    # Landing's own hosted logo — the icon mark (not the wordmark), for the
    # email header badge.
    email_logo_url: str = "https://www.softunebd.com/logo-icon.png"
    # A signup's pre-verification state (email/password/OTP/shop basics)
    # lives in Redis, not Postgres — see app/api/trial.py's module
    # docstring. This is that blob's TTL: long enough to fill out a
    # multi-step form, short enough that an abandoned signup just vanishes
    # on its own instead of needing manual cleanup.
    trial_signup_ttl_minutes: int = 45

    # The Free plan (app/plans.py): paid plans that are not renewed drop to Free,
    # and every plan's limits apply. FREE_PLAN_ENABLED=false in the environment
    # puts the old "pause the account" behaviour back.
    free_plan_enabled: bool = True
    # Deleting unused Free accounts (app/inactivity.py): "off" does nothing,
    # "report" only logs who would be warned or deleted, "on" sends the warnings
    # and deletes. Off unless the server says otherwise: a developer's worker
    # uses the live database.
    inactivity_deletion: str = "off"
    # Same three modes for Free accounts that never added a product
    # (app/unactivated.py): a 7-day rule instead of the 30-day one above.
    unactivated_deletion: str = "off"
    # Which real (plan="demo") tenant's login the public "See a live demo"
    # button mints a token for (app/api/public.py) — a shared, read-only
    # account, decoupled from trial signup entirely. Not a secret: this
    # identifies WHICH account, app/security.py mints the token itself, no
    # password involved.
    demo_user_email: str = "kallol.business.ds@gmail.com"
    # bKash personal/agent number shown on the dashboard's Billing page for
    # the self-serve "I already sent the money" flow (no payment gateway —
    # see dashboard/components/billing/billing-data.ts). Same number the
    # merchant sends to; app/mailer.py's manual_payment_submitted_email just
    # echoes it back in the notification for a quick cross-check.
    platform_bkash_number: str = "01831624571"
    # Personal inbox that gets a copy of every manual-payment notification
    # alongside SUPPORT (mailer.SUPPORT) — a second, direct-to-a-person
    # channel so a payment claim is never only sitting in a shared inbox.
    # Same address as demo_user_email above by coincidence, not by design —
    # kept as its own setting since the two mean different things (WHO the
    # demo account logs in as vs. WHO gets billing notifications).
    billing_notify_email: str = "kallol.business.ds@gmail.com"
    # Real support WhatsApp number — shown alongside SUPPORT (the email
    # address) anywhere a merchant needs a human, most importantly the
    # payment-overdue lockout message (app/api/auth.py) and renewal
    # reminder/overdue emails (app/mailer.py). Deliberately NOT the same
    # number as platform_bkash_number above — that's where money gets sent,
    # this is where a merchant reaches a person. Mixing the two up once
    # already, don't repeat it: keep every future "contact us" surface
    # pulling from this setting, never a hardcoded literal.
    support_whatsapp_number: str = "01630582639"

    @property
    def cors_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def is_dev(self) -> bool:
        return self.app_env == "development"


@lru_cache
def get_settings() -> Settings:
    """Cached so the .env file is parsed once per process, not per request."""
    return Settings()  # type: ignore[call-arg]


settings = get_settings()
