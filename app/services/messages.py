from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import outreach as outreach_db
from app.schemas.messages import MessageEmail, MessageList, MessageThread


async def message_list(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> MessageList:
    rows = await outreach_db.list_email_rows(db, user_id=user_id, goal_id=goal_id)
    threads: dict[UUID, MessageThread] = {}
    for draft, person, company in rows:
        thread = threads.get(person.id)
        if thread is None:
            thread = MessageThread(
                person_id=person.id,
                person_name=person.name,
                person_title=person.title or person.headline,
                person_email=person.email,
                company_name=company.homepage_title if company else person.org_name,
                stage=person.stage,
                outcome=person.outcome,
                emails=[],
                updated_at=draft.updated_at,
            )
            threads[person.id] = thread
        thread.emails.append(
            MessageEmail(
                sequence_index=draft.sequence_index,
                subject=draft.subject,
                body=draft.body,
                sent_at=draft.sent_at,
                scheduled_for=draft.scheduled_for,
                send_error=draft.send_error,
                gmail_thread_id=draft.gmail_thread_id,
            )
        )
    for thread in threads.values():
        thread.emails.sort(key=lambda e: e.sequence_index)
    since = datetime.now(UTC) - timedelta(hours=24)
    emails = [e for t in threads.values() for e in t.emails]
    return MessageList(
        items=list(threads.values()),
        sent_last_24h=sum(1 for e in emails if e.sent_at and e.sent_at >= since),
        scheduled=sum(1 for e in emails if e.scheduled_for and not e.sent_at),
    )
