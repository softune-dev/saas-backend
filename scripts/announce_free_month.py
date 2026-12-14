"""Tell existing Free stores that Free now lasts one month.

Run once, on launch day, after migrations/096_free_month.sql:

    python -m scripts.announce_free_month          # lists who would get it
    python -m scripts.announce_free_month --send   # sends the emails

Running --send twice emails everyone twice.
"""

import asyncio
import sys
from datetime import UTC, datetime

from sqlalchemy import select

from app import free_month, free_month_mail, mailer
from app.db import SessionLocal
from app.models import Tenant, User


async def main(send: bool) -> None:
    async with SessionLocal() as db:
        rows = (
            await db.execute(
                select(User.email, User.full_name, Tenant.free_ends_at)
                .join(Tenant, Tenant.id == User.tenant_id)
                .where(
                    Tenant.plan == "free",
                    Tenant.status == "active",
                    Tenant.free_ends_at > datetime.now(UTC),
                    User.role == "owner",
                    User.is_superadmin.is_(False),
                )
                .order_by(Tenant.free_ends_at)
            )
        ).all()

    sent = 0
    for email, name, ends in rows:
        if not send:
            print(f"would email {email} (free until {ends:%d %b %Y})")
            continue
        subject, html_body, text_body = free_month_mail.launch_email(
            name,
            locks_on=f"{ends:%d %b %Y}",
            delete_on=f"{free_month.delete_on(ends, False):%d %b %Y}",
        )
        if await mailer.send_email(email, subject, html_body, text_body):
            sent += 1
        else:
            print(f"NOT sent: {email}")
    print(f"sent {sent} of {len(rows)}" if send else f"{len(rows)} store(s). Add --send to email them.")


if __name__ == "__main__":
    asyncio.run(main("--send" in sys.argv[1:]))
