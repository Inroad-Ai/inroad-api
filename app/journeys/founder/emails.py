"""The founder's emails, as the design has them: an answer right away, what
waits for them once each morning, and the report on Fridays when asked for.
Times are the founder's own. Every email says how to turn it off."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings import settings
from app.journeys.founder import reminders, reporting
from app.pipelines.founder_customers.db import founder_emails as emails_db
from app.pipelines.founder_customers.db import founder_reminders as reminders_db
from app.pipelines.founder_customers.schemas.reminders import FounderNotice
from app.services import email as email_service

logger = logging.getLogger(__name__)

# The morning emails go in this local hour; the second is a retry.
MORNING_HOURS = (8, 9)
FRIDAY = 4
# An answer older than this is no longer news for the morning summary.
_ANSWER_DAYS = 3
_MAX_LINES = 12


def available() -> bool:
    return settings.founder_email_enabled and email_service.is_configured()


def local(moment: datetime, zone: str) -> datetime:
    try:
        return moment.astimezone(ZoneInfo(zone))
    except (KeyError, ValueError, OSError):
        return moment.astimezone(UTC)


def _weekend(moment: datetime) -> bool:
    return moment.weekday() > FRIDAY


def _one_line(text: str) -> str:
    """Names come from the web: none may break a header or forge a line."""
    return " ".join(text.split())[:200]


def _link(path: str) -> str:
    return f"{settings.app_url.rstrip('/')}{path}"


async def _send(to: str, subject: str, lines: list[str], off: str) -> None:
    await email_service.send_email(
        to=to, subject=_one_line(subject), body="\n".join([*lines, "", off, ""])
    )


def _notifications_off() -> str:
    return f"Turn these emails off in Notifications: {_link('/notifications')}"


async def send_answers(
    db: AsyncSession, *, user_id: UUID, since: datetime, now: datetime | None = None
) -> int:
    """One email for each answer read since `since`."""
    if not available():
        return 0
    now = now or datetime.now(UTC)
    sent = 0
    for who in await emails_db.recipients(db, user_id=user_id):
        state = await reminders_db.notice_state(db, user_id=who.user_id, goal_id=who.goal_id)
        if state and "answers" in state.muted:
            continue
        if _weekend(local(now, who.timezone)) and not (state and state.weekends):
            continue  # Monday's summary has it
        for notice in await _answers(db, who, since=since, now=now):
            if not await emails_db.claim(
                db, user_id=who.user_id, goal_id=who.goal_id, kind="answer", key=notice.key
            ):
                continue
            where = f" ({_one_line(notice.detail)})" if notice.detail else ""
            await _send(
                who.email,
                notice.title,
                [
                    f"{_one_line(notice.title)}{where}.",
                    "",
                    f"Read the answer and write back: {_link(notice.href)}",
                ],
                _notifications_off(),
            )
            sent += 1
    return sent


async def _answers(
    db: AsyncSession, who: emails_db.Recipient, *, since: datetime, now: datetime
) -> list[FounderNotice]:
    past, _ = await reminders._all_notices(db, user_id=who.user_id, goal_id=who.goal_id, now=now)
    return [n for n in past if n.kind == "reply" and n.at >= since]


async def send_morning(db: AsyncSession, *, now: datetime | None = None) -> int:
    """The summary and, on a Friday, the report, to whoever's morning it is."""
    if not available():
        return 0
    now = now or datetime.now(UTC)
    sent = 0
    for who in await emails_db.recipients(db):
        here = local(now, who.timezone)
        if here.hour not in MORNING_HOURS:
            continue
        try:
            state = await reminders_db.notice_state(db, user_id=who.user_id, goal_id=who.goal_id)
            muted = state.muted if state else []
            if "everything" not in muted and (not _weekend(here) or bool(state and state.weekends)):
                sent += await _summary(db, who, now=now, answers="answers" not in muted)
            if state and state.weekly_report and here.weekday() == FRIDAY:
                sent += await _report(db, who, day=here.date().isoformat())
        except Exception:  # noqa: BLE001 - one founder's email must not stop the rest
            logger.warning("founder morning email failed", exc_info=True)
            await db.rollback()
    return sent


async def _summary(
    db: AsyncSession, who: emails_db.Recipient, *, now: datetime, answers: bool
) -> int:
    here = local(now, who.timezone)
    day = here.date().isoformat()
    if day in await emails_db.sent_keys(db, user_id=who.user_id, goal_id=who.goal_id, kind="daily"):
        return 0
    past, upcoming = await reminders._all_notices(
        db, user_id=who.user_id, goal_id=who.goal_id, now=now
    )
    end = here.replace(hour=23, minute=59, second=59)
    # Due or failed reminders and sends, then what happens later today.
    items = [n for n in past if n.kind in ("reminder", "send")]
    items += [n for n in upcoming if n.at <= end]
    missed: list[FounderNotice] = []
    if answers:
        told = await emails_db.sent_keys(
            db, user_id=who.user_id, goal_id=who.goal_id, kind="answer"
        )
        recent = now - timedelta(days=_ANSWER_DAYS)
        missed = [n for n in past if n.kind == "reply" and n.at >= recent and n.key not in told]
    items = missed + items
    if not items or not await emails_db.claim(
        db, user_id=who.user_id, goal_id=who.goal_id, kind="daily", key=day
    ):
        return 0
    for notice in missed:
        await emails_db.claim(
            db, user_id=who.user_id, goal_id=who.goal_id, kind="answer", key=notice.key
        )
    lines: list[str] = []
    for notice in items[:_MAX_LINES]:
        detail = f" ({_one_line(notice.detail)})" if notice.detail else ""
        lines += [f"- {_one_line(notice.title)}{detail}", f"  {_link(notice.href)}"]
    if len(items) > _MAX_LINES:
        lines.append(f"And {len(items) - _MAX_LINES} more: {_link('/tasks')}")
    count = "1 thing" if len(items) == 1 else f"{len(items)} things"
    await _send(who.email, f"{count} for you today", lines, _notifications_off())
    return 1


async def _report(db: AsyncSession, who: emails_db.Recipient, *, day: str) -> int:
    report = await reporting.read_report(db, user_id=who.user_id, goal_id=who.goal_id)
    if not await emails_db.claim(
        db, user_id=who.user_id, goal_id=who.goal_id, kind="weekly", key=day
    ):
        return 0
    week = report.weeks[-1]
    await _send(
        who.email,
        "Your week on Introlee",
        [
            "Since Monday:",
            f"  Companies found: {week.found}",
            f"  Written to for the first time: {week.written}",
            f"  Emails sent: {week.sent}",
            f"  Answers: {week.answered}",
            f"  Calls: {week.calls}",
            f"  New customers: {week.won}",
            "",
            f"See the full report: {_link('/reports')}",
        ],
        f"Stop this email on the Reports page: {_link('/reports')}",
    )
    return 1
