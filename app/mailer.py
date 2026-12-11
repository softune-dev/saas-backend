"""Real outbound email — the first thing this codebase actually sends.

Everything before this (VAPID/push, notifications) was in-app only. This
uses plain smtplib over Hostinger's SMTP server with the real
support@softunebd.com mailbox, run off the event loop via asyncio.to_thread
since smtplib is a blocking library.

Blank SMTP_USERNAME/PASSWORD -> send_email() logs and returns False instead
of raising, same blank-able convention as every other integration key in
app/config.py — but unlike those, a failed OTP send is NOT swallowed by its
caller because the recipient has no other way to get the code they need.

All customer-facing templates share _shell() below. Gmail and Outlook
strip <link>/@font-face; the FONT_STACK's system fallbacks are what most
recipients see. The logo is a remote <img>, not a CID attachment — Gmail's
inbox list treats CID images as attachment chips under the subject.

Colors match the landing site (brand #FF5A36, ink #171717, canvas #EAEAEA).
Layout is table-based and inline-styled because that's what actually
survives Gmail/Outlook; rounded pills and 16px cards are progressive
enhancement, not something Outlook is expected to honor.
"""

import asyncio
import html
import logging
import smtplib
from email.header import Header
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr

from app.config import settings

log = logging.getLogger(__name__)

FONT_STACK = "'Manrope',-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif"
FONT_LINK = (
    '<link rel="preconnect" href="https://fonts.googleapis.com">'
    '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
    '<link href="https://fonts.googleapis.com/css2?family=Manrope:wght@400;500&amp;display=swap" '
    'rel="stylesheet">'
)

BRAND = "#FF5A36"
INK = "#171717"
MUTED = "#6B7280"
CANVAS = "#EAEAEA"
SURFACE = "#FFFFFF"
LINE = "#E5E7EB"
SOFT = "#F4F4F5"
SITE = "https://www.softunebd.com"
DASHBOARD = "https://dashboard.softunebd.com"
SUPPORT = "support@softunebd.com"


def _send_sync(
    to_email: str,
    subject: str,
    html_body: str,
    text_body: str,
    attachment: tuple[str, bytes] | None = None,
) -> None:
    # Every template here uses non-ASCII characters (em dashes) —
    # MIMEText defaults to us-ascii and Header() defaults to encoding only
    # non-ASCII runs, so both need an explicit utf-8 charset or these get
    # mangled in the actually-delivered email.
    alt = MIMEMultipart("alternative")
    alt.attach(MIMEText(text_body, "plain", "utf-8"))
    alt.attach(MIMEText(html_body, "html", "utf-8"))

    if attachment is not None:
        # A real attachment needs "mixed" as the outer container, with the
        # text/html alternative nested one level in — attaching a PDF
        # directly to an "alternative" part makes some clients (Gmail
        # included) treat the PDF as just another alternative rendering of
        # the message and silently drop it instead of showing it as a file.
        filename, data = attachment
        msg = MIMEMultipart("mixed")
        msg.attach(alt)
        part = MIMEApplication(data, _subtype="pdf")
        part.add_header("Content-Disposition", "attachment", filename=filename)
        msg.attach(part)
    else:
        msg = alt

    msg["Subject"] = Header(subject, "utf-8")
    msg["From"] = formataddr((settings.smtp_from_name, settings.smtp_from_email))
    msg["To"] = to_email

    with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=10) as server:
        server.login(settings.smtp_username, settings.smtp_password)
        server.sendmail(settings.smtp_from_email, [to_email], msg.as_string())


async def send_email(
    to_email: str,
    subject: str,
    html_body: str,
    text_body: str,
    attachment: tuple[str, bytes] | None = None,
) -> bool:
    """Returns False (never raises) if SMTP isn't configured or the send
    fails — callers that need the send to succeed check the return value
    themselves rather than relying on an exception. `attachment`, when
    given, is `(filename, file_bytes)` — currently only used for invoice
    PDFs (see worker.py's handle_generate_invoice_pdf)."""
    if not settings.smtp_username or not settings.smtp_password:
        log.warning("mailer: SMTP not configured, skipping send to %s", to_email)
        return False
    try:
        await asyncio.to_thread(_send_sync, to_email, subject, html_body, text_body, attachment)
        return True
    except Exception as exc:  # noqa: BLE001 - any SMTP/network failure is a clean False, not a 500
        log.warning("mailer: failed to send to %s: %s", to_email, exc)
        return False


RADIUS = "4px"


def _btn(href: str, label: str) -> str:
    return (
        f'<a href="{href}" style="display:inline-block;background-color:{BRAND};'
        f'color:#FFFFFF;font-size:14px;font-weight:400;'
        f'padding:12px 22px;border-radius:{RADIUS};text-decoration:none;">{label}</a>'
    )


def _shell(preheader: str, body_html: str, *, width: int = 560) -> str:
    """Shared wrapper: logo header, card body, quiet footer. Left-aligned
    copy — centered-everything emails read as 2016 templates."""
    return f"""\
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light">
<meta name="supported-color-schemes" content="light">
{FONT_LINK}
</head>
<body style="margin:0;padding:0;background-color:{CANVAS};font-family:{FONT_STACK};-webkit-font-smoothing:antialiased;">
  <span style="display:none;font-size:1px;line-height:1px;max-height:0;max-width:0;opacity:0;overflow:hidden;color:{CANVAS};">{preheader}&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;</span>
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background-color:{CANVAS};padding:40px 16px;">
    <tr>
      <td align="center">
        <table role="presentation" width="{width}" cellpadding="0" cellspacing="0"
               style="width:{width}px;max-width:100%;background-color:{SURFACE};border-radius:{RADIUS};overflow:hidden;">
          <tr>
            <td style="padding:28px 36px 0 36px;">
              <img src="{settings.email_logo_url}" alt="Softune" width="36" height="36" style="display:block;height:36px;width:36px;border:0;" />
            </td>
          </tr>
          {body_html}
          <tr>
            <td style="padding:8px 36px 28px 36px;">
              <p style="margin:0;font-size:12px;line-height:1.7;color:{MUTED};">
                Softune · Ecommerce for Bangladesh<br />
                <a href="{SITE}" style="color:{BRAND};text-decoration:none;">softunebd.com</a>
                &nbsp;·&nbsp;
                <a href="mailto:{SUPPORT}" style="color:{BRAND};text-decoration:none;">{SUPPORT}</a>
              </p>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>
"""


def otp_email(otp: str, recipient_name: str | None = None) -> tuple[str, str, str]:
    """Signup / login verification code."""
    greeting = f"Hi {html.escape(recipient_name)}," if recipient_name else "Hi,"
    greeting_text = f"Hi {recipient_name}," if recipient_name else "Hi,"
    subject = f"Your Softune code: {otp}"
    digits = "".join(c for c in otp if c.isdigit())[:6].ljust(6)
    cells = []
    for i, d in enumerate(digits):
        cells.append(
            f'<td width="44" height="52" align="center" valign="middle" '
            f'style="width:44px;height:52px;background-color:{SOFT};border:1px solid {LINE};'
            f'border-radius:{RADIUS};font-size:22px;font-weight:400;color:{INK};font-family:ui-monospace,Menlo,Consolas,monospace;">'
            f"{html.escape(d)}</td>"
        )
        if i < 5:
            cells.append('<td width="8" style="width:8px;font-size:0;line-height:0;">&nbsp;</td>')
    boxes = "".join(cells)

    body_html = f"""\
<tr>
  <td style="padding:28px 36px 8px 36px;">
    <p style="margin:0 0 8px 0;font-size:14px;color:{INK};">{greeting}</p>
    <h1 style="margin:0 0 10px 0;font-size:22px;line-height:1.3;font-weight:400;color:{INK};">Your verification code</h1>
    <p style="margin:0 0 24px 0;font-size:15px;line-height:1.55;color:{MUTED};">
      Enter this code to continue. It expires in 10 minutes.
    </p>
    <table role="presentation" cellpadding="0" cellspacing="0"><tr>{boxes}</tr></table>
    <p style="margin:24px 0 0 0;font-size:13px;line-height:1.5;color:{MUTED};">
      If you didn&apos;t request this, you can ignore this email.
    </p>
  </td>
</tr>
"""
    html_body = _shell(f"Your Softune code is {otp}", body_html)
    text_body = (
        f"{greeting_text}\n\n"
        f"Your Softune verification code is: {otp}\n\n"
        "It expires in 10 minutes. If you didn't request this, ignore this email.\n\n"
        "Softune — softunebd.com"
    )
    return subject, html_body, text_body


def ticket_created_email(
    recipient_name: str | None, ticket_number_display: str, subject: str, message: str,
) -> tuple[str, str, str]:
    """Sent to the merchant right after they open a ticket."""
    greeting = f"Hi {html.escape(recipient_name)}," if recipient_name else "Hi,"
    greeting_text = f"Hi {recipient_name}," if recipient_name else "Hi,"
    email_subject = f"[{ticket_number_display}] We received your ticket"
    subject_safe = html.escape(subject)
    message_safe = html.escape(message)

    body_html = f"""\
<tr>
  <td style="padding:28px 36px 8px 36px;">
    <p style="margin:0 0 8px 0;font-size:14px;color:{INK};">{greeting}</p>
    <h1 style="margin:0 0 10px 0;font-size:22px;line-height:1.3;font-weight:400;color:{INK};">We&apos;ve got it</h1>
    <p style="margin:0 0 22px 0;font-size:15px;line-height:1.55;color:{MUTED};">
      A real person will reply to this email. Keep this thread — it stays on ticket {html.escape(ticket_number_display)}.
    </p>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0"
           style="background-color:{SOFT};border-radius:{RADIUS};">
      <tr><td style="padding:16px 18px;">
        <p style="margin:0 0 4px 0;font-size:12px;color:{MUTED};">Ticket</p>
        <p style="margin:0 0 14px 0;font-size:16px;font-weight:400;color:{BRAND};">{html.escape(ticket_number_display)}</p>
        <p style="margin:0 0 4px 0;font-size:12px;color:{MUTED};">Subject</p>
        <p style="margin:0 0 14px 0;font-size:15px;font-weight:400;color:{INK};">{subject_safe}</p>
        <p style="margin:0 0 4px 0;font-size:12px;color:{MUTED};">Your message</p>
        <p style="margin:0;font-size:14px;line-height:1.55;color:{INK};white-space:pre-wrap;">{message_safe}</p>
      </td></tr>
    </table>
  </td>
</tr>
"""
    html_body = _shell(f"Ticket {ticket_number_display} received", body_html)
    text_body = (
        f"{greeting_text}\n\nWe've received your support request.\n\n"
        f"Ticket: {ticket_number_display}\nSubject: {subject}\n\nYour message:\n{message}\n\n"
        "Reply to this email any time — it stays on the same ticket.\n\n"
        f"Softune Support — {SUPPORT}"
    )
    return email_subject, html_body, text_body


def ticket_reply_email(
    recipient_name: str | None, ticket_number_display: str, subject: str, reply_message: str,
) -> tuple[str, str, str]:
    """Sent when a superadmin replies — one outbound message, not a chat bubble."""
    greeting = f"Hi {html.escape(recipient_name)}," if recipient_name else "Hi,"
    greeting_text = f"Hi {recipient_name}," if recipient_name else "Hi,"
    email_subject = f"[{ticket_number_display}] Re: {subject}"
    reply_safe = html.escape(reply_message)
    num_safe = html.escape(ticket_number_display)

    body_html = f"""\
<tr>
  <td style="padding:28px 36px 8px 36px;">
    <p style="margin:0 0 8px 0;font-size:14px;color:{INK};">{greeting}</p>
    <h1 style="margin:0 0 10px 0;font-size:22px;line-height:1.3;font-weight:400;color:{INK};">A reply on {num_safe}</h1>
    <p style="margin:0 0 22px 0;font-size:15px;line-height:1.55;color:{MUTED};">
      Here&apos;s an update on your request.
    </p>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0"
           style="background-color:{SOFT};border-radius:{RADIUS};border-left:3px solid {BRAND};">
      <tr><td style="padding:18px 20px;">
        <p style="margin:0;font-size:15px;line-height:1.6;color:{INK};white-space:pre-wrap;">{reply_safe}</p>
      </td></tr>
    </table>
    <p style="margin:20px 0 0 0;font-size:13px;line-height:1.5;color:{MUTED};">
      Need anything else? Reply to this email — it stays on the same ticket.
    </p>
  </td>
</tr>
"""
    html_body = _shell(f"Update on ticket {ticket_number_display}", body_html)
    text_body = (
        f"{greeting_text}\n\nHere's an update on {ticket_number_display}:\n\n"
        f"{reply_message}\n\nNeed anything else? Reply to this email.\n\n"
        f"Softune Support — {SUPPORT}"
    )
    return email_subject, html_body, text_body


def contact_email(
    name: str, email: str, phone: str | None, message: str,
) -> tuple[str, str, str]:
    """Internal — landing Contact Us form to the support inbox. Skips the
    branded shell; plain is more useful here than on-brand."""
    subject = f"Contact form — {name}"
    rows = [("Name", name), ("Email", email), ("Phone", phone or "—"), ("Message", message)]
    text_body = "New contact form submission:\n\n" + "\n".join(f"{k}: {v}" for k, v in rows)
    html_rows = "".join(
        f'<tr><td style="padding:8px 0;color:{MUTED};font-size:12px;'
        f'width:88px;vertical-align:top;">{k}</td>'
        f'<td style="padding:8px 0;color:{INK};font-size:14px;white-space:pre-wrap;">{html.escape(str(v))}</td></tr>'
        for k, v in rows
    )
    html_body = f"""\
<!DOCTYPE html>
<html><body style="margin:0;padding:24px;background:{CANVAS};font-family:{FONT_STACK};">
<table role="presentation" width="520" cellpadding="0" cellspacing="0" style="max-width:100%;background:{SURFACE};border-radius:{RADIUS};padding:8px 24px;">
<tr><td style="padding:20px 0 8px 0;">
<p style="margin:0;font-size:12px;font-weight:400;color:{BRAND};">Inbound</p>
<h2 style="margin:6px 0 0 0;font-size:20px;color:{INK};">New contact form</h2>
</td></tr>
{html_rows}
</table>
</body></html>
"""
    return subject, html_body, text_body


def manual_payment_submitted_email(
    *,
    tenant_name: str,
    tenant_slug: str,
    current_plan: str,
    owner_name: str | None,
    owner_email: str,
    site_subdomain: str | None,
    requested_plan_name: str,
    amount_taka: int,
    sender_number: str,
    trx_id: str,
    note: str | None,
) -> tuple[str, str, str]:
    """Internal — the dashboard Billing page's self-serve "I already sent
    the money" step (app/api/billing.py's submit_manual_payment). There's
    no payment gateway (see dashboard/components/billing/billing-data.ts's
    own docstring) and this deliberately doesn't create an Invoice or store
    the trx_id anywhere — this email IS the record. Sent once to SUPPORT
    (a real inbox someone checks and can reply to) and once more, separately,
    to settings.billing_notify_email so it's never only sitting in a shared
    inbox. Same plain, skip-the-branded-shell style as contact_email above —
    an internal ops notification, not something the merchant ever sees.
    """
    subject = f"Manual payment claim — {tenant_name} ({requested_plan_name}, ৳{amount_taka:,})"
    rows = [
        ("Tenant", f"{tenant_name} ({tenant_slug})"),
        ("Owner", f"{owner_name or '—'} <{owner_email}>"),
        ("Store", site_subdomain or "—"),
        ("Current plan", current_plan),
        ("Requesting plan", f"{requested_plan_name} (৳{amount_taka:,})"),
        ("Sent from (bKash number)", sender_number),
        ("Transaction ID", trx_id),
        ("Note", note or "—"),
    ]
    text_body = (
        "New manual payment claim — verify the trx_id against the bKash "
        f"merchant statement, then apply the plan change from Superadmin.\n\n"
        + "\n".join(f"{k}: {v}" for k, v in rows)
    )
    html_rows = "".join(
        f'<tr><td style="padding:8px 0;color:{MUTED};font-size:12px;'
        f'width:150px;vertical-align:top;">{html.escape(k)}</td>'
        f'<td style="padding:8px 0;color:{INK};font-size:14px;white-space:pre-wrap;">{html.escape(str(v))}</td></tr>'
        for k, v in rows
    )
    html_body = f"""\
<!DOCTYPE html>
<html><body style="margin:0;padding:24px;background:{CANVAS};font-family:{FONT_STACK};">
<table role="presentation" width="560" cellpadding="0" cellspacing="0" style="max-width:100%;background:{SURFACE};border-radius:{RADIUS};padding:8px 24px;">
<tr><td style="padding:20px 0 8px 0;">
<p style="margin:0;font-size:12px;font-weight:400;color:{BRAND};">Manual payment claim</p>
<h2 style="margin:6px 0 0 0;font-size:20px;color:{INK};">{html.escape(tenant_name)} → {html.escape(requested_plan_name)}</h2>
<p style="margin:8px 0 0 0;font-size:13px;color:{MUTED};">Verify the trx_id against the bKash merchant statement, then apply the plan change from Superadmin.</p>
</td></tr>
{html_rows}
</table>
</body></html>
"""
    return subject, html_body, text_body


def credit_purchase_submitted_email(
    *,
    tenant_name: str,
    tenant_slug: str,
    owner_name: str | None,
    owner_email: str,
    pack_name: str,
    credits: int,
    amount_taka: int,
    sender_number: str,
    trx_id: str,
    note: str | None,
) -> tuple[str, str, str]:
    """Internal — the AI image credits "I already sent the money" step
    (app/api/ai_images.py's submit_credit_purchase). Same reasoning as
    manual_payment_submitted_email above (different SKU, identical
    boundary): no gateway, sent to SUPPORT and settings.billing_notify_email
    as a human-readable fallback. A person can still verify trx_id and grant
    credits from Superadmin by hand, but app/api/public.py's
    bkash_sms_webhook usually beats them to it — see credit_purchase_
    confirmed_email below for the email sent once that happens.
    """
    subject = f"Credit purchase claim — {tenant_name} ({pack_name}, {credits} credits, ৳{amount_taka:,})"
    rows = [
        ("Tenant", f"{tenant_name} ({tenant_slug})"),
        ("Owner", f"{owner_name or '—'} <{owner_email}>"),
        ("Pack", f"{pack_name} — {credits} credits (৳{amount_taka:,})"),
        ("Sent from (bKash number)", sender_number),
        ("Transaction ID", trx_id),
        ("Note", note or "—"),
    ]
    text_body = (
        "New AI image credit purchase claim — verify the trx_id against the "
        f"bKash merchant statement, then grant {credits} credits from Superadmin.\n\n"
        + "\n".join(f"{k}: {v}" for k, v in rows)
    )
    html_rows = "".join(
        f'<tr><td style="padding:8px 0;color:{MUTED};font-size:12px;'
        f'width:150px;vertical-align:top;">{html.escape(k)}</td>'
        f'<td style="padding:8px 0;color:{INK};font-size:14px;white-space:pre-wrap;">{html.escape(str(v))}</td></tr>'
        for k, v in rows
    )
    html_body = f"""\
<!DOCTYPE html>
<html><body style="margin:0;padding:24px;background:{CANVAS};font-family:{FONT_STACK};">
<table role="presentation" width="560" cellpadding="0" cellspacing="0" style="max-width:100%;background:{SURFACE};border-radius:{RADIUS};padding:8px 24px;">
<tr><td style="padding:20px 0 8px 0;">
<p style="margin:0;font-size:12px;font-weight:400;color:{BRAND};">Credit purchase claim</p>
<h2 style="margin:6px 0 0 0;font-size:20px;color:{INK};">{html.escape(tenant_name)} → {html.escape(pack_name)} ({credits} credits)</h2>
<p style="margin:8px 0 0 0;font-size:13px;color:{MUTED};">Verify the trx_id against the bKash merchant statement, then grant credits from Superadmin.</p>
</td></tr>
{html_rows}
</table>
</body></html>
"""
    return subject, html_body, text_body


def chat_credit_purchase_submitted_email(
    *,
    tenant_name: str,
    tenant_slug: str,
    owner_name: str | None,
    owner_email: str,
    pack_name: str,
    credits: int,
    amount_taka: int,
    sender_number: str,
    trx_id: str,
    note: str | None,
) -> tuple[str, str, str]:
    """Same shape and boundary as credit_purchase_submitted_email above —
    the OTHER currency (chat credits, app/chat_credits.py), a completely
    separate claim/grant flow so the two are never confused in an ops
    inbox either. Same webhook-usually-beats-a-human caveat applies."""
    subject = f"Chat credit purchase claim — {tenant_name} ({pack_name}, {credits} credits, ৳{amount_taka:,})"
    rows = [
        ("Tenant", f"{tenant_name} ({tenant_slug})"),
        ("Owner", f"{owner_name or '—'} <{owner_email}>"),
        ("Pack", f"{pack_name} — {credits} chat credits (৳{amount_taka:,})"),
        ("Sent from (bKash number)", sender_number),
        ("Transaction ID", trx_id),
        ("Note", note or "—"),
    ]
    text_body = (
        "New chat credit purchase claim — verify the trx_id against the "
        f"bKash merchant statement, then grant {credits} chat credits from Superadmin.\n\n"
        + "\n".join(f"{k}: {v}" for k, v in rows)
    )
    html_rows = "".join(
        f'<tr><td style="padding:8px 0;color:{MUTED};font-size:12px;'
        f'width:150px;vertical-align:top;">{html.escape(k)}</td>'
        f'<td style="padding:8px 0;color:{INK};font-size:14px;white-space:pre-wrap;">{html.escape(str(v))}</td></tr>'
        for k, v in rows
    )
    html_body = f"""\
<!DOCTYPE html>
<html><body style="margin:0;padding:24px;background:{CANVAS};font-family:{FONT_STACK};">
<table role="presentation" width="560" cellpadding="0" cellspacing="0" style="max-width:100%;background:{SURFACE};border-radius:{RADIUS};padding:8px 24px;">
<tr><td style="padding:20px 0 8px 0;">
<p style="margin:0;font-size:12px;font-weight:400;color:{BRAND};">Chat credit purchase claim</p>
<h2 style="margin:6px 0 0 0;font-size:20px;color:{INK};">{html.escape(tenant_name)} → {html.escape(pack_name)} ({credits} chat credits)</h2>
<p style="margin:8px 0 0 0;font-size:13px;color:{MUTED};">Verify the trx_id against the bKash merchant statement, then grant chat credits from Superadmin.</p>
</td></tr>
{html_rows}
</table>
</body></html>
"""
    return subject, html_body, text_body


def welcome_email(recipient_name: str | None = None) -> tuple[str, str, str]:
    """Sent once after signup — the Free store already exists."""
    greeting = f"Hi {html.escape(recipient_name)}," if recipient_name else "Hi,"
    greeting_text = f"Hi {recipient_name}," if recipient_name else "Hi,"
    subject = "Your Softune store is ready"

    items = [
        ("Theme editor", "Colors, fonts, and sections — live preview, no code."),
        ("Payments that Bangladesh uses", "Cash on Delivery, manual bKash, Nagad and Rocket, and Softune Pay."),
        ("Courier, connected", "Steadfast, with your own merchant account."),
        ("Free, no card", "10 products and 50 orders a month. Free as long as you're active."),
    ]
    rows_html = "".join(
        f'<tr>'
        f'<td valign="top" width="28" style="padding:0 0 14px 0;font-size:14px;color:{MUTED};">{i}.</td>'
        f'<td valign="top" style="padding:0 0 14px 0;">'
        f'<p style="margin:0;font-size:15px;font-weight:400;color:{INK};">{title}</p>'
        f'<p style="margin:4px 0 0 0;font-size:14px;line-height:1.5;color:{MUTED};">{desc}</p>'
        f'</td></tr>'
        for i, (title, desc) in enumerate(items, start=1)
    )
    rows_text = "\n".join(f"{i}. {t} — {d}" for i, (t, d) in enumerate(items, start=1))

    body_html = f"""\
<tr>
  <td style="padding:28px 36px 8px 36px;">
    <p style="margin:0 0 8px 0;font-size:14px;color:{INK};">{greeting}</p>
    <h1 style="margin:0 0 10px 0;font-size:22px;line-height:1.3;font-weight:400;color:{INK};">Your store is live</h1>
    <p style="margin:0 0 24px 0;font-size:15px;line-height:1.55;color:{MUTED};">
      You are on the Free plan. Open the dashboard, add a product, and make the store yours.
    </p>
    {_btn(DASHBOARD, "Open dashboard")}
  </td>
</tr>
<tr>
  <td style="padding:32px 36px 8px 36px;">
    <p style="margin:0 0 16px 0;font-size:14px;font-weight:400;color:{INK};">What you can do now</p>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0">{rows_html}</table>
  </td>
</tr>
"""
    html_body = _shell("Your Softune store is ready — Free plan, no card", body_html)
    text_body = (
        f"{greeting_text}\n\n"
        "Your store is live on the Free plan — no credit card.\n\n"
        f"Open dashboard: {DASHBOARD}\n\n"
        f"{rows_text}\n\n"
        "Questions? Reply to this email.\n\n"
        "Softune — softunebd.com"
    )
    return subject, html_body, text_body




def _renewal_contact_line() -> str:
    """Shared by all three plan-renewal emails below — bKash number to pay
    to, WhatsApp to confirm with, support email as a fallback. Centralized
    so the three templates can't drift on which contact channel they show
    (already happened once with app/api/auth.py's lockout message using the
    wrong number — see settings.support_whatsapp_number's own docstring)."""
    return (
        f"Pay via bKash ({settings.platform_bkash_number}), then send your "
        f"Transaction ID on WhatsApp ({settings.support_whatsapp_number}) or "
        f"reply to this email."
    )


def _per(months: int) -> str:
    """After an amount in the renewal emails: "/mo", or " for 12 months"."""
    return "/mo" if months == 1 else f" for {months} months"


def plan_renewal_upcoming_email(
    recipient_name: str | None, plan_name: str, amount_taka: int, renews_on: str, days_left: int,
    months: int = 1,
) -> tuple[str, str, str]:
    """Sent once, `days_left` days before Tenant.plan_renews_at — see
    app/worker.py's notify_upcoming_renewals. First of three escalating
    reminders (this one, plan_payment_due_email, plan_access_paused_email);
    this is the only one sent BEFORE the due date, so it's the calmest —
    just the date and a link, no warning language yet.
    """
    greeting = f"Hi {html.escape(recipient_name)}," if recipient_name else "Hi,"
    greeting_text = f"Hi {recipient_name}," if recipient_name else "Hi,"
    subject = f"Your {plan_name} plan renews in {days_left} day{'s' if days_left != 1 else ''}"
    billing_url = f"{DASHBOARD}/settings/billing"

    body_html = f"""\
<tr>
  <td style="padding:28px 36px 8px 36px;">
    <p style="margin:0 0 8px 0;font-size:14px;color:{INK};">{greeting}</p>
    <h1 style="margin:0 0 10px 0;font-size:22px;line-height:1.3;font-weight:400;color:{INK};">Renewal coming up</h1>
    <p style="margin:0 0 16px 0;font-size:15px;line-height:1.55;color:{MUTED};">
      Your {html.escape(plan_name)} plan (৳{amount_taka:,}{_per(months)}) renews on {html.escape(renews_on)}
      — {days_left} day{"s" if days_left != 1 else ""} from now.
    </p>
    <p style="margin:0 0 24px 0;font-size:15px;line-height:1.55;color:{MUTED};">
      {_renewal_contact_line()}
    </p>
    {_btn(billing_url, "Open Billing")}
  </td>
</tr>
"""
    html_body = _shell(f"{plan_name} renews in {days_left} day(s)", body_html)
    text_body = (
        f"{greeting_text}\n\n"
        f"Your {plan_name} plan (৳{amount_taka:,}{_per(months)}) renews on {renews_on} — "
        f"{days_left} day{'s' if days_left != 1 else ''} from now.\n\n"
        f"{_renewal_contact_line()}\n\n"
        f"Billing: {billing_url}\n\n"
        "Softunebd — softunebd.com"
    )
    return subject, html_body, text_body


def plan_payment_confirmed_email(
    recipient_name: str | None, plan_name: str, amount_taka: int, trx_id: str,
) -> tuple[str, str, str]:
    """Sent the moment app/api/public.py's bkash_sms_webhook auto-matches a
    PaymentClaim (migrations/068) against a real deposit SMS and upgrades
    Tenant.plan — the merchant's confirmation that their manual payment
    actually landed, without anyone from the team having to tell them by
    hand.
    """
    greeting = f"Hi {html.escape(recipient_name)}," if recipient_name else "Hi,"
    greeting_text = f"Hi {recipient_name}," if recipient_name else "Hi,"
    subject = f"Payment confirmed — {plan_name} plan is active"
    billing_url = f"{DASHBOARD}/settings/billing"

    body_html = f"""\
<tr>
  <td style="padding:28px 36px 8px 36px;">
    <p style="margin:0 0 8px 0;font-size:14px;color:{INK};">{greeting}</p>
    <h1 style="margin:0 0 10px 0;font-size:22px;line-height:1.3;font-weight:400;color:{INK};">Payment confirmed</h1>
    <p style="margin:0 0 16px 0;font-size:15px;line-height:1.55;color:{MUTED};">
      We've matched your ৳{amount_taka:,} payment (Transaction ID {html.escape(trx_id)}) and your
      {html.escape(plan_name)} plan is now active.
    </p>
    {_btn(billing_url, "Open Billing")}
  </td>
</tr>
"""
    html_body = _shell(f"{plan_name} plan is active", body_html)
    text_body = (
        f"{greeting_text}\n\n"
        f"We've matched your ৳{amount_taka:,} payment (Transaction ID {trx_id}) and your "
        f"{plan_name} plan is now active.\n\n"
        f"Billing: {billing_url}\n\n"
        "Softunebd — softunebd.com"
    )
    return subject, html_body, text_body


def credit_purchase_confirmed_email(
    recipient_name: str | None,
    credit_kind_label: str,
    credits: int,
    amount_taka: int,
    trx_id: str,
) -> tuple[str, str, str]:
    """Sent the moment app/api/public.py's bkash_sms_webhook auto-matches a
    PaymentClaim (kind="image_credits"/"chat_credits", migrations/069)
    against a real deposit SMS and grants the credits — the same "landed
    without anyone from the team having to tell you by hand" confirmation
    as plan_payment_confirmed_email above, for a credit-pack purchase
    instead of a plan upgrade. `credit_kind_label` is "AI image" or "AI
    chat" — plain English, not the internal kind string.
    """
    greeting = f"Hi {html.escape(recipient_name)}," if recipient_name else "Hi,"
    greeting_text = f"Hi {recipient_name}," if recipient_name else "Hi,"
    subject = f"Payment confirmed — {credits} {credit_kind_label} credits added"
    billing_url = f"{DASHBOARD}/settings/billing"

    body_html = f"""\
<tr>
  <td style="padding:28px 36px 8px 36px;">
    <p style="margin:0 0 8px 0;font-size:14px;color:{INK};">{greeting}</p>
    <h1 style="margin:0 0 10px 0;font-size:22px;line-height:1.3;font-weight:400;color:{INK};">Payment confirmed</h1>
    <p style="margin:0 0 16px 0;font-size:15px;line-height:1.55;color:{MUTED};">
      We've matched your ৳{amount_taka:,} payment (Transaction ID {html.escape(trx_id)}) and added
      {credits} {html.escape(credit_kind_label)} credits to your account.
    </p>
    {_btn(billing_url, "Open Billing")}
  </td>
</tr>
"""
    html_body = _shell(f"{credits} {credit_kind_label} credits added", body_html)
    text_body = (
        f"{greeting_text}\n\n"
        f"We've matched your ৳{amount_taka:,} payment (Transaction ID {trx_id}) and added "
        f"{credits} {credit_kind_label} credits to your account.\n\n"
        f"Billing: {billing_url}\n\n"
        "Softunebd — softunebd.com"
    )
    return subject, html_body, text_body


def plan_payment_due_email(
    recipient_name: str | None, plan_name: str, amount_taka: int, grace_days: int,
    months: int = 1, to_free: bool = False, deletion_days: int = 30,
) -> tuple[str, str, str]:
    """Sent once, the moment Tenant.plan_renews_at passes with no renewal
    confirmed — see app/worker.py's notify_plan_overdue. Access is still
    fully open at this point (that only changes at grace_days, per
    plan_access_paused_email below) — this is the "please pay now" nudge,
    not a lockout notice.
    """
    greeting = f"Hi {html.escape(recipient_name)}," if recipient_name else "Hi,"
    greeting_text = f"Hi {recipient_name}," if recipient_name else "Hi,"
    subject = f"Payment due — your {plan_name} plan"
    billing_url = f"{DASHBOARD}/settings/billing"
    days = f"{grace_days} day{'s' if grace_days != 1 else ''}"
    consequence = (
        f"but your store moves to the Free plan in {days} if we don't hear from you. "
        "Nothing is deleted."
        if to_free
        # Must match worker.PLAN_DELETION_GRACE_DAYS: this email once promised that
        # nothing is ever deleted, while the sweep deletes an abandoned account.
        else f"but access will pause in {days} if we don't hear from you. An account that "
        f"stays unpaid for {deletion_days} days after that is deleted. We email you first."
    )

    body_html = f"""\
<tr>
  <td style="padding:28px 36px 8px 36px;">
    <p style="margin:0 0 8px 0;font-size:14px;color:{INK};">{greeting}</p>
    <h1 style="margin:0 0 10px 0;font-size:22px;line-height:1.3;font-weight:400;color:{INK};">Payment due today</h1>
    <p style="margin:0 0 16px 0;font-size:15px;line-height:1.55;color:{MUTED};">
      Your {html.escape(plan_name)} plan (৳{amount_taka:,}{_per(months)}) was due today. Your dashboard
      is still fully open — nothing is paused yet — {consequence}
    </p>
    <p style="margin:0 0 24px 0;font-size:15px;line-height:1.55;color:{MUTED};">
      {_renewal_contact_line()}
    </p>
    {_btn(billing_url, "Open Billing")}
  </td>
</tr>
"""
    html_body = _shell(f"{plan_name} payment due today", body_html)
    text_body = (
        f"{greeting_text}\n\n"
        f"Your {plan_name} plan (৳{amount_taka:,}{_per(months)}) was due today. Your dashboard is "
        f"still fully open, {consequence}\n\n"
        f"{_renewal_contact_line()}\n\n"
        f"Billing: {billing_url}\n\n"
        "Softunebd — softunebd.com"
    )
    return subject, html_body, text_body


def plan_access_paused_email(
    recipient_name: str | None, plan_name: str, amount_taka: int, months: int = 1,
    deletion_days: int = 30,
) -> tuple[str, str, str]:
    """Sent once, the moment app/worker.py's sweep_overdue_plans actually
    flips Tenant.status to "payment_overdue" (grace_days after the due
    date) — third of four escalating emails (upcoming, due, this one,
    plan_deletion_warning_email below), and the only one that coincides
    with login actually being blocked (see app/api/auth.py's
    _check_tenant_access). The reassurance that data is untouched matters
    most here, not less — this is the email someone reads right after
    they've just been locked out.
    """
    greeting = f"Hi {html.escape(recipient_name)}," if recipient_name else "Hi,"
    greeting_text = f"Hi {recipient_name}," if recipient_name else "Hi,"
    subject = f"Access paused — your {plan_name} plan"
    billing_url = f"{DASHBOARD}/settings/billing"
    # Must match worker.PLAN_DELETION_GRACE_DAYS, like plan_payment_due_email.
    kept = (
        "Your store, products, orders and settings are kept as you left them. An account "
        f"that stays unpaid for {deletion_days} days from now is deleted. We email you first."
    )

    body_html = f"""\
<tr>
  <td style="padding:28px 36px 8px 36px;">
    <p style="margin:0 0 8px 0;font-size:14px;color:{INK};">{greeting}</p>
    <h1 style="margin:0 0 10px 0;font-size:22px;line-height:1.3;font-weight:400;color:{INK};">Dashboard access is paused</h1>
    <p style="margin:0 0 16px 0;font-size:15px;line-height:1.55;color:{MUTED};">
      Your {html.escape(plan_name)} plan (৳{amount_taka:,}{_per(months)}) is still unpaid, so login is
      paused for now. {kept}
    </p>
    <p style="margin:0 0 24px 0;font-size:15px;line-height:1.55;color:{MUTED};">
      {_renewal_contact_line()} We'll restore access as soon as it's confirmed —
      usually within a few hours.
    </p>
    {_btn(billing_url, "Open Billing")}
  </td>
</tr>
"""
    html_body = _shell(f"{plan_name} access paused", body_html)
    text_body = (
        f"{greeting_text}\n\n"
        f"Your {plan_name} plan (৳{amount_taka:,}{_per(months)}) is still unpaid, so login is paused "
        f"for now. {kept}\n\n"
        f"{_renewal_contact_line()} We'll restore access as soon as it's confirmed — "
        "usually within a few hours.\n\n"
        f"Billing: {billing_url}\n\n"
        "Softunebd — softunebd.com"
    )
    return subject, html_body, text_body


def plan_lapsed_email(
    recipient_name: str | None, plan_name: str, products_shown: int, domain_days: int,
) -> tuple[str, str, str]:
    """Sent when an unpaid plan drops to Free (app/plan_lapse.py). The store is
    still running and nothing was deleted, so this says exactly what changed and
    that paying brings everything back."""
    greeting = f"Hi {html.escape(recipient_name)}," if recipient_name else "Hi,"
    greeting_text = f"Hi {recipient_name}," if recipient_name else "Hi,"
    subject = "Your store is now on the Free plan"
    billing_url = f"{DASHBOARD}/settings/billing"
    facts = [
        f"Your {products_shown} best selling products stay on your store. The others are kept and hidden.",
        f"Your custom domain works for {domain_days} more days, then your store uses its SoftuneBD address.",
        "Customers, fraud protection, AI and other paid features are locked. Their data is kept.",
    ]
    rows = "".join(
        f'<p style="margin:0 0 8px 0;font-size:15px;line-height:1.55;color:{MUTED};">{html.escape(f)}</p>'
        for f in facts
    )
    body_html = f"""\
<tr>
  <td style="padding:28px 36px 8px 36px;">
    <p style="margin:0 0 8px 0;font-size:14px;color:{INK};">{greeting}</p>
    <h1 style="margin:0 0 10px 0;font-size:22px;line-height:1.3;font-weight:400;color:{INK};">Your store is on the Free plan</h1>
    <p style="margin:0 0 16px 0;font-size:15px;line-height:1.55;color:{MUTED};">
      Your {html.escape(plan_name)} plan was not renewed, so your store moved to Free. It is
      still live and nothing was deleted.
    </p>
    {rows}
    <p style="margin:16px 0 24px 0;font-size:15px;line-height:1.55;color:{MUTED};">
      Pay for a plan any time and everything comes back as it was.
    </p>
    {_btn(billing_url, "Open Billing")}
  </td>
</tr>
"""
    html_body = _shell("Your store is now on the Free plan", body_html)
    text_body = (
        f"{greeting_text}\n\n"
        f"Your {plan_name} plan was not renewed, so your store moved to Free. It is still "
        "live and nothing was deleted.\n\n" + "\n".join(facts) + "\n\n"
        "Pay for a plan any time and everything comes back as it was.\n\n"
        f"Billing: {billing_url}\n\n"
        "Softunebd, softunebd.com"
    )
    return subject, html_body, text_body


def plan_deletion_warning_email(
    recipient_name: str | None, plan_name: str, days_left: int,
) -> tuple[str, str, str]:
    """Sent once, PLAN_DELETION_WARNING_LEAD_DAYS before
    app/worker.py's sweep_abandoned_paid_accounts would actually delete the
    tenant — the last of four escalating emails in this whole lifecycle,
    and the only one in it that mentions deletion at all. Everything before
    this point (payment due, access paused) was explicit that nothing was
    at risk; this is the one genuine "this is really happening" notice, so
    it says so plainly instead of softening it.
    """
    greeting = f"Hi {html.escape(recipient_name)}," if recipient_name else "Hi,"
    greeting_text = f"Hi {recipient_name}," if recipient_name else "Hi,"
    subject = f"Final notice — your {plan_name} account will be deleted in {days_left} days"
    billing_url = f"{DASHBOARD}/settings/billing"

    body_html = f"""\
<tr>
  <td style="padding:28px 36px 8px 36px;">
    <p style="margin:0 0 8px 0;font-size:14px;color:{INK};">{greeting}</p>
    <h1 style="margin:0 0 10px 0;font-size:22px;line-height:1.3;font-weight:400;color:{INK};">Your account will be permanently deleted</h1>
    <p style="margin:0 0 16px 0;font-size:15px;line-height:1.55;color:{MUTED};">
      Your {html.escape(plan_name)} plan has been unpaid for almost a month now. In
      {days_left} day{"s" if days_left != 1 else ""}, your store, products, orders, and every
      uploaded file will be permanently deleted — this cannot be undone once it happens.
    </p>
    <p style="margin:0 0 24px 0;font-size:15px;line-height:1.55;color:{MUTED};">
      {_renewal_contact_line()} Paying now stops the deletion and restores access immediately.
    </p>
    {_btn(billing_url, "Open Billing")}
  </td>
</tr>
"""
    html_body = _shell(f"Final notice — {plan_name} account deletes in {days_left} days", body_html)
    text_body = (
        f"{greeting_text}\n\n"
        f"Your {plan_name} plan has been unpaid for almost a month now. In "
        f"{days_left} day{'s' if days_left != 1 else ''}, your store, products, orders, "
        "and every uploaded file will be permanently deleted — this cannot be undone once "
        "it happens.\n\n"
        f"{_renewal_contact_line()} Paying now stops the deletion and restores access "
        "immediately.\n\n"
        f"Billing: {billing_url}\n\n"
        "Softunebd — softunebd.com"
    )
    return subject, html_body, text_body


def free_inactivity_warning_email(
    recipient_name: str | None, *, number: int, idle_days: int, delete_on: str
) -> tuple[str, str, str]:
    """One of the three warnings before an unused Free account is deleted
    (app/inactivity.py). Says plainly what happens, when, and that logging in
    once is enough."""
    greeting = f"Hi {html.escape(recipient_name)}," if recipient_name else "Hi,"
    greeting_text = f"Hi {recipient_name}," if recipient_name else "Hi,"
    final = number == 3
    subject = (
        f"Last warning: your free store will be deleted on {delete_on}"
        if final
        else f"Log in to keep your free store (deleted on {delete_on})"
    )
    heading = "Your free store is about to be deleted" if final else "Your free store has been quiet"
    what = (
        f"Nothing has happened in your store for {idle_days} days. If it stays unused, your store, "
        f"products, orders and uploaded files will be permanently deleted on {delete_on}. This cannot be undone."
    )
    kept = "We keep your account details and your store setup, so you can start again later."
    keep = "To keep it, just log in to your dashboard before then. That is all it takes."

    body_html = f"""\
<tr>
  <td style="padding:28px 36px 8px 36px;">
    <p style="margin:0 0 8px 0;font-size:14px;color:{INK};">{greeting}</p>
    <h1 style="margin:0 0 10px 0;font-size:22px;line-height:1.3;font-weight:400;color:{INK};">{heading}</h1>
    <p style="margin:0 0 16px 0;font-size:15px;line-height:1.55;color:{MUTED};">{what}</p>
    <p style="margin:0 0 24px 0;font-size:15px;line-height:1.55;color:{INK};">{keep}</p>
    {_btn(DASHBOARD, "Log in and keep my store")}
    <p style="margin:20px 0 0 0;font-size:13px;line-height:1.5;color:{MUTED};">{kept}</p>
    <p style="margin:20px 0 0 0;font-size:13px;line-height:1.5;color:{MUTED};">
      The Free plan is free as long as you're active.
    </p>
  </td>
</tr>
"""
    html_body = _shell(f"Log in before {delete_on} to keep your store", body_html)
    text_body = (
        f"{greeting_text}\n\n{what}\n\n{keep}\n\n{DASHBOARD}\n\n{kept}\n\n"
        "The Free plan is free as long as you're active.\n\n"
        "Softune — softunebd.com"
    )
    return subject, html_body, text_body


def unactivated_warning_email(
    recipient_name: str | None, *, number: int, delete_on: str
) -> tuple[str, str, str]:
    """One of the two warnings before a Free account that never added a product
    is deleted (app/unactivated.py). Says what to do, by when, and what is lost."""
    greeting = f"Hi {html.escape(recipient_name)}," if recipient_name else "Hi,"
    greeting_text = f"Hi {recipient_name}," if recipient_name else "Hi,"
    final = number == 2
    subject = (
        f"Last chance: add a product to keep your store ({delete_on})"
        if final
        else f"Add your first product to keep your store (by {delete_on})"
    )
    heading = "Your store will be deleted soon" if final else "Your store is waiting for its first product"
    what = (
        "You created a store but have not added a product yet. Stores that stay empty are removed to keep "
        f"the platform fast for everyone. Yours will be deleted on {delete_on}, together with its pages and "
        "uploaded files. This cannot be undone."
    )
    keep = "To keep it, log in and add your first product before then. It takes about a minute."
    kept = "We keep your name and email, so you can open a new store whenever you like."

    body_html = f"""\
<tr>
  <td style="padding:28px 36px 8px 36px;">
    <p style="margin:0 0 8px 0;font-size:14px;color:{INK};">{greeting}</p>
    <h1 style="margin:0 0 10px 0;font-size:22px;line-height:1.3;font-weight:400;color:{INK};">{heading}</h1>
    <p style="margin:0 0 16px 0;font-size:15px;line-height:1.55;color:{MUTED};">{what}</p>
    <p style="margin:0 0 24px 0;font-size:15px;line-height:1.55;color:{INK};">{keep}</p>
    {_btn(DASHBOARD, "Add my first product")}
    <p style="margin:20px 0 0 0;font-size:13px;line-height:1.5;color:{MUTED};">{kept}</p>
  </td>
</tr>
"""
    html_body = _shell(f"Add a product before {delete_on} to keep your store", body_html)
    text_body = f"{greeting_text}\n\n{what}\n\n{keep}\n\n{DASHBOARD}\n\n{kept}\n\nSoftune — softunebd.com"
    return subject, html_body, text_body


def inactivity_run_stopped_email(count: int, limit: int) -> tuple[str, str, str]:
    """Internal: the inactivity job wanted to delete too many accounts at once
    and deleted none."""
    subject = f"Inactivity deletion stopped: {count} accounts at once"
    text = (
        f"The inactivity job found {count} Free accounts due for deletion, more than the limit of {limit}.\n"
        "It deleted none of them. Check tenants.last_active_at and the worker logs before doing anything. "
        "Set INACTIVITY_DELETION=report on the server to see the list without any action."
    )
    return subject, f"<pre style=\"font-family:inherit;white-space:pre-wrap;\">{html.escape(text)}</pre>", text


def _format_money(cents: int, currency: str) -> str:
    symbol = "৳" if currency == "BDT" else ""
    amount = f"{cents / 100:,.2f}"
    return f"{symbol}{amount}" if symbol else f"{amount} {currency}"


def order_created_email(
    shop_name: str,
    order_number: str,
    items: list[dict],
    total_cents: int,
    currency: str,
    order_link: str,
    recipient_name: str | None = None,
    customer: dict | None = None,
    shop_domain: str | None = None,
) -> tuple[str, str, str]:
    """Sent to the tenant owner right after a customer places an order.
    `items` is [{name, quantity, unit_price_cents, total_cents, image_url,
    category, event_name, event_discount_percent}], image_url/category/
    event_name are None when the product was later deleted, has no
    category, or wasn't part of an event (OrderItem keeps a name_snapshot
    regardless — see CLAUDE.md rule 8 on immutable history: event_name and
    event_discount_percent come straight from OrderItem's own snapshot
    columns, so they keep showing correctly even after the event is later
    edited or deleted). `customer` is
    {name, phone, email, address} — any key can be missing/None, since a
    storefront's checkout form fields vary. `shop_domain` is the site's
    live host (e.g. "rivelle.softunebd.com") — with multiple sites per
    tenant possible, the owner needs to know AT A GLANCE which storefront
    this order is actually from, not just its display name."""
    greeting = f"Hi {html.escape(recipient_name)}," if recipient_name else "Hi,"
    greeting_text = f"Hi {recipient_name}," if recipient_name else "Hi,"
    shop_safe = html.escape(shop_name)
    order_safe = html.escape(order_number)
    subject = f"New order {order_number} — {shop_name}"
    customer = customer or {}

    def item_row(item: dict) -> str:
        img = item.get("image_url")
        thumb = (
            f'<img src="{img}" width="48" height="48" alt="" '
            f'style="display:block;width:48px;height:48px;border-radius:{RADIUS};'
            f'object-fit:cover;border:1px solid {LINE};" />'
            if img
            else f'<div style="width:48px;height:48px;border-radius:{RADIUS};background-color:{SOFT};border:1px solid {LINE};"></div>'
        )
        name_safe = html.escape(item["name"])
        category = item.get("category")
        category_line = (
            f'<p style="margin:2px 0 0 0;font-size:12px;color:{MUTED};">{html.escape(category)}</p>'
            if category
            else ""
        )
        event_name = item.get("event_name")
        event_line = (
            f'<p style="margin:2px 0 0 0;font-size:12px;color:{BRAND};">'
            f'{html.escape(event_name)} — {item["event_discount_percent"]}% off</p>'
            if event_name
            else ""
        )
        line_total = _format_money(item["total_cents"], currency)
        return (
            f'<tr>'
            f'<td width="48" style="padding:0 0 14px 0;">{thumb}</td>'
            f'<td valign="top" style="padding:0 0 14px 14px;">'
            f'<p style="margin:0;font-size:14px;color:{INK};">{name_safe}</p>'
            f'<p style="margin:2px 0 0 0;font-size:13px;color:{MUTED};">Qty {item["quantity"]}</p>'
            f'{category_line}'
            f'{event_line}'
            f'</td>'
            f'<td valign="top" align="right" style="padding:0 0 14px 14px;font-size:14px;color:{INK};white-space:nowrap;">{line_total}</td>'
            f'</tr>'
        )

    items_html = "".join(item_row(i) for i in items)
    items_text = "\n".join(
        f"- {i['name']} x{i['quantity']} — {_format_money(i['total_cents'], currency)}"
        + (f" [{i['category']}]" if i.get("category") else "")
        + (
            f" ({i['event_name']} -{i['event_discount_percent']}%)"
            if i.get("event_name")
            else ""
        )
        for i in items
    )
    total_display = _format_money(total_cents, currency)

    # Shop identity — which storefront, not just its display name, since a
    # tenant can run more than one site.
    shop_domain_line = (
        f'<p style="margin:2px 0 0 0;font-size:13px;color:{MUTED};">{html.escape(shop_domain)}</p>'
        if shop_domain
        else ""
    )

    # Customer block — every field optional, since checkout forms vary by
    # theme/payment method.
    customer_rows = []
    if customer.get("name"):
        customer_rows.append(("Name", customer["name"]))
    if customer.get("phone"):
        customer_rows.append(("Phone", customer["phone"]))
    if customer.get("email"):
        customer_rows.append(("Email", customer["email"]))
    if customer.get("address"):
        customer_rows.append(("Address", customer["address"]))
    customer_html = "".join(
        f'<tr><td style="padding:3px 0;font-size:12px;color:{MUTED};width:72px;vertical-align:top;">{html.escape(str(k))}</td>'
        f'<td style="padding:3px 0;font-size:13px;color:{INK};">{html.escape(str(v))}</td></tr>'
        for k, v in customer_rows
    )
    customer_text = "\n".join(f"{k}: {v}" for k, v in customer_rows)
    customer_block_html = (
        f"""\
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0"
           style="border:1px solid {LINE};border-radius:{RADIUS};margin:0 0 18px 0;">
      <tr><td style="padding:14px 18px;">
        <p style="margin:0 0 8px 0;font-size:12px;font-weight:400;color:{MUTED};text-transform:uppercase;letter-spacing:0.04em;">Customer</p>
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0">{customer_html}</table>
      </td></tr>
    </table>
"""
        if customer_rows
        else ""
    )

    body_html = f"""\
<tr>
  <td style="padding:28px 36px 8px 36px;">
    <p style="margin:0 0 8px 0;font-size:14px;color:{INK};">{greeting}</p>
    <h1 style="margin:0 0 4px 0;font-size:22px;line-height:1.3;font-weight:400;color:{INK};">New order on {shop_safe}</h1>
    {shop_domain_line}
    <p style="margin:14px 0 18px 0;font-size:15px;line-height:1.55;color:{MUTED};">
      Order {order_safe} just came in.
    </p>
    {customer_block_html}
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0"
           style="background-color:{SOFT};border-radius:{RADIUS};margin:0 0 22px 0;">
      <tr><td style="padding:16px 18px;">
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0">{items_html}</table>
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-top:1px solid {LINE};margin-top:6px;">
          <tr>
            <td style="padding:12px 0 0 0;font-size:14px;font-weight:400;color:{INK};">Total</td>
            <td align="right" style="padding:12px 0 0 0;font-size:14px;font-weight:400;color:{INK};">{total_display}</td>
          </tr>
        </table>
      </td></tr>
    </table>
    {_btn(order_link, "View order")}
  </td>
</tr>
"""
    html_body = _shell(f"New order {order_number} on {shop_name}", body_html)
    text_body = (
        f"{greeting_text}\n\n"
        f"New order on {shop_name}"
        + (f" ({shop_domain})" if shop_domain else "")
        + f": {order_number}\n\n"
        + (f"Customer:\n{customer_text}\n\n" if customer_text else "")
        + f"{items_text}\n\n"
        f"Total: {total_display}\n\n"
        f"View order: {order_link}\n\n"
        "Softune — softunebd.com"
    )
    return subject, html_body, text_body


def password_changed_email(recipient_name: str | None = None) -> tuple[str, str, str]:
    """Sent right after a password change completes — confirmation only,
    the change has already happened by the time this sends."""
    greeting = f"Hi {html.escape(recipient_name)}," if recipient_name else "Hi,"
    greeting_text = f"Hi {recipient_name}," if recipient_name else "Hi,"
    subject = "Your Softune password was changed"

    body_html = f"""\
<tr>
  <td style="padding:28px 36px 8px 36px;">
    <p style="margin:0 0 8px 0;font-size:14px;color:{INK};">{greeting}</p>
    <h1 style="margin:0 0 10px 0;font-size:22px;line-height:1.3;font-weight:400;color:{INK};">Password changed</h1>
    <p style="margin:0 0 8px 0;font-size:15px;line-height:1.55;color:{MUTED};">
      Your Softune password was just changed. You&apos;ve been signed out of every other device.
    </p>
    <p style="margin:0;font-size:13px;line-height:1.5;color:{MUTED};">
      Wasn&apos;t you? Contact <a href="mailto:{SUPPORT}" style="color:{BRAND};text-decoration:none;">{SUPPORT}</a> right away.
    </p>
  </td>
</tr>
"""
    html_body = _shell("Your Softune password was changed", body_html)
    text_body = (
        f"{greeting_text}\n\n"
        "Your Softune password was just changed. You've been signed out of every other device.\n\n"
        f"Wasn't you? Contact {SUPPORT} right away.\n\n"
        "Softune — softunebd.com"
    )
    return subject, html_body, text_body


def low_stock_email(
    product_name: str,
    current_stock: int,
    product_link: str,
    image_url: str | None = None,
    category: str | None = None,
) -> tuple[str, str, str]:
    """Sent once when a product's stock crosses down to the low-stock line."""
    subject = f"Low stock: {product_name}"
    name_safe = html.escape(product_name)
    category_line = (
        f'<p style="margin:2px 0 0 0;font-size:13px;color:{MUTED};">{html.escape(category)}</p>'
        if category
        else ""
    )
    thumb = (
        f'<img src="{image_url}" width="56" height="56" alt="" '
        f'style="display:block;width:56px;height:56px;border-radius:{RADIUS};'
        f'object-fit:cover;border:1px solid {LINE};" />'
        if image_url
        else f'<div style="width:56px;height:56px;border-radius:{RADIUS};background-color:{SOFT};border:1px solid {LINE};"></div>'
    )

    body_html = f"""\
<tr>
  <td style="padding:28px 36px 8px 36px;">
    <h1 style="margin:0 0 18px 0;font-size:22px;line-height:1.3;font-weight:400;color:{INK};">Running low</h1>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0"
           style="background-color:{SOFT};border-radius:{RADIUS};margin:0 0 22px 0;">
      <tr><td style="padding:16px 18px;">
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
          <tr>
            <td width="56" style="padding:0;">{thumb}</td>
            <td valign="top" style="padding:0 0 0 14px;">
              <p style="margin:0;font-size:15px;color:{INK};">{name_safe}</p>
              {category_line}
              <p style="margin:6px 0 0 0;font-size:13px;color:{MUTED};">{current_stock} left in stock</p>
            </td>
          </tr>
        </table>
      </td></tr>
    </table>
    {_btn(product_link, "Update stock")}
  </td>
</tr>
"""
    html_body = _shell(f"{product_name} is running low on stock", body_html)
    text_body = (
        f"{product_name}"
        + (f" ({category})" if category else "")
        + f" is down to {current_stock} in stock.\n\n"
        f"Update stock: {product_link}\n\n"
        "Softune — softunebd.com"
    )
    return subject, html_body, text_body


def invoice_email(
    tenant_name: str,
    invoice_number: str,
    plan_name: str,
    amount_cents: int,
    currency: str,
    period_label: str,
    issued_at: str,
) -> tuple[str, str, str]:
    """Sent when a new invoice is issued (trial start, or a manual plan
    change). Renders the actual invoice — line item, period, total — right
    in the email body (receipt-style, like Stripe/Anthropic's own invoice
    emails) instead of pointing at a link; the PDF is attached separately
    by the caller via send_email's `attachment` argument, so this template
    carries no download/view button at all."""
    subject = f"Invoice {invoice_number} — Softune"
    name_safe = html.escape(tenant_name)
    number_safe = html.escape(invoice_number)
    plan_safe = html.escape(plan_name)
    period_safe = html.escape(period_label)
    issued_safe = html.escape(issued_at)
    amount_display = _format_money(amount_cents, currency)

    body_html = f"""\
<tr>
  <td style="padding:28px 36px 4px 36px;">
    <p style="margin:0 0 6px 0;font-size:12px;letter-spacing:0.04em;text-transform:uppercase;color:{MUTED};">Invoice {number_safe}</p>
    <h1 style="margin:0 0 4px 0;font-size:32px;line-height:1.2;font-weight:600;color:{INK};">{amount_display}</h1>
    <p style="margin:0 0 26px 0;font-size:14px;color:{MUTED};">Issued {issued_safe} to {name_safe}</p>
  </td>
</tr>
<tr>
  <td style="padding:0 36px;">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;">
      <tr>
        <td style="padding:12px 0;border-bottom:1px solid {LINE};font-size:11px;letter-spacing:0.04em;text-transform:uppercase;color:{MUTED};">Description</td>
        <td style="padding:12px 0;border-bottom:1px solid {LINE};font-size:11px;letter-spacing:0.04em;text-transform:uppercase;color:{MUTED};">Period</td>
        <td style="padding:12px 0;border-bottom:1px solid {LINE};font-size:11px;letter-spacing:0.04em;text-transform:uppercase;color:{MUTED};text-align:right;">Amount</td>
      </tr>
      <tr>
        <td style="padding:14px 0;border-bottom:1px solid {LINE};font-size:14px;color:{INK};">Softune — {plan_safe} plan</td>
        <td style="padding:14px 0;border-bottom:1px solid {LINE};font-size:14px;color:{MUTED};">{period_safe}</td>
        <td style="padding:14px 0;border-bottom:1px solid {LINE};font-size:14px;color:{INK};text-align:right;">{amount_display}</td>
      </tr>
      <tr>
        <td style="padding:14px 0;font-size:14px;font-weight:600;color:{INK};" colspan="2">Total</td>
        <td style="padding:14px 0;font-size:14px;font-weight:600;color:{INK};text-align:right;">{amount_display}</td>
      </tr>
    </table>
  </td>
</tr>
<tr>
  <td style="padding:22px 36px 28px 36px;">
    <p style="margin:0;font-size:13px;line-height:1.6;color:{MUTED};">
      The full invoice is attached to this email as a PDF. Questions? support@softunebd.com
    </p>
  </td>
</tr>
"""
    html_body = _shell(f"Invoice {invoice_number} — {amount_display}", body_html)
    text_body = (
        f"Invoice {invoice_number}\n"
        f"Issued {issued_at} to {tenant_name}\n\n"
        f"Softune — {plan_name} plan ({period_label}): {amount_display}\n"
        f"Total: {amount_display}\n\n"
        "The full invoice is attached to this email as a PDF.\n\n"
        "Softune — softunebd.com"
    )
    return subject, html_body, text_body


def demo_followup_email() -> tuple[str, str, str]:
    """One-click send from the superadmin demo-requests list. Pitch is
    'you've seen the demo — open your own free store', not the welcome intro."""
    subject = "Build your own store — free to start, no card"
    signup = f"{SITE}/signup"
    bullets = [
        "Your shop name, theme, and products",
        "Cash on Delivery, manual bKash and Nagad, and Softune Pay",
        "Free plan, no credit card",
    ]
    bullets_html = "".join(
        f'<tr>'
        f'<td valign="top" width="18" style="padding:0 0 8px 0;font-size:14px;color:{MUTED};">•</td>'
        f'<td valign="top" style="padding:0 0 8px 0;font-size:15px;line-height:1.5;color:{INK};">{item}</td>'
        f'</tr>'
        for item in bullets
    )
    bullets_text = "\n".join(f"• {item}" for item in bullets)

    body_html = f"""\
<tr>
  <td style="padding:28px 36px 8px 36px;">
    <p style="margin:0 0 8px 0;font-size:14px;font-weight:400;color:{BRAND};">You tried the demo</p>
    <h1 style="margin:0 0 12px 0;font-size:22px;line-height:1.3;font-weight:400;color:{INK};">Now make it yours</h1>
    <p style="margin:0 0 18px 0;font-size:15px;line-height:1.55;color:{MUTED};">
      The demo is a shared, read-only shop. A free store is yours.
    </p>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin:0 0 22px 0;">{bullets_html}</table>
    {_btn(signup, "Create your free store")}
    <p style="margin:20px 0 0 0;font-size:13px;line-height:1.5;color:{MUTED};">
      About five minutes. Pick a theme, add your shop name, and you&apos;re in.
    </p>
  </td>
</tr>
"""
    html_body = _shell("Open your free store — no card required", body_html)
    text_body = (
        "You tried the demo. Now make it yours.\n\n"
        "The demo is a shared, read-only shop. A free store is yours.\n\n"
        f"{bullets_text}\n\n"
        f"Create your free store: {signup}\n\n"
        "About five minutes. Pick a theme, add your shop name, and you're in.\n\n"
        "Softune — softunebd.com"
    )
    return subject, html_body, text_body


def campaign_email(
    *,
    headline: str,
    paragraphs: list[str],
    cta_label: str | None,
    cta_url: str | None,
    escape,
) -> tuple[str, str]:
    """Body for an operator-written marketing campaign (superadmin "Email
    campaigns"). Returns (html_body, text_body); the subject is chosen by the
    caller. Everything the operator typed goes through `escape`, so a stray
    "<" can never become markup. Marketing mail always carries a plain way to
    opt out, since it goes to people who didn't ask for this particular email."""
    paras_html = "".join(
        f'<p style="margin:0 0 16px 0;font-size:15px;line-height:1.6;color:{INK};">'
        f'{escape(p).replace(chr(10), "<br />")}</p>'
        for p in paragraphs
    )
    headline_html = (
        f'<h1 style="margin:0 0 14px 0;font-size:22px;line-height:1.3;font-weight:400;color:{INK};">'
        f"{escape(headline)}</h1>"
        if headline
        else ""
    )
    cta_html = (
        f'<p style="margin:6px 0 0 0;">{_btn(escape(cta_url, quote=True), escape(cta_label))}</p>'
        if cta_url and cta_label
        else ""
    )
    body_html = f"""\
<tr>
  <td style="padding:28px 36px 8px 36px;">
    {headline_html}
    {paras_html}
    {cta_html}
    <p style="margin:24px 0 0 0;font-size:12px;line-height:1.6;color:{MUTED};">
      You are getting this because you have a Softune account. Reply to this email with
      &quot;unsubscribe&quot; and we will stop sending you updates.
    </p>
  </td>
</tr>
"""
    preheader = escape(paragraphs[0][:90]) if paragraphs else escape(headline)
    html_body = _shell(preheader, body_html)
    text_parts = [headline] if headline else []
    text_parts.extend(paragraphs)
    if cta_url and cta_label:
        text_parts.append(f"{cta_label}: {cta_url}")
    text_parts.append(
        'You are getting this because you have a Softune account. Reply with "unsubscribe" to stop updates.'
    )
    return html_body, "\n\n".join(text_parts)
