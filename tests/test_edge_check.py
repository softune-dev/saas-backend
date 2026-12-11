"""app/edge_check.py: does a merchant's domain really reach our storefront edge?

No database and no network: the resolver and the HTTPS client are faked.
"""

import httpx
import pytest

from app import edge_check


@pytest.fixture
def probe(monkeypatch):
    """Fake the HTTPS side. `handler(request)` answers (or raises) for the probe;
    `seen` records every request so a test can assert nothing was sent."""
    seen: list[httpx.Request] = []
    state = {"handler": lambda request: httpx.Response(200, headers={"x-softune-edge": "1"}, text="ok")}
    real_client = httpx.AsyncClient

    def factory(**kwargs):
        def handle(request):
            seen.append(request)
            return state["handler"](request)

        return real_client(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(edge_check.httpx, "AsyncClient", factory)
    return state, seen


def _resolves_to(monkeypatch, *addresses):
    async def fake(domain):
        return set(addresses)

    monkeypatch.setattr(edge_check, "_resolve", fake)


async def test_a_domain_pointed_at_us_with_a_certificate_is_connected(monkeypatch, probe):
    _resolves_to(monkeypatch, "52.74.180.187")
    state, seen = probe
    assert await edge_check.check_connected("shop.example.com") is True
    # It asked for the router's health path, over HTTPS, on the merchant's host.
    assert str(seen[0].url) == "https://shop.example.com/__router/health"


async def test_a_domain_behind_cloudflare_is_connected_too(monkeypatch, probe):
    # Proxied: DNS shows Cloudflare's addresses, not ours, but traffic still
    # reaches the router, which is what matters.
    _resolves_to(monkeypatch, "104.21.72.131", "172.67.185.31")
    assert await edge_check.check_connected("shop.example.com") is True


async def test_dns_pointing_elsewhere_is_not_connected(monkeypatch, probe):
    # Still on the old host: it answers 200, but never with our marker.
    _resolves_to(monkeypatch, "216.198.79.1")
    state, _ = probe
    state["handler"] = lambda request: httpx.Response(200, text="ok")
    assert await edge_check.check_connected("shop.example.com") is False


async def test_certificate_not_issued_yet_is_not_connected(monkeypatch, probe):
    _resolves_to(monkeypatch, "52.74.180.187")
    state, _ = probe

    def refuse(request):
        raise httpx.ConnectError("certificate verify failed")

    state["handler"] = refuse
    assert await edge_check.check_connected("shop.example.com") is False


async def test_a_wrong_status_is_not_connected(monkeypatch, probe):
    _resolves_to(monkeypatch, "52.74.180.187")
    state, _ = probe
    state["handler"] = lambda request: httpx.Response(502, headers={"x-softune-edge": "1"})
    assert await edge_check.check_connected("shop.example.com") is False


async def test_no_dns_record_yet_is_not_connected_and_sends_nothing(monkeypatch, probe):
    _resolves_to(monkeypatch)
    _, seen = probe
    assert await edge_check.check_connected("shop.example.com") is False
    assert seen == []


async def test_our_own_resolver_failing_is_unknown_not_a_false_negative(monkeypatch, probe):
    async def broken(domain):
        return None

    monkeypatch.setattr(edge_check, "_resolve", broken)
    _, seen = probe
    assert await edge_check.check_connected("shop.example.com") is None
    assert seen == []


@pytest.mark.parametrize(
    "address", ["127.0.0.1", "10.0.0.5", "169.254.169.254", "192.168.1.1", "::1"]
)
async def test_a_domain_pointed_at_our_own_network_is_never_probed(monkeypatch, probe, address):
    # The merchant chooses this name: it must not be a way to make our server
    # call internal addresses (cloud metadata, localhost, the private network).
    _resolves_to(monkeypatch, address)
    _, seen = probe
    assert await edge_check.check_connected("evil.example.com") is False
    assert seen == []


async def test_one_private_address_among_public_ones_still_refuses(monkeypatch, probe):
    _resolves_to(monkeypatch, "52.74.180.187", "10.0.0.5")
    _, seen = probe
    assert await edge_check.check_connected("evil.example.com") is False
    assert seen == []
