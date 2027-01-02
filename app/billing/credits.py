"""Paying for an action: a free use this month if one is left, otherwise credits, the ones
that expire soonest first. A run that fails gives back what it took.

With billing off every function here does nothing."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Collection
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.billing import db as billing_db
from app.billing import plans
from app.core.errors import AppError
from app.core.settings import settings
from app.db.session import async_session_factory
from app.models.billing import CreditCharge, CreditLot, Subscription

logger = logging.getLogger(__name__)

# Polar keeps retrying a failed card while a subscription is past due, then ends it.
_LIVE = frozenset({"active", "trialing", "past_due"})
# Longer than any run can wait or work before the stale sweep fails it.
_RETURN_WITHIN = timedelta(days=7)
_SWEEP = 200

_LABELS: dict[str, tuple[str, str]] = {
    "draft": ("draft", "drafts"),
    "company_research": ("company research", "company researches"),
    "job_search": ("job search", "job searches"),
    "customer_search": ("customer search", "customer searches"),
    "people_search": ("people search", "people searches"),
    "ask_file": ("file or picture in Ask", "files and pictures in Ask"),
}

_PRO_REQUIRED = AppError(
    "pro_required",
    "Attaching files and pictures in Ask is part of Pro. See plans in Settings.",
    status_code=402,
)


def month_start(now: datetime) -> datetime:
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def is_pro(subscription: Subscription | None) -> bool:
    return subscription is not None and subscription.status in _LIVE


def needs_pro(action: plans.Action) -> bool:
    return action == "ask_file" and settings.ask_files_need_pro


def balance(lots: list[CreditLot]) -> int:
    return max(0, sum(lot.remaining for lot in lots))


def automatic_work_paused(*, pro: bool, balance: int) -> bool:
    return (
        settings.billing_enabled and settings.automatic_work_needs_plan and not pro and balance == 0
    )


async def may_work_automatically(db: AsyncSession, users: Collection[UUID]) -> set[UUID]:
    """Which of these people a job may start work for without them asking."""
    if not (settings.billing_enabled and settings.automatic_work_needs_plan):
        return set(users)
    return set(users) & await billing_db.people_with_a_plan(
        db, now=datetime.now(UTC), statuses=_LIVE
    )


async def charge(db: AsyncSession, *, user_id: UUID, action: plans.Action, ref: str) -> bool:
    """Takes payment in the caller's transaction, which the caller commits. Raises 402 when
    there is nothing left. False when nothing new was taken: `ref` is already paid for."""
    cost = plans.cost(action)
    if not settings.billing_enabled or (cost == 0 and not needs_pro(action)):
        return False
    await billing_db.lock_user(db, user_id=user_id)
    if await billing_db.open_charge(db, user_id=user_id, ref=ref) is not None:
        return False
    now = datetime.now(UTC)
    for _, failed in await billing_db.charges_of_failed_runs(
        db, since=now - _RETURN_WITHIN, limit=_SWEEP, user_id=user_id
    ):
        await _give_back(db, user_id=user_id, ref=failed)

    pro = is_pro(await billing_db.get_subscription(db, user_id=user_id))
    if needs_pro(action) and not pro:
        raise _PRO_REQUIRED
    if cost == 0:
        return False
    paid = CreditCharge(user_id=user_id, action=action, ref=ref, free=True, credits=0, lots={})
    allowance = 0
    if not pro:
        allowance = plans.free_runs(action)
        used = await billing_db.free_used(db, user_id=user_id, since=month_start(now))
        if used.get(action, 0) < allowance:
            db.add(paid)
            await db.flush()
            return True

    lots = await billing_db.live_lots(db, user_id=user_id, now=now)
    if (have := balance(lots)) < cost:
        raise _out_of_credits(action, cost=cost, have=have, allowance=allowance)
    left = cost
    for lot in lots:
        take = min(left, max(0, lot.remaining))
        if take:
            lot.remaining -= take
            paid.lots[str(lot.id)] = take
            left -= take
    paid.free, paid.credits = False, cost
    db.add(paid)
    await db.flush()
    return True


def _out_of_credits(action: str, *, cost: int, have: int, allowance: int) -> AppError:
    one, many = _LABELS[action]
    used = f"You have used your {allowance} free {many} this month. " if allowance else ""
    return AppError(
        "out_of_credits",
        f"{used}One {one} costs {cost} {'credit' if cost == 1 else 'credits'} and you have "
        f"{have}. Get credits or Pro in Settings.",
        status_code=402,
        details={"action": action, "cost": cost, "balance": have},
    )


async def charge_run(db: AsyncSession, *, user_id: UUID, kind: str, run_id: UUID) -> None:
    action = plans.RUN_ACTIONS.get(kind)
    if action is not None:
        await charge(db, user_id=user_id, action=action, ref=str(run_id))


async def check(db: AsyncSession, *, user_id: UUID, action: plans.Action) -> None:
    """Refuses before the work starts what the charge at its end would refuse."""
    if not settings.billing_enabled:
        return
    savepoint = await db.begin_nested()
    try:
        await charge(db, user_id=user_id, action=action, ref=f"check:{uuid4()}")
    finally:
        await savepoint.rollback()


async def charge_plan(db: AsyncSession, *, user_id: UUID, journey: str, plan_id: UUID) -> None:
    """A search agents plans itself. It has no run here, so agents says when it failed."""
    action = plans.SEARCH_ACTIONS.get(journey)
    if action is not None:
        await charge(db, user_id=user_id, action=action, ref=_plan_ref(plan_id))
        await db.commit()


async def give_back_plan(user_id: UUID, plan_id: UUID) -> None:
    await give_back_now(user_id, _plan_ref(plan_id))


def _plan_ref(plan_id: UUID) -> str:
    return f"plan:{plan_id}"


async def _give_back(db: AsyncSession, *, user_id: UUID, ref: str) -> bool:
    """Needs the person's lock. Back to the lots it came from, even one that has expired."""
    paid = await billing_db.open_charge(db, user_id=user_id, ref=ref)
    if paid is None:
        return False
    for lot in await billing_db.lots_by_id(
        db, user_id=user_id, ids=[UUID(lot_id) for lot_id in paid.lots]
    ):
        lot.remaining += paid.lots[str(lot.id)]
    paid.returned_at = datetime.now(UTC)
    await db.flush()
    return True


async def return_failed(db: AsyncSession) -> int:
    """Gives back what failed runs took, however they came to fail. Safe to run again."""
    since = datetime.now(UTC) - _RETURN_WITHIN
    returned = 0
    for user_id, ref in await billing_db.charges_of_failed_runs(db, since=since, limit=_SWEEP):
        await billing_db.lock_user(db, user_id=user_id)
        returned += await _give_back(db, user_id=user_id, ref=ref)
        await db.commit()
    return returned


async def charge_now(user_id: UUID, action: plans.Action, ref: str) -> bool:
    """charge() in its own transaction, for work that has no run row."""
    if not settings.billing_enabled:
        return False
    async with async_session_factory() as db:
        charged = await charge(db, user_id=user_id, action=action, ref=ref)
        await db.commit()
    return charged


async def give_back_now(user_id: UUID, ref: str) -> None:
    """Never raises: it runs while a failure is already being handled."""
    if not settings.billing_enabled:
        return
    try:
        async with async_session_factory() as db:
            await billing_db.lock_user(db, user_id=user_id)
            await _give_back(db, user_id=user_id, ref=ref)
            await db.commit()
    except Exception:
        logger.exception(
            "credits were not given back",
            extra={"extra_fields": {"user_id": str(user_id), "ref": ref}},
        )


@asynccontextmanager
async def paid(user_id: UUID, action: plans.Action) -> AsyncIterator[None]:
    """Work done inside one request: charged first, given back if it fails."""
    ref = f"{action}:{uuid4()}"
    charged = await charge_now(user_id, action, ref)
    try:
        yield
    except BaseException:
        if charged:
            await give_back_now(user_id, ref)
        raise
