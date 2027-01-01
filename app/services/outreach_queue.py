"""The list of emails waiting to go out, and cancelling one of them."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.outreach_auto import queue
from app.schemas.outreach import ScheduledEmail, ScheduledEmailList

_GONE = AppError(
    "scheduled_email_not_found",
    "That email is no longer waiting. Check your Gmail Sent folder.",
    status_code=404,
)


async def list_scheduled(db: AsyncSession, *, user_id: UUID) -> ScheduledEmailList:
    return ScheduledEmailList(
        items=[
            ScheduledEmail(
                id=draft.id,
                person_id=person.id,
                person_name=person.name,
                company_name=(company.homepage_title or company.domain) if company else None,
                email=person.email,
                sequence_index=draft.sequence_index,
                subject=draft.subject,
                send_at=draft.scheduled_for,
                automatic=automatic,
                held_by=None if goal.status == "active" else goal.title,
            )
            for draft, person, company, goal, automatic in await queue.list_queued(
                db, user_id=user_id
            )
        ]
    )


async def cancel(db: AsyncSession, *, user_id: UUID, draft_id: UUID) -> None:
    if not await queue.cancel_one(db, user_id=user_id, draft_id=draft_id):
        raise _GONE
