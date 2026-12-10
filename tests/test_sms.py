"""The BulkSMSBD sender: the right request goes out, and every failure is an SmsError."""

import httpx
import pytest

from app import sms
from app.config import settings


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setattr(settings, "sms_api_key", "secret-key-123")
    monkeypatch.setattr(settings, "sms_sender_id", "8809612345678")


def _fake_client(monkeypatch, *, response=None, error=None):
    sent = {}

    class FakeClient:
        def __init__(self, **kw): ...
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        async def post(self, url, data=None):
            sent["url"], sent["data"] = url, data
            if error:
                raise error
            return response

    monkeypatch.setattr(sms.httpx, "AsyncClient", FakeClient)
    return sent


def _reply(payload):
    return httpx.Response(200, json=payload, request=httpx.Request("POST", "https://x"))


def test_provider_number_is_the_880_form_however_it_was_typed():
    assert sms.provider_number("01712345678") == "8801712345678"
    assert sms.provider_number("+880 1712-345678") == "8801712345678"


def test_it_is_off_until_both_settings_are_filled_in(monkeypatch):
    monkeypatch.setattr(settings, "sms_api_key", "")
    monkeypatch.setattr(settings, "sms_sender_id", "")
    assert sms.enabled() is False
    monkeypatch.setattr(settings, "sms_api_key", "k")
    assert sms.enabled() is False  # a key with no sender number is still off
    monkeypatch.setattr(settings, "sms_sender_id", "s")
    assert sms.enabled() is True


async def test_a_successful_send_uses_https_and_the_fixed_wording(monkeypatch, configured):
    sent = _fake_client(monkeypatch, response=_reply({"response_code": 202}))

    await sms.send_otp("01712345678", "123456")

    assert sent["url"].startswith("https://")
    msg = sent["data"]["message"]
    assert msg == (
        "Your SoftuneBD OTP is 123456. Valid for 10 minutes. "
        "Do not share this code with anyone."
    )
    # One plain-ASCII SMS segment: longer or non-ASCII text multiplies the cost.
    assert len(msg) <= 160 and msg.isascii()
    assert sent["data"]["number"] == "8801712345678"
    assert sent["data"]["senderid"] == "8809612345678"


async def test_a_refusal_raises_and_does_not_leak_the_key(monkeypatch, configured):
    _fake_client(monkeypatch, response=_reply({"response_code": 1007}))

    with pytest.raises(sms.SmsError) as err:
        await sms.send_otp("01712345678", "123456")

    assert "secret-key-123" not in str(err.value)
    assert "1007" in str(err.value)


async def test_a_timeout_raises_sms_error(monkeypatch, configured):
    _fake_client(monkeypatch, error=httpx.ConnectTimeout("slow"))

    with pytest.raises(sms.SmsError):
        await sms.send_otp("01712345678", "123456")


async def test_a_non_json_reply_raises_sms_error(monkeypatch, configured):
    html = httpx.Response(502, text="<html>bad gateway</html>", request=httpx.Request("POST", "https://x"))
    _fake_client(monkeypatch, response=html)

    with pytest.raises(sms.SmsError):
        await sms.send_otp("01712345678", "123456")
