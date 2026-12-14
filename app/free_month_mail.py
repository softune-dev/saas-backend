"""The emails of the free month (app/free_month_sweep.py)."""

import html

from app.mailer import DASHBOARD, INK, MUTED, _btn, _renewal_contact_line, _shell


def _email(name: str | None, subject: str, heading: str, paragraphs: list[str], button: str) -> tuple[str, str, str]:
    greeting = f"Hi {name}," if name else "Hi,"
    billing_url = f"{DASHBOARD}/settings/billing"
    body = "".join(
        f'<p style="margin:0 0 16px 0;font-size:15px;line-height:1.55;color:{MUTED};">{html.escape(p)}</p>'
        for p in paragraphs
    )
    html_body = _shell(
        heading,
        f"""\
<tr>
  <td style="padding:28px 36px 24px 36px;">
    <p style="margin:0 0 8px 0;font-size:14px;color:{INK};">{html.escape(greeting)}</p>
    <h1 style="margin:0 0 10px 0;font-size:22px;line-height:1.3;font-weight:400;color:{INK};">{html.escape(heading)}</h1>
    {body}
    {_btn(billing_url, button)}
  </td>
</tr>
""",
    )
    text = "\n\n".join([greeting, *paragraphs, f"{button}: {billing_url}", "Softune, softunebd.com"])
    return subject, html_body, text


def warning_email(name: str | None, *, locked: bool, locks_on: str, delete_on: str) -> tuple[str, str, str]:
    """One warning. What it says comes from the store's state now, not from
    which warning it is, so a late worker never sends a stale sentence."""
    gone = (
        f"If it stays unpaid, your store, products, orders and uploaded files are permanently deleted on {delete_on}. "
        "This cannot be undone."
    )
    if locked:
        return _email(
            name,
            f"Your store is locked and will be deleted on {delete_on}",
            "Your store is locked",
            [
                "Your customers see a closed page and your dashboard only shows payment.",
                gone,
                "Pay for a plan and everything opens again at once.",
                _renewal_contact_line(),
            ],
            "Pay and open my store",
        )
    return _email(
        name,
        f"Your free month ends on {locks_on}",
        "Your free month is ending",
        [
            f"On {locks_on} your store closes to customers and your dashboard locks until you pay for a plan.",
            gone,
            _renewal_contact_line(),
        ],
        "Choose a plan",
    )


def launch_email(name: str | None, *, locks_on: str, delete_on: str) -> tuple[str, str, str]:
    """For stores that signed up when Free had no end date
    (scripts/announce_free_month.py)."""
    return _email(
        name,
        f"A change to your free store: it is free until {locks_on}",
        "Your free plan now lasts one month",
        [
            "Softune's free plan is changing from free with no end date to one free month.",
            f"Your month starts now. Your store stays free until {locks_on}.",
            f"After that it closes to customers and the dashboard locks until you pay. "
            f"A store still unpaid on {delete_on} is permanently deleted.",
            "Questions? Reply to this email.",
        ],
        "See the plans",
    )


def run_stopped_email(count: int, limit: int) -> tuple[str, str, str]:
    """Internal: too many stores came due at once, so none were deleted."""
    subject = f"Free month deletion stopped: {count} stores at once"
    text = (
        f"{count} stores are due for deletion, more than the limit of {limit}.\n"
        "None were deleted. Check tenants.free_ends_at and the worker logs before doing anything. "
        "Set FREE_MONTH_DELETION=report on the server to see the list without any action."
    )
    return subject, f'<pre style="font-family:inherit;white-space:pre-wrap;">{html.escape(text)}</pre>', text
