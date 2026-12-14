"""Endpoints for the AWS storefront edge (Caddy + deploy/aws/storefront-router).

Vercel used to do three jobs for storefronts: pick which template serves a
hostname, issue the HTTPS certificate, and hold the per-store IP blocklist.
Self-hosted, two small questions replace them, and both are answered here:

  GET /edge/route?host=...        "which template serves this host, and which
                                   visitor IPs are blocked there?"
                                   (the router calls it, cached ~60s)
  GET /edge/tls-allowed?domain=.. "may Caddy fetch a certificate for this
                                   domain?" (Caddy's on-demand TLS `ask`)

WHY THE HOST LOOKUP IS STRICT HERE: app/api/public.py's _find_published_site
matches on `host.split(".")[0]`, i.e. only the first label, which is fine for
serving data but too loose for a decision that makes a server take a domain on.
A subdomain here means exactly `{subdomain}.{SITE_BASE_DOMAIN}`; anything else
must equal a site's custom domain.

These tables are looked up by hostname, not by tenant: the caller is the
platform's own edge, not a tenant. That is why this file queries Site directly
instead of going through crud.get_scoped (CLAUDE.md rule 1 is about tenant
requests), and why /edge/route needs a shared secret.
"""

import secrets
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Query, status
from sqlalchemy import or_, select

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app import free_month
from app.config import settings
from app.db import get_db
from app.models import FraudIpBlocklistEntry, Site, Template, Tenant

DB = Annotated[AsyncSession, Depends(get_db)]

router = APIRouter(prefix="/edge", tags=["edge"])


def _clean_host(raw: str) -> str:
    return raw.strip().lower().split(":", 1)[0].rstrip(".")


def _require_secret(provided: str | None) -> None:
    # Unconfigured must refuse, not allow: an open /edge/route would hand out
    # every store's blocklist to anyone who asks.
    if not settings.edge_secret:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Edge routing is not configured")
    if not provided or not secrets.compare_digest(provided, settings.edge_secret):
        # 404, not 401/403: do not confirm the route exists (CLAUDE.md rule 3's reasoning).
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")


def _site_match(host: str):
    """SQL condition: this host is the site's own subdomain address or its
    connected custom domain."""
    suffix = f".{settings.site_base_domain.lower()}"
    conditions = [Site.custom_domain == host]
    if host.endswith(suffix):
        conditions.append(Site.subdomain == host[: -len(suffix)])
    return or_(*conditions)


@router.get("/route")
async def route(
    db: DB,
    host: Annotated[str, Query(min_length=3, max_length=253)],
    x_edge_secret: Annotated[str | None, Header()] = None,
) -> dict:
    _require_secret(x_edge_secret)
    host = _clean_host(host)

    row = (
        await db.execute(
            select(Site.id, Template.key, Tenant.plan, Tenant.free_ends_at)
            .join(Template, Template.id == Site.template_id)
            .join(Tenant, Tenant.id == Site.tenant_id)
            .where(_site_match(host), Site.status == "published")
        )
    ).first()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Site not found or not published")
    site_id, template_key, plan, free_ends_at = row

    ips = (
        await db.execute(
            select(FraudIpBlocklistEntry.ip_address).where(FraudIpBlocklistEntry.site_id == site_id)
        )
    ).scalars().all()
    return {
        "template": str(template_key),
        "blocked_ips": [str(ip) for ip in ips],
        # The router serves a closed page itself, so no template has to change.
        "locked": free_month.is_locked(plan, free_ends_at),
    }


@router.get("/tls-allowed")
async def tls_allowed(db: DB, domain: Annotated[str, Query(min_length=3, max_length=253)]) -> dict:
    """Caddy asks this before it requests a certificate for an unknown name.
    Without the question anyone could point a domain at us and make us request
    certificates for it until Let's Encrypt rate-limits the real stores.

    A domain a merchant has asked for but not yet connected (pending) is allowed
    too: the HTTPS check that decides "connected" needs the certificate to exist
    first. Public on purpose: it only says yes or no, and Caddy cannot send headers here.
    """
    domain = _clean_host(domain)
    found = (
        await db.execute(
            select(Site.id).where(
                or_(Site.custom_domain == domain, Site.pending_custom_domain == domain)
            )
        )
    ).first()
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown domain")
    return {"allowed": True}
