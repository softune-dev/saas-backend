"""app/captcha.py: Turnstile when its secret is set, reCAPTCHA otherwise.
Cloudflare is stubbed; nothing here touches the network or the database."""

import httpx
import pytest
from fastapi import HTTPException

from app import captcha
from app.config import settings


def _stub_cloudflare(monkeypatch, body=None, raises=None):
    class Client:
        def __init__(self, *a, **k): ...
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, url, data=None):
            if raises:
                raise raises
            return httpx.Response(200, json=body, request=httpx.Request("POST", url))

    monkeypatch.setattr(captcha.httpx, "AsyncClient", Client)


async def test_without_a_secret_it_defers_to_recaptcha(monkeypatch):
    monkeypatch.setattr(settings, "turnstile_secret_key", "")
    monkeypatch.setattr(settings, "recaptcha_secret_key", "")  # recaptcha skips when unset
    await captcha.enforce("", "login", None)


async def test_good_token_passes(monkeypatch):
    monkeypatch.setattr(settings, "turnstile_secret_key", "s")
    _stub_cloudflare(monkeypatch, {"success": True, "action": "login"})
    await captcha.enforce("tok", "login", "1.2.3.4")


async def test_missing_token_is_rejected(monkeypatch):
    monkeypatch.setattr(settings, "turnstile_secret_key", "s")
    with pytest.raises(HTTPException) as e:
        await captcha.enforce("", "login", None)
    assert e.value.status_code == 400


async def test_failed_token_is_rejected(monkeypatch):
    monkeypatch.setattr(settings, "turnstile_secret_key", "s")
    _stub_cloudflare(monkeypatch, {"success": False})
    with pytest.raises(HTTPException):
        await captcha.enforce("tok", "login", None)


async def test_token_for_another_form_is_rejected(monkeypatch):
    monkeypatch.setattr(settings, "turnstile_secret_key", "s")
    _stub_cloudflare(monkeypatch, {"success": True, "action": "contact"})
    with pytest.raises(HTTPException):
        await captcha.enforce("tok", "login", None)


async def test_cloudflare_outage_fails_open(monkeypatch):
    monkeypatch.setattr(settings, "turnstile_secret_key", "s")
    _stub_cloudflare(monkeypatch, raises=httpx.ConnectError("down"))
    await captcha.enforce("tok", "login", None)
