"""Plans, buying, and what Polar tells us about payments. Credits are added only from a
signed webhook, never because a browser came back from the checkout."""

from __future__ import annotations

import ipaddress
import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.billing import credits, plans, polar
from app.billing import db as billing_db
from app.billing.schemas import ActionPrice, BillingOut, ChargeOut, CreditLotOut, OfferOut
from app.core.errors import AppError
from app.core.settings import settings
from app.db import users as users_db
from app.models.billing import Subscription

logger = logging.getLogger(__name__)

_RECENT = 20
# Polar never charges these again. Anything else, a paused one too, still could.
_ENDED = frozenset({"canceled", "incomplete_expired"})
_ALREADY_PRO = AppError(
    "already_pro", "You already have Pro. Change or cancel it in Settings.", status_code=409
)
_NO_SUBSCRIPTION = AppError(
    "no_subscription", "There is no subscription to manage yet.", status_code=404
)


async def overview(db: AsyncSession, *, user_id: UUID) -> BillingOut:
    if not settings.billing_enabled:
        return BillingOut(enabled=False)
    now = datetime.now(UTC)
    month = credits.month_start(now)
    subscription = await billing_db.get_subscription(db, user_id=user_id)
    pro = credits.is_pro(subscription)
    lots = await billing_db.live_lots(db, user_id=user_id, now=now)
    used = await billing_db.free_used(db, user_id=user_id, since=month)
    return BillingOut(
        enabled=True,
        pro=pro,
        payment_failed=pro and subscription.status == "past_due",
        cancels_at_period_end=pro and subscription.cancel_at_period_end,
        period_ends_at=subscription.current_period_end if pro else None,
        balance=credits.balance(lots),
        automatic_work_paused=credits.automatic_work_paused(pro=pro, balance=credits.balance(lots)),
        free_resets_at=credits.month_start(month + timedelta(days=32)),
        pack_valid_days=settings.pack_valid_days,
        lots=[CreditLotOut.model_validate(lot) for lot in lots if lot.remaining > 0],
        actions=[
            ActionPrice(
                action=action,
                credits=plans.cost(action),
                free_limit=0 if pro else plans.free_runs(action),
                free_used=min(used.get(action, 0), plans.free_runs(action)),
                needs_pro=credits.needs_pro(action) and not pro,
            )
            for action in plans.ACTIONS
        ],
        offers=[
            OfferOut(item=o.item, price_cents=o.price_cents, credits=o.credits)
            for o in plans.offers().values()
        ],
        recent=[
            ChargeOut.model_validate(c)
            for c in await billing_db.recent_charges(db, user_id=user_id, limit=_RECENT)
        ],
    )


async def start_checkout(db: AsyncSession, *, user_id: UUID, item: plans.Item, ip: str) -> str:
    offer = plans.offers()[item]
    if not settings.billing_enabled or not offer.product_id:
        raise polar.UNAVAILABLE
    if item == "pro" and credits.is_pro(await billing_db.get_subscription(db, user_id=user_id)):
        raise _ALREADY_PRO
    user = await users_db.get_user_by_id(db, user_id=user_id)
    if user is None:
        raise AppError("user_not_found", "User not found", status_code=404)
    back = f"{settings.app_url.rstrip('/')}/settings"
    body: dict[str, Any] = {
        "products": [offer.product_id],
        "prices": {
            offer.product_id: [
                {
                    "amount_type": "fixed",
                    "price_amount": offer.price_cents,
                    "price_currency": "usd",
                }
            ]
        },
        "external_customer_id": str(user_id),
        "customer_email": user.email,
        # Polar copies this to the order and the subscription. It decides who gets the credits:
        # a customer Polar already knew by email keeps their old external id.
        "metadata": {"user_id": str(user_id), "item": item, "credits": offer.credits},
        "success_url": f"{back}?paid={item}#billing",
        "return_url": f"{back}#billing",
    }
    if _is_public(ip):
        body["customer_ip_address"] = ip
    return await polar.create_checkout(body)


def _is_public(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip).is_global
    except ValueError:
        return False


async def open_portal(db: AsyncSession, *, user_id: UUID) -> str:
    subscription = await billing_db.get_subscription(db, user_id=user_id)
    if subscription is None:
        raise _NO_SUBSCRIPTION
    return await polar.create_portal_session(subscription.polar_customer_id)


async def end_subscription(db: AsyncSession, *, user_id: UUID) -> None:
    """Stops future payments for an account that is being deleted."""
    subscription = await billing_db.get_subscription(db, user_id=user_id)
    if subscription is not None and subscription.status not in _ENDED:
        await polar.revoke_subscription(subscription.polar_id)


async def handle_event(db: AsyncSession, event: dict[str, Any]) -> None:
    """Safe to run twice and in any order. An event about nobody here is logged and
    accepted: refusing it would make Polar retry, and then switch the endpoint off."""
    kind, data = str(event.get("type", "")), event.get("data")
    if not isinstance(data, dict):
        return
    is_order = kind in ("order.paid", "order.refunded")
    if not is_order and not kind.startswith("subscription."):
        return
    user_id = _owner(data)
    if user_id is None or await users_db.get_user_by_id(db, user_id=user_id) is None:
        logger.warning(
            "polar event for no known user",
            extra={"extra_fields": {"type": kind, "polar_id": str(data.get("id"))}},
        )
        return
    await billing_db.lock_user(db, user_id=user_id)
    if is_order:
        await _apply_order(db, user_id=user_id, order=data)
    else:
        await _apply_subscription(
            db, user_id=user_id, data=data, event_at=_time(event.get("timestamp"))
        )
    await db.commit()


def _metadata(data: dict[str, Any]) -> dict[str, Any]:
    """A renewal's order may only carry it on its subscription."""
    subscription = data.get("subscription") or {}
    return {**(subscription.get("metadata") or {}), **(data.get("metadata") or {})}


def _owner(data: dict[str, Any]) -> UUID | None:
    try:
        return UUID(str(_metadata(data).get("user_id")))
    except ValueError:
        return None


def _time(value: Any) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return datetime.now(UTC)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


async def _apply_order(db: AsyncSession, *, user_id: UUID, order: dict[str, Any]) -> None:
    """Adds the order's credits once, then takes back the refunded share. Both come from the
    order itself, so a refund that arrives before its payment still ends up right."""
    order_id = str(order["id"])
    if order.get("billing_reason") not in ("purchase", "subscription_create", "subscription_cycle"):
        return
    if not order.get("paid"):
        return
    if order.get("subscription_id"):
        source, amount = "pro", settings.pro_monthly_credits
        expires_at = await _paid_until(db, user_id=user_id, order=order)
    else:
        # What was on offer when they bought it, not what the pack holds today.
        source, amount = "pack", int(_metadata(order).get("credits") or 0)
        expires_at = datetime.now(UTC) + timedelta(days=settings.pack_valid_days)
    if amount > 0:
        await billing_db.add_lot(
            db,
            user_id=user_id,
            source=source,
            order_id=order_id,
            credits=amount,
            expires_at=expires_at,
        )
    lot = await billing_db.lot_for_order(db, user_id=user_id, order_id=order_id)
    if lot is None:
        return
    net, back = int(order.get("net_amount") or 0), int(order.get("refunded_amount") or 0)
    share = lot.granted * back // net if net > 0 else 0
    if order.get("status") == "refunded":
        share = lot.granted
    # An older copy of the order can arrive late, so this only ever goes up.
    refunded = max(lot.refunded, min(share, lot.granted))
    lot.remaining -= refunded - lot.refunded
    lot.refunded = refunded


async def _paid_until(db: AsyncSession, *, user_id: UUID, order: dict[str, Any]) -> datetime:
    """The end of the period a Pro order paid for. Its copy of the subscription, or ours, can
    still show the period before, and credits must never be added already expired."""
    now = datetime.now(UTC)
    ends = (order.get("subscription") or {}).get("current_period_end")
    dates = [_time(ends)] if ends else []
    known = await billing_db.get_subscription(db, user_id=user_id)
    if known and known.polar_id == str(order["subscription_id"]) and known.current_period_end:
        dates.append(known.current_period_end)
    latest = max(dates, default=now)
    return latest if latest > now else now + timedelta(days=31)


async def _apply_subscription(
    db: AsyncSession, *, user_id: UUID, data: dict[str, Any], event_at: datetime
) -> None:
    new = Subscription(
        user_id=user_id,
        polar_id=str(data["id"]),
        polar_customer_id=str(data["customer_id"]),
        status=str(data["status"]),
        current_period_end=(
            _time(data["current_period_end"]) if data.get("current_period_end") else None
        ),
        cancel_at_period_end=bool(data.get("cancel_at_period_end")),
        event_at=event_at,
    )
    known = await billing_db.get_subscription(db, user_id=user_id)
    if known is not None:
        if known.polar_id == new.polar_id and known.event_at > event_at:
            return
        # An old subscription ending must not end the one that replaced it.
        if known.polar_id != new.polar_id and credits.is_pro(known) and not credits.is_pro(new):
            return
    await db.merge(new)
