"""Router aggregation — one import for main.py."""

from fastapi import APIRouter, Depends

from app.api import (
    assistant_admin,
    assistant_public,
    ai,
    ai_agent,
    ai_images,
    ai_setup,
    analytics,
    auth,
    billing,
    commerce,
    shipping,
    suppliers,
    investors,
    courier,
    customers,
    events,
    fraud,
    help_desk,
    locked_preview,
    marketing,
    mcp,
    media,
    notifications,
    oauth,
    pages,
    payments,
    demo_access,
    edge,
    manage,
    pay,
    public,
    public_track,
    push,
    sites,
    superadmin,
    superadmin_ai,
    superadmin_billing,
    superadmin_contacts,
    superadmin_ops,
    platform_status,
    superadmin_marketing,
    superadmin_overview,
    superadmin_plans,
    superadmin_storage,
    superadmin_web_analytics,
    trial,
    trial_phone,
)
from app.security import block_demo_writes

api_router = APIRouter()
api_router.include_router(auth.router)
# auth.router is NOT gated here at the whole-router level — /login and
# /refresh run before any bearer token exists, so block_demo_writes (which
# resolves CurrentUser) would 401 every login attempt, demo or not. Its own
# authenticated writes (PATCH /me, PATCH /tenant, POST /change-password) are
# gated per-route instead — see auth.py. /logout is deliberately left open:
# ending your own session isn't a data write worth blocking for anyone.
#
# public (the unauthenticated storefront API) has no bearer token at all —
# the dependency would 401 every storefront visitor, so it's excluded
# entirely. Every other router below can mutate tenant data somewhere, so
# every one of them gets the demo read-only gate; it only ever acts on
# non-GET requests (see security.py).
_demo_guard = [Depends(block_demo_writes)]
api_router.include_router(analytics.router, dependencies=_demo_guard)
api_router.include_router(billing.router, dependencies=_demo_guard)
api_router.include_router(sites.router, dependencies=_demo_guard)
api_router.include_router(media.router, dependencies=_demo_guard)
api_router.include_router(pages.router, dependencies=_demo_guard)
api_router.include_router(commerce.router, dependencies=_demo_guard)
api_router.include_router(shipping.router, dependencies=_demo_guard)
api_router.include_router(suppliers.public_router)
api_router.include_router(suppliers.admin_router)
api_router.include_router(investors.public_router)
api_router.include_router(investors.admin_router)
api_router.include_router(customers.router, dependencies=_demo_guard)
api_router.include_router(manage.router, dependencies=_demo_guard)
api_router.include_router(events.router, dependencies=_demo_guard)
api_router.include_router(courier.router, dependencies=_demo_guard)
api_router.include_router(payments.router, dependencies=_demo_guard)
api_router.include_router(pay.admin_router, dependencies=_demo_guard)
# NOT gated by _demo_guard: the Softune Pay phone app has no dashboard login;
# it authenticates with its own device token (app/api/pay.py's current_device).
api_router.include_router(pay.device_router)
api_router.include_router(marketing.router, dependencies=_demo_guard)
api_router.include_router(fraud.router, dependencies=_demo_guard)
api_router.include_router(locked_preview.router, dependencies=_demo_guard)
api_router.include_router(help_desk.router, dependencies=_demo_guard)
api_router.include_router(notifications.router, dependencies=_demo_guard)
api_router.include_router(push.router, dependencies=_demo_guard)
api_router.include_router(public.router)
api_router.include_router(public_track.router)
# Called by our own storefront edge, not tenants; guarded by its own shared secret.
api_router.include_router(edge.router)
api_router.include_router(assistant_public.router)
api_router.include_router(assistant_admin.router, dependencies=_demo_guard)
api_router.include_router(demo_access.router)
api_router.include_router(ai.router, dependencies=_demo_guard)
api_router.include_router(ai.chat_router, dependencies=_demo_guard)
api_router.include_router(ai.actions_router, dependencies=_demo_guard)
api_router.include_router(ai.usage_router, dependencies=_demo_guard)
api_router.include_router(ai_images.router, dependencies=_demo_guard)
api_router.include_router(ai_setup.router, dependencies=_demo_guard)
api_router.include_router(ai_agent.router, dependencies=_demo_guard)
# NOT gated by _demo_guard: ChatGPT and the merchant's browser call these with
# no dashboard login (the guard demands one). /mcp has its own OAuth bearer
# auth; the OAuth public routes are protocol endpoints; the user routes below
# them carry the dashboard login as normal.
api_router.include_router(oauth.public_router)
api_router.include_router(mcp.router)
api_router.include_router(oauth.user_router, dependencies=_demo_guard)
# NOT gated by _demo_guard — a superadmin's own tenant is never "demo" plan
# and this router's own SuperAdminUser dependency (app/security.py) is a
# stricter gate than block_demo_writes anyway. See superadmin.py's docstring.
api_router.include_router(superadmin.router)
api_router.include_router(superadmin_ai.router)
api_router.include_router(superadmin_billing.router)
api_router.include_router(superadmin_contacts.router)
api_router.include_router(superadmin_ops.router)
api_router.include_router(superadmin_marketing.router)
api_router.include_router(superadmin_overview.router)
api_router.include_router(superadmin_plans.router)
api_router.include_router(superadmin_storage.router)
api_router.include_router(superadmin_web_analytics.router)
api_router.include_router(platform_status.public_router)
api_router.include_router(platform_status.admin_router)
# NOT gated by _demo_guard — trial signup has no tenant/site at all until
# POST /trial/complete creates one, and there's no bearer token during
# signup for block_demo_writes (which resolves CurrentUser) to even check.
# See app/api/trial.py's module docstring.
api_router.include_router(trial.router)
api_router.include_router(trial_phone.router)
