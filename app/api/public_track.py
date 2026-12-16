"""Storefront "Track order": a shopper types an order number or the phone they
ordered with and sees where the order stands. Nothing else.

Split out of public.py (which is already far past the file-size limit).

WHAT IT RETURNS, AND WHY IT IS SAFE TO BE UNAUTHENTICATED: only the order
number, a status label key and the order date. No name, address, items or
totals. A phone number is guessable, so a phone lookup that leaked more than
"your order ORD-1042 is on its way" would be a privacy bug. The lookup is also
rate-limited per IP, and a miss is the same 404-style empty answer whether the
number never existed or belongs to another store, so it can't be used to probe.
"""

import re
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession

from app import crud
from app.api.public import _find_published_site
from app.db import get_db
from app.models import Order
from app.ratelimit import rate_limit

DB = Annotated[AsyncSession, Depends(get_db)]

router = APIRouter(prefix="/public", tags=["public"])

# How far back a phone lookup looks. An order from last year is not what the
# person is tracking, and a short window keeps the answer small.
_PHONE_WINDOW_DAYS = 120
_MAX_RESULTS = 5


class TrackIn(BaseModel):
    query: Annotated[str, Field(min_length=3, max_length=40)]


class TrackedOrder(BaseModel):
    order_number: str
    # One of: placed, confirmed, shipped, delivered, cancelled, refunded.
    # The storefront turns this into its own wording.
    stage: str
    placed_at: datetime


class TrackOut(BaseModel):
    orders: list[TrackedOrder]


def _stage(order: Order) -> str:
    """Collapse the order status and the courier's delivery status into the
    handful of stages a shopper understands. Delivery status (set by the
    courier webhook) wins once present, since it is newer than `status`."""
    if order.status == "cancelled":
        return "cancelled"
    if order.status == "refunded":
        return "refunded"
    delivery = order.delivery_status or ""
    if delivery == "delivered":
        return "delivered"
    if delivery == "cancelled":
        return "cancelled"
    if order.status == "fulfilled" or order.courier_consignment_id:
        return "shipped"
    if order.status == "paid":
        return "confirmed"
    return "placed"


@router.post(
    "/site/{host}/orders/track",
    response_model=TrackOut,
    dependencies=[Depends(rate_limit("order-track", limit=12, window_seconds=300))],
)
async def track_order(host: str, payload: TrackIn, db: DB) -> TrackOut:
    site = await _find_published_site(host, db)
    query = payload.query.strip()
    phone = crud.normalize_phone(query)
    looks_like_phone = len(phone) >= 10 and not re.search(r"[A-Za-z]", query)

    # Tenant-scoped like every other tenant-owned read (CLAUDE.md rule 1),
    # then narrowed to this one site.
    filters = [Order.site_id == site.id]
    if looks_like_phone:
        filters.append(Order.created_at >= datetime.now(UTC) - timedelta(days=_PHONE_WINDOW_DAYS))
        # The phone lives in free-form checkout JSON under a few keys (see
        # crud.extract_customer_phone). Compare only the trailing 10 digits so
        # +8801..., 01... and spaced variants all match.
        digits = lambda key: func.right(  # noqa: E731
            func.regexp_replace(Order.customer[key].astext, r"\D", "", "g"), 10
        )
        filters.append(
            (digits("phone") == phone)
            | (digits("phone_number") == phone)
            | (digits("mobile") == phone)
            | (digits("contact") == phone)
        )
    else:
        # "ord-1042", "ORD 1042" or just "1042" all mean ORD-1042.
        number = re.sub(r"\D", "", query)
        if not number:
            return TrackOut(orders=[])
        filters.append(Order.order_number == f"ORD-{number}")

    rows, _ = await crud.list_scoped(
        db,
        Order,
        site.tenant_id,
        filters=filters,
        order_by=Order.created_at.desc(),
        limit=_MAX_RESULTS,
    )
    return TrackOut(
        orders=[
            TrackedOrder(order_number=o.order_number, stage=_stage(o), placed_at=o.created_at)
            for o in rows
        ]
    )
