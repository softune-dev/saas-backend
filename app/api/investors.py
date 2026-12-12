"""Investor messages: the public form on the landing site and the platform
admin's list of them. It only collects a request to talk - no offer is made."""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, EmailStr, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit, captcha, mailer, queue
from app.config import settings
from app.db import get_db
from app.models import InvestorInquiry
from app.ratelimit import _client_ip, rate_limit
from app.security import SuperAdminUser

DB = Annotated[AsyncSession, Depends(get_db)]
Status = Literal["new", "contacted", "closed"]

public_router = APIRouter(prefix="/public", tags=["investors"])
admin_router = APIRouter(prefix="/superadmin/investors", tags=["superadmin-investors"])


class InvestorInquiryIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(min_length=2, max_length=80)
    email: EmailStr
    phone: str | None = Field(default=None, max_length=32)
    organization: str | None = Field(default=None, max_length=120)
    message: str = Field(min_length=10, max_length=1500)
    recaptcha_token: str = ""
    recaptcha_v2_token: str = ""


class InvestorInquiryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    email: str
    phone: str | None
    organization: str | None
    message: str
    status: str
    created_at: datetime


class InvestorPage(BaseModel):
    items: list[InvestorInquiryOut]
    total: int
    limit: int
    offset: int


class InvestorStatusUpdate(BaseModel):
    status: Status


@public_router.post(
    "/investor-inquiries",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(rate_limit("investor-inquiry", limit=5, window_seconds=600))],
)
async def send(payload: InvestorInquiryIn, request: Request, db: DB) -> None:
    await captcha.enforce(
        payload.recaptcha_token, "investor_inquiry", _client_ip(request), payload.recaptcha_v2_token
    )
    db.add(InvestorInquiry(**payload.model_dump(exclude={"recaptcha_token", "recaptcha_v2_token"})))
    await db.commit()
    # The row is already saved, so a queue failure loses only the notice.
    subject, html_body, text_body = mailer.contact_email(
        f"Investor: {payload.name}",
        payload.email,
        payload.phone,
        f"{payload.organization or '-'}\n\n{payload.message}",
    )
    await queue.publish(
        queue.JOB_SEND_EMAIL,
        {"to": settings.smtp_from_email, "subject": subject, "html_body": html_body, "text_body": text_body},
    )


@admin_router.get("", response_model=InvestorPage)
async def list_inquiries(
    _: SuperAdminUser,
    db: DB,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict:
    total = await db.scalar(select(func.count()).select_from(InvestorInquiry))
    rows = await db.scalars(
        select(InvestorInquiry).order_by(InvestorInquiry.created_at.desc()).limit(limit).offset(offset)
    )
    return {"items": list(rows), "total": total or 0, "limit": limit, "offset": offset}


@admin_router.patch("/{inquiry_id}", response_model=InvestorInquiryOut)
async def set_status(
    inquiry_id: uuid.UUID, payload: InvestorStatusUpdate, admin: SuperAdminUser, db: DB
) -> InvestorInquiry:
    row = await db.get(InvestorInquiry, inquiry_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    row.status = payload.status
    await db.commit()
    await db.refresh(row)
    await audit.record(
        admin, f"investor.{payload.status}", "investor_inquiry", str(row.id), target_label=row.name
    )
    return row
