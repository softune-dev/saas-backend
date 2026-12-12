"""Dropship supplier applications: the public form on the landing site and the
platform admin's list of them."""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit, captcha, mailer, queue
from app.config import settings
from app.db import get_db
from app.models import SupplierApplication
from app.ratelimit import _client_ip, rate_limit
from app.security import SuperAdminUser

DB = Annotated[AsyncSession, Depends(get_db)]
Status = Literal["new", "contacted", "approved", "rejected"]

public_router = APIRouter(prefix="/public", tags=["suppliers"])
admin_router = APIRouter(prefix="/superadmin/suppliers", tags=["superadmin-suppliers"])


class SupplierApplicationIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    business_name: str = Field(min_length=2, max_length=120)
    contact_name: str = Field(min_length=2, max_length=80)
    phone: str = Field(max_length=20)
    email: EmailStr | None = None
    district: str = Field(min_length=2, max_length=60)
    category: str = Field(min_length=2, max_length=80)
    message: str = Field(default="", max_length=1000)
    recaptcha_token: str = ""
    recaptcha_v2_token: str = ""

    @field_validator("phone")
    @classmethod
    def _bd_mobile(cls, v: str) -> str:
        # A lead we can't call is no lead, so require a real mobile number.
        digits = "".join(c for c in v if c.isdigit()).removeprefix("88")
        if len(digits) != 11 or not digits.startswith("01"):
            raise ValueError("Enter a Bangladeshi mobile number, like 01XXXXXXXXX")
        return digits


class SupplierApplicationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    business_name: str
    contact_name: str
    phone: str
    email: str | None
    district: str
    category: str
    message: str
    status: str
    created_at: datetime


class SupplierPage(BaseModel):
    items: list[SupplierApplicationOut]
    total: int
    limit: int
    offset: int


class SupplierStatusUpdate(BaseModel):
    status: Status


@public_router.post(
    "/supplier-applications",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(rate_limit("supplier-apply", limit=5, window_seconds=600))],
)
async def apply(payload: SupplierApplicationIn, request: Request, db: DB) -> None:
    await captcha.enforce(
        payload.recaptcha_token, "supplier_apply", _client_ip(request), payload.recaptcha_v2_token
    )
    db.add(SupplierApplication(**payload.model_dump(exclude={"recaptcha_token", "recaptcha_v2_token"})))
    await db.commit()
    # Tell the team, the same way the landing contact form does. The row is
    # already saved, so a queue failure loses only the notice.
    subject, html_body, text_body = mailer.contact_email(
        f"Supplier: {payload.business_name} ({payload.contact_name})",
        payload.email or settings.smtp_from_email,
        payload.phone,
        f"{payload.category} - {payload.district}\n\n{payload.message}",
    )
    await queue.publish(
        queue.JOB_SEND_EMAIL,
        {"to": settings.smtp_from_email, "subject": subject, "html_body": html_body, "text_body": text_body},
    )


@admin_router.get("", response_model=SupplierPage)
async def list_applications(
    _: SuperAdminUser,
    db: DB,
    status_filter: Annotated[Status | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict:
    where = [SupplierApplication.status == status_filter] if status_filter else []
    total = await db.scalar(select(func.count()).select_from(SupplierApplication).where(*where))
    rows = await db.scalars(
        select(SupplierApplication)
        .where(*where)
        .order_by(SupplierApplication.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    return {"items": list(rows), "total": total or 0, "limit": limit, "offset": offset}


@admin_router.patch("/{application_id}", response_model=SupplierApplicationOut)
async def set_status(
    application_id: uuid.UUID, payload: SupplierStatusUpdate, admin: SuperAdminUser, db: DB
) -> SupplierApplication:
    row = await db.get(SupplierApplication, application_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    row.status = payload.status
    await db.commit()
    await db.refresh(row)
    await audit.record(
        admin, f"supplier.{payload.status}", "supplier_application", str(row.id),
        target_label=row.business_name,
    )
    return row
