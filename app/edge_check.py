"""Is a merchant's own domain actually reaching our storefront edge?

This replaces vercel.check_domain_connected. Vercel could answer "is it attached
and is DNS right" from its API; with our own edge there is nothing to ask, so we
do what a visitor's browser does: resolve the name, connect over HTTPS with full
certificate checking, and look for the marker header the router puts on its
health response (deploy/aws/storefront-router/router.mjs).

Passing means DNS points at us AND a certificate was issued AND the router
answered, which is exactly "serving". A domain whose DNS is right but whose
certificate has not been issued yet reports False, which is the truth for a
visitor. The probe itself is what makes Caddy start issuing that certificate
(on-demand TLS), so the next check usually passes.
"""

import asyncio
import ipaddress
import logging
import socket

import httpx

from app.config import settings

log = logging.getLogger(__name__)

_HEALTH_PATH = "/__router/health"
_MARKER_HEADER = "x-softune-edge"
_PROBE_TIMEOUT = 12.0
_RESOLVE_TIMEOUT = 5.0


async def _resolve(domain: str) -> set[str] | None:
    """Every address the name resolves to. An empty set means it does not
    resolve (no record yet); None means the lookup itself failed, so we do not
    know."""
    loop = asyncio.get_running_loop()
    try:
        infos = await asyncio.wait_for(
            loop.getaddrinfo(domain, 443, type=socket.SOCK_STREAM), _RESOLVE_TIMEOUT
        )
    except socket.gaierror as exc:
        # "Name or service not known" / "no data": the record is not there.
        # Anything else (temporary failure in name resolution) is our resolver
        # having a bad moment, not an answer about the merchant's DNS.
        if exc.errno in (socket.EAI_NONAME, getattr(socket, "EAI_NODATA", socket.EAI_NONAME)):
            return set()
        return None
    except (TimeoutError, OSError):
        return None
    return {info[4][0] for info in infos}


async def check_connected(domain: str) -> bool | None:
    """True if `domain` serves our storefront edge, False if it does not (yet),
    None if we could not tell (our own resolver failed). Same three-state shape
    as the old Vercel check, so callers and the dashboard did not change."""
    addresses = await _resolve(domain)
    if addresses is None:
        return None
    if not addresses:
        return False

    # We make an outbound request to a name the merchant chose, so it must not
    # be a way to poke at our own network: a domain pointed at 127.0.0.1 or a
    # cloud metadata address would otherwise be probed from inside it. Our own
    # edge address is public, so a correctly set up domain is never refused.
    # (A name that re-resolves between this check and the connection is a
    # narrow window; what comes back must still carry our marker to count.)
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return False
        if not ip.is_global and address != settings.edge_ip:
            return False

    try:
        async with httpx.AsyncClient(timeout=_PROBE_TIMEOUT, follow_redirects=False) as http:
            response = await http.get(f"https://{domain}{_HEALTH_PATH}")
    except httpx.HTTPError as exc:
        # Refused, timed out, or the certificate is not there yet: not serving.
        log.info("edge check: %s not serving yet (%s)", domain, type(exc).__name__)
        return False
    return response.status_code == 200 and response.headers.get(_MARKER_HEADER) == "1"
