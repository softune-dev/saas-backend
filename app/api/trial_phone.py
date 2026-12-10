"""Sign-up step: prove the mobile number by SMS code.

Sits between the shop details and POST /trial/complete. The email code proves
the inbox; this proves the SIM, so opening a second Free store costs a second
working number, not just a second Gmail address.

Everything lives on the Redis-held pending signup (app/api/trial.py), exactly
like the email code: hashed, 10-minute expiry, 5 attempts. When the SMS
settings are blank the whole step is off and /trial/complete does not ask for
it (app/sms.py `enabled()`).
"""

import logging
import secrets
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, status

from app import cache, free_signup, sms
from app.api import trial
from app.api.trial import DB
from app.ratelimit import rate_limit
from app.schemas import TrialPhoneVerifyIn, TrialResendOtpIn
from app.security import generate_otp, hash_otp

log = logging.getLogger(__name__)

router = APIRouter(prefix="/trial/phone", tags=["trial"])

# Each text costs real money, so one number only gets a few per hour no matter
# how many devices ask. The per-IP limit on the route is the second fence.
_SENDS_PER_NUMBER_PER_HOUR = 3
_OTP_KEYS = ("phone_otp_hash", "phone_otp_expires_at", "phone_otp_attempts")


async def _number_may_receive_another_code(phone: str) -> bool:
    key = f"phone-otp:{free_signup.phone_key(phone)}"
    try:
        c = cache.client()
        count = await c.incr(key)
        if count == 1:
            await c.expire(key, 3600)
    except Exception as exc:  # noqa: BLE001 - same fail-open stance as ratelimit.py
        log.warning("phone otp counter failed: %s (allowing the send)", exc)
        return True
    return count <= _SENDS_PER_NUMBER_PER_HOUR


@router.post(
    "/send",
    dependencies=[Depends(rate_limit("trial-phone-send", limit=10, window_seconds=3600))],
)
async def send_code(payload: TrialResendOtpIn, db: DB) -> dict:
    if not sms.enabled():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Mobile verification is not switched on.")
    pending = await trial._load_pending(payload.signup_token)
    if not pending["email_verified"]:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Verify your email first.")
    phone = pending.get("phone")
    if not phone:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Please add your mobile number first.")

    # Before any SMS goes out, so a number that already has a store costs nothing.
    await free_signup.ensure_phone_available(db, phone)

    if not await _number_may_receive_another_code(phone):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many codes sent to this number. Please try again in an hour.",
        )

    code = generate_otp()
    try:
        await sms.send_otp(phone, code)
    except sms.SmsError as exc:
        log.error("sign-up SMS not sent: %s", exc)
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            "We couldn't send the code. Please try again in a minute.",
        ) from exc

    # Stored only after the send worked, so a failed send leaves no code behind.
    pending["phone_otp_hash"] = hash_otp(code)
    pending["phone_otp_expires_at"] = (
        datetime.now(UTC) + timedelta(minutes=trial._OTP_TTL_MINUTES)
    ).isoformat()
    pending["phone_otp_attempts"] = 0
    await trial._save_pending(payload.signup_token, pending)
    return {"sent": True}


@router.post(
    "/verify",
    dependencies=[Depends(rate_limit("trial-phone-verify", limit=20, window_seconds=600))],
)
async def verify_code(payload: TrialPhoneVerifyIn) -> dict:
    pending = await trial._load_pending(payload.signup_token)
    if pending.get("phone_verified"):
        return {"phone_verified": True}

    if not pending.get("phone_otp_hash"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Request a code first.")
    if pending.get("phone_otp_attempts", 0) >= trial._OTP_MAX_ATTEMPTS:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "Too many attempts — request a new code."
        )
    pending["phone_otp_attempts"] = pending.get("phone_otp_attempts", 0) + 1

    expired = datetime.now(UTC) > datetime.fromisoformat(pending["phone_otp_expires_at"])
    if expired or not secrets.compare_digest(pending["phone_otp_hash"], hash_otp(payload.otp)):
        await trial._save_pending(payload.signup_token, pending)
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Incorrect or expired code.")

    pending["phone_verified"] = True
    for key in _OTP_KEYS:
        pending.pop(key, None)
    await trial._save_pending(payload.signup_token, pending)
    return {"phone_verified": True}
