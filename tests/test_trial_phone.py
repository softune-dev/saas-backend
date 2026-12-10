"""The sign-up phone step: a code by SMS, then the store can be made."""

import secrets
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app import cache, crud, sms
from app.api import trial
from app.config import settings
from app.db import SessionLocal
from app.models import User
from app.security import hash_otp
from tests.conftest import _cleanup


class FakeRedis:
    """Counters only. Keeps the rate limits deterministic: a real Redis would
    carry one run's counts into the next."""

    def __init__(self):
        self.counts: dict[str, int] = {}

    async def incr(self, key):
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    async def expire(self, key, seconds):
        return True


def _number() -> str:
    return "019" + f"{secrets.randbelow(10**8):08d}"


@pytest.fixture
async def flow(monkeypatch):
    """A pending sign-up held in memory, SMS switched on and faked."""
    pending: dict[str, dict] = {}
    texts: list[tuple[str, str]] = []
    made: list[str] = []
    state = {"sms_fails": False}

    monkeypatch.setattr(settings, "sms_api_key", "k")
    monkeypatch.setattr(settings, "sms_sender_id", "s")
    monkeypatch.setattr(cache, "client", lambda: FakeRedis_instance)
    FakeRedis_instance = FakeRedis()

    async def send(phone, code):
        if state["sms_fails"]:
            raise sms.SmsError("provider down")
        texts.append((phone, code))

    async def load(token, **kw):
        return dict(pending[token])

    async def save(token, data):
        pending[token] = dict(data)

    async def nothing(*a, **k):
        return None

    monkeypatch.setattr(sms, "send_otp", send)
    monkeypatch.setattr(trial, "_load_pending", load)
    monkeypatch.setattr(trial, "_save_pending", save)
    monkeypatch.setattr(trial.queue, "publish", nothing)
    monkeypatch.setattr(trial.cache, "drop", nothing)
    monkeypatch.setattr(trial.cache, "invalidate_site", nothing)
    real_create = crud.create_tenant_owner_and_site

    async def remember(*a, **k):
        user, site = await real_create(*a, **k)
        made.append(str(user.tenant_id))
        return user, site

    monkeypatch.setattr(trial.crud, "create_tenant_owner_and_site", remember)

    class Flow:
        pass

    f = Flow()
    f.pending, f.texts, f.made, f.state = pending, texts, made, state

    def add(phone=None, *, email_verified=True) -> str:
        token = uuid.uuid4().hex[:12]
        pending[token] = {
            "email": f"test-{token}@softune-test-fixtures.dev", "password_hash": "x",
            "full_name": "Test", "email_verified": email_verified,
            "shop_name": f"test-fixture-{token}", "phone": phone or _number(),
            "category": None, "tagline": None,
        }
        return token

    f.add = add
    yield f
    await _cleanup(made)


def _send(client, token):
    return client.post("/trial/phone/send", json={"signup_token": token})


def _verify(client, token, otp):
    return client.post("/trial/phone/verify", json={"signup_token": token, "otp": otp})


def _complete(client, token):
    return client.post("/trial/complete", json={"signup_token": token, "template_key": "aurora"})


async def test_a_code_is_sent_to_the_number_and_the_right_code_verifies_it(client, flow):
    token = flow.add()

    assert (await _send(client, token)).json() == {"sent": True}
    phone, code = flow.texts[0]
    assert phone == flow.pending[token]["phone"]
    assert "phone_otp_hash" in flow.pending[token] and code not in str(flow.pending[token])

    assert (await _verify(client, token, code)).json() == {"phone_verified": True}
    assert flow.pending[token]["phone_verified"] is True


async def test_send_needs_the_email_step_first_and_a_number(client, flow):
    assert (await _send(client, flow.add(email_verified=False))).status_code == 400
    token = flow.add()
    flow.pending[token]["phone"] = None
    assert (await _send(client, token)).status_code == 400
    assert flow.texts == []


async def test_a_number_that_already_has_a_free_store_gets_no_sms(client, flow):
    number = _number()
    assert flow.state is not None
    first = flow.add(number)
    flow.pending[first]["phone_verified"] = True
    assert (await _complete(client, first)).status_code == 200

    res = await _send(client, flow.add(number))

    assert res.status_code == 409
    assert flow.texts == []


async def test_a_number_gets_three_codes_an_hour_then_is_refused(client, flow):
    token = flow.add()
    codes = [(await _send(client, token)).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    assert len(flow.texts) == 3


async def test_a_provider_failure_says_so_and_keeps_no_code(client, flow):
    token = flow.add()
    flow.state["sms_fails"] = True

    res = await _send(client, token)

    assert res.status_code == 502
    assert "phone_otp_hash" not in flow.pending[token]


async def test_five_wrong_codes_burn_the_code(client, flow):
    token = flow.add()
    await _send(client, token)
    real = flow.texts[0][1]
    wrong = "000000" if real != "000000" else "111111"

    for _ in range(5):
        assert (await _verify(client, token, wrong)).status_code == 400
    assert (await _verify(client, token, real)).status_code == 429
    assert not flow.pending[token].get("phone_verified")


async def test_an_expired_code_is_refused(client, flow):
    token = flow.add()
    await _send(client, token)
    code = flow.texts[0][1]
    flow.pending[token]["phone_otp_expires_at"] = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()

    assert (await _verify(client, token, code)).status_code == 400


async def test_verify_before_any_code_was_sent_is_refused(client, flow):
    assert (await _verify(client, flow.add(), "123456")).status_code == 400


async def test_complete_is_refused_until_the_number_is_verified(client, flow):
    token = flow.add()

    res = await _complete(client, token)

    assert res.status_code == 400 and "verify your mobile" in res.json()["detail"]
    assert flow.made == []


async def test_changing_the_number_after_verifying_drops_the_verification(client, flow):
    token = flow.add()
    await _send(client, token)
    await _verify(client, token, flow.texts[0][1])
    assert flow.pending[token]["phone_verified"]

    res = await client.patch(
        "/trial/details",
        json={"signup_token": token, "shop_name": "Shop", "phone": _number()},
    )

    assert res.status_code == 200, res.text
    assert not flow.pending[token].get("phone_verified")
    assert (await _complete(client, token)).status_code == 400


async def test_keeping_the_same_number_keeps_the_verification(client, flow):
    token = flow.add()
    number = flow.pending[token]["phone"]
    await _send(client, token)
    await _verify(client, token, flow.texts[0][1])

    res = await client.patch(
        "/trial/details", json={"signup_token": token, "shop_name": "Renamed", "phone": number}
    )

    assert res.status_code == 200, res.text
    assert flow.pending[token]["phone_verified"] is True


async def test_a_verified_signup_completes_and_records_when(client, flow):
    token = flow.add()
    await _send(client, token)
    await _verify(client, token, flow.texts[0][1])

    res = await _complete(client, token)

    assert res.status_code == 200, res.text
    async with SessionLocal() as db:
        user = (await db.execute(select(User).where(User.tenant_id == uuid.UUID(flow.made[0])))).scalar_one()
    assert user.phone_verified_at is not None


async def test_with_sms_switched_off_signup_does_not_ask_for_a_code(client, flow, monkeypatch):
    monkeypatch.setattr(settings, "sms_api_key", "")
    token = flow.add()

    res = await _complete(client, token)

    assert res.status_code == 200, res.text
    assert (await _send(client, flow.add())).status_code == 400  # the step is not on
    async with SessionLocal() as db:
        user = (await db.execute(select(User).where(User.tenant_id == uuid.UUID(flow.made[0])))).scalar_one()
    assert user.phone_verified_at is None
