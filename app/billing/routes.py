"""/api/billing: the person's plan and credits, buying, and Polar's webhook. HTTP only."""

from __future__ import annotations

import json
from uuid import UUID

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing import polar, service
from app.billing.schemas import BillingOut, CheckoutIn, RedirectOut
from app.core.auth import require_user_id
from app.core.errors import AppError
from app.core.rate_limit import client_ip, limit_by_user
from app.core.rate_limit_policies import CHECKOUT_PER_USER
from app.db.session import get_db

router = APIRouter(prefix="/api/billing", tags=["billing"])


@router.get("", response_model=BillingOut)
async def get_billing(
    user_id: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> BillingOut:
    return await service.overview(db, user_id=user_id)


@router.post(
    "/checkout",
    response_model=RedirectOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(limit_by_user(CHECKOUT_PER_USER))],
)
async def start_checkout(
    body: CheckoutIn,
    request: Request,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> RedirectOut:
    url = await service.start_checkout(db, user_id=user_id, item=body.item, ip=client_ip(request))
    return RedirectOut(url=url)


@router.post(
    "/portal",
    response_model=RedirectOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(limit_by_user(CHECKOUT_PER_USER))],
)
async def open_portal(
    user_id: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> RedirectOut:
    """Polar's own page to cancel, change the card and see invoices."""
    return RedirectOut(url=await service.open_portal(db, user_id=user_id))


@router.post("/webhook", status_code=status.HTTP_202_ACCEPTED, include_in_schema=False)
async def polar_webhook(request: Request, db: AsyncSession = Depends(get_db)) -> None:
    """Called by Polar, so there is no user token: the signature is the check."""
    body = await request.body()
    if not polar.is_signed(body, request.headers):
        raise AppError("invalid_signature", "The signature is not valid", status_code=403)
    await service.handle_event(db, json.loads(body))
