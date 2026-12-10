"""SMS one-time codes through BulkSMSBD (https://bulksmsbd.net).

Used for one thing: proving a new merchant holds the mobile number they gave at
sign-up, so one person cannot open Free store after Free store on numbers they
do not have. The email code proves the inbox, this proves the SIM.

OTP WORDING IS FIXED: BulkSMSBD's dashboard says OTPs must follow
"Your {Brand} OTP is XXXX". The message keeps that opening exactly and adds only
the expiry and a do-not-share line. Keep it plain English, under 160 characters
(Bangla would switch to Unicode: 70 per SMS, so the cost doubles), and no link.

Unlike the cache and queue helpers, a failure here is NOT swallowed. A user
waiting for a code needs to be told it did not go out; the caller turns
SmsError into a clean 502.
"""

import logging

import httpx

from app.config import settings

log = logging.getLogger(__name__)

_TIMEOUT_SECONDS = 8.0
_SUCCESS_CODE = 202
# Provider codes that mean OUR account needs attention, not the user's number:
# out of balance or past its validity date. Logged loudly so they get noticed.
_ACCOUNT_CODES = {1006, 1007, 1031, 1032}


class SmsError(Exception):
    """The code could not be sent. The message is safe to log (never holds the key)."""


def enabled() -> bool:
    """False until both settings are filled in; the sign-up then skips the phone step."""
    return bool(settings.sms_api_key and settings.sms_sender_id)


def provider_number(local_phone: str) -> str:
    """01712345678 -> 8801712345678, the form BulkSMSBD's `number` field takes."""
    digits = "".join(ch for ch in local_phone if ch.isascii() and ch.isdigit())
    return "880" + digits[-10:]


async def send_otp(local_phone: str, code: str) -> None:
    params = {
        "api_key": settings.sms_api_key,
        "type": "text",
        "number": provider_number(local_phone),
        "senderid": settings.sms_sender_id,
        "message": (
            f"Your SoftuneBD OTP is {code}. Valid for 10 minutes. "
            "Do not share this code with anyone."
        ),
    }
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS) as client:
            res = await client.post(settings.sms_api_url, data=params)
        body = res.json()
    except (httpx.HTTPError, ValueError) as exc:
        # str(exc) can echo the request URL; the key travels in the form body, not the URL.
        raise SmsError(f"could not reach the SMS provider: {type(exc).__name__}") from exc

    code_received = body.get("response_code") if isinstance(body, dict) else None
    if code_received == _SUCCESS_CODE:
        return
    level = logging.ERROR if code_received in _ACCOUNT_CODES else logging.WARNING
    log.log(level, "SMS provider refused a code: response_code=%s", code_received)
    raise SmsError(f"the SMS provider refused it (code {code_received})")
