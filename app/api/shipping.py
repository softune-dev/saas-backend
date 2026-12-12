"""Store-wide delivery charges.

Delivery charges live on each product (checkout reads them there), while the
locations and prices are saved once on the site. This copies the saved
locations onto every product, so a merchant with a catalogue doesn't have to
open each one - and so a changed price actually reaches checkout.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app import cache, crud
from app.db import get_db
from app.models import Product, Site
from app.security import CurrentUser

router = APIRouter(tags=["commerce"])
DB = Annotated[AsyncSession, Depends(get_db)]


@router.post("/sites/{site_id}/shipping/apply-to-products")
async def apply_delivery_to_products(site_id: uuid.UUID, user: CurrentUser, db: DB) -> dict[str, int]:
    site = await crud.get_scoped(db, Site, user.tenant_id, site_id)
    # Read from the saved settings, never the request: the charges a shopper
    # pays must be exactly what the Shipping page shows.
    charges = [
        {"name": loc["name"], "charge_cents": int(loc.get("charge_cents") or 0)}
        for loc in (site.shipping or {}).get("locations", [])
        if str(loc.get("name") or "").strip()
    ]
    if not charges:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Save at least one delivery location first.")

    result = await db.execute(
        update(Product)
        .where(Product.tenant_id == user.tenant_id, Product.site_id == site.id)
        .values(free_delivery=False, delivery_charges=charges)
    )
    await db.commit()
    await cache.invalidate_site(site.subdomain, site.custom_domain)
    await cache.invalidate_dashboard(str(site.id))
    return {"updated": result.rowcount}
