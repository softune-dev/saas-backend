"""Maintenance switches: the public read the dashboard polls, and the
superadmin controls. Logic and the reasoning live in app/maintenance.py."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, status
from pydantic import BaseModel, Field
from fastapi import Depends
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit, maintenance
from app.db import get_db
from app.models import PlatformStatus
from app.security import SuperAdminUser

DB = Annotated[AsyncSession, Depends(get_db)]

public_router = APIRouter(prefix="/platform", tags=["platform"])
admin_router = APIRouter(prefix="/superadmin/maintenance", tags=["superadmin-maintenance"])


@public_router.get("/status")
async def public_status(db: DB) -> dict:
    """No login: the dashboard asks this before it even knows who you are.
    Only what a visitor may see: on/off, the message and the expected time."""
    return await maintenance.read_all(db)


class MaintenanceUpdate(BaseModel):
    enabled: bool
    message_en: str = Field(default="", max_length=400)
    message_bn: str = Field(default="", max_length=400)
    back_at: datetime | None = None


@admin_router.get("")
async def read(_: SuperAdminUser, db: DB) -> dict:
    return await maintenance.read_all(db)


@admin_router.put("/{key}")
async def save(
    key: Annotated[str, Path(pattern="^(dashboard|ai)$")],
    payload: MaintenanceUpdate,
    admin: SuperAdminUser,
    db: DB,
) -> dict:
    result = await db.execute(
        update(PlatformStatus)
        .where(PlatformStatus.key == key)
        .values(
            enabled=payload.enabled,
            message_en=payload.message_en.strip(),
            message_bn=payload.message_bn.strip(),
            back_at=payload.back_at,
            updated_by=admin.user_id,
        )
    )
    if result.rowcount == 0:
        # The seeded row is missing: migration 093 has not been run.
        raise HTTPException(status.HTTP_409_CONFLICT, "Run migration 093 first.")
    await db.commit()
    await maintenance.forget()
    await audit.record(
        admin, "maintenance.on" if payload.enabled else "maintenance.off", "platform", key,
        target_label=f"{key} maintenance", details={"back_at": payload.back_at.isoformat() if payload.back_at else None},
    )
    return (await maintenance.read_all(db))
