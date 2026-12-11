"""The bot check on the platform's own public forms: sign-up, login, forgot
password, demo access and the platform contact form.

Cloudflare Turnstile when TURNSTILE_SECRET_KEY is set, Google reCAPTCHA
otherwise. The fallback is what lets the backend ship before the secret is
configured (and before the frontends carry the new widget) without a gap or a
broken form: flip the setting, restart, and the platform forms switch over.

Storefront checkout and the storefront contact form do NOT come through here.
They run on customers' own domains, and a Turnstile widget only accepts a
fixed list of hostnames (max 10), so they stay on reCAPTCHA (app/recaptcha.py)
until that is worth solving.

The token travels in the same `recaptcha_token` request field either way, so
no schema or client signature changed; the field is just "the captcha token".
Turnstile has no score and no separate fallback widget: its managed mode
decides on its own whether to show a challenge, so there is no
needs-a-second-challenge outcome here.

Like reCAPTCHA, this fails OPEN when Cloudflare is unreachable (an outage must
not take down login), and a request with no token at all is always rejected
once the secret is configured.
"""

import logging

import httpx
from fastapi import HTTPException, status

from app import recaptcha
from app.config import settings

log = logging.getLogger(__name__)

VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"


async def _turnstile_ok(token: str, action: str, remote_ip: str | None) -> bool:
    if not token:
        return False
    data = {"secret": settings.turnstile_secret_key, "response": token}
    if remote_ip:
        data["remoteip"] = remote_ip
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            res = await client.post(VERIFY_URL, data=data)
        res.raise_for_status()
        body = res.json()
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("Turnstile verify unreachable, allowing request: %s", exc)
        return True
    if not body.get("success"):
        return False
    # The widget is rendered with this same action, so a token minted for the
    # login form can't be replayed against the contact form.
    if body.get("action") and body["action"] != action:
        log.warning("Turnstile action mismatch: expected %s, got %s", action, body.get("action"))
        return False
    return True


async def enforce(token: str, action: str, remote_ip: str | None, v2_token: str = "") -> None:
    """Raises a 400 when the check fails; returns quietly otherwise."""
    if not settings.turnstile_secret_key:
        recaptcha.enforce(await recaptcha.verify(token, action, remote_ip, v2_token))
        return
    if not await _turnstile_ok(token, action, remote_ip):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Captcha verification failed — please try again.")
