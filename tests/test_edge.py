"""The AWS storefront edge asks two questions of this API (app/api/edge.py):
which template serves a host, and may Caddy get a certificate for a domain."""

import pytest
from sqlalchemy import update

from app.config import settings
from app.db import SessionLocal
from app.models import Site

SECRET = {"X-Edge-Secret": "test-edge-secret"}


@pytest.fixture(autouse=True)
def _edge_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "edge_secret", "test-edge-secret")


async def _published_host(account, site) -> str:
    published = await account.post(f"/sites/{site['id']}/publish", json={})
    assert published.status_code == 200, published.text
    return f"{published.json()['subdomain']}.{settings.site_base_domain}"


async def test_route_names_the_template_for_a_published_store(account, site, client):
    host = await _published_host(account, site)
    res = await client.get("/edge/route", params={"host": host}, headers=SECRET)
    assert res.status_code == 200, res.text
    assert res.json() == {"template": "aurora", "blocked_ips": []}


async def test_route_is_case_and_port_insensitive(account, site, client):
    host = await _published_host(account, site)
    res = await client.get("/edge/route", params={"host": host.upper() + ":443"}, headers=SECRET)
    assert res.status_code == 200


async def test_route_lists_the_stores_blocked_ips(account, site, client):
    host = await _published_host(account, site)
    added = await account.post(f"/sites/{site['id']}/fraud/ip-blocklist", json={"ip_address": "203.0.113.9"})
    assert added.status_code == 201, added.text
    res = await client.get("/edge/route", params={"host": host}, headers=SECRET)
    assert res.json()["blocked_ips"] == ["203.0.113.9"]


async def test_route_404s_for_a_store_that_is_not_published(account, site, client):
    host = f"{account.subdomain}.{settings.site_base_domain}"
    res = await client.get("/edge/route", params={"host": host}, headers=SECRET)
    assert res.status_code == 404


async def test_route_does_not_match_on_the_first_label_alone(account, site, client):
    """public.py's lookup only reads the first label; a routing decision must
    not, or any domain beginning with a store's name would be served as it."""
    host = await _published_host(account, site)
    first_label = host.split(".")[0]
    res = await client.get("/edge/route", params={"host": f"{first_label}.example.org"}, headers=SECRET)
    assert res.status_code == 404


async def test_route_requires_the_shared_secret(account, site, client):
    host = await _published_host(account, site)
    assert (await client.get("/edge/route", params={"host": host})).status_code == 404
    wrong = await client.get("/edge/route", params={"host": host}, headers={"X-Edge-Secret": "nope"})
    assert wrong.status_code == 404


async def test_route_refuses_everything_when_no_secret_is_configured(account, site, client, monkeypatch):
    host = await _published_host(account, site)
    monkeypatch.setattr(settings, "edge_secret", "")
    res = await client.get("/edge/route", params={"host": host}, headers=SECRET)
    assert res.status_code == 503


async def test_tls_is_allowed_for_a_requested_custom_domain_only(account, site, client):
    domain = f"shop-{account.subdomain}.example.org"
    assert (await client.get("/edge/tls-allowed", params={"domain": domain})).status_code == 404

    async with SessionLocal() as db:
        await db.execute(update(Site).where(Site.id == site["id"]).values(pending_custom_domain=domain))
        await db.commit()

    res = await client.get("/edge/tls-allowed", params={"domain": domain.upper()})
    assert res.status_code == 200
    assert res.json() == {"allowed": True}
