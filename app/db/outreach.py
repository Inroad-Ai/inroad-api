"""No RLS backstop on this database, so every query here filters by user_id
explicitly. That filter is the authorization boundary, not a convenience."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.goals.db import is_active
from app.models.company import Company
from app.models.outreach_draft import OutreachDraft
from app.models.person import Person


async def list_drafts(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID
) -> list[OutreachDraft]:
    result = await db.execute(
        select(OutreachDraft)
        .where(
            OutreachDraft.user_id == user_id,
            OutreachDraft.goal_id == goal_id,
            OutreachDraft.person_id == person_id,
        )
        .order_by(OutreachDraft.channel.asc(), OutreachDraft.sequence_index.asc()),
        # The send path reads sent_at to refuse a second copy: never from memory.
        execution_options={"populate_existing": True},
    )
    return list(result.scalars().all())


async def upsert_drafts(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID, drafts: list[dict[str, Any]]
) -> list[OutreachDraft]:
    """Upserts on (person_id, channel, sequence_index): re-drafting a
    position replaces what's there, including an edit the user had saved,
    since asking for a new draft is asking for the old one to go."""
    rows = [
        {"user_id": user_id, "goal_id": goal_id, "person_id": person_id, **draft}
        for draft in drafts
    ]

    insert_stmt = insert(OutreachDraft).values(rows)
    statement = insert_stmt.on_conflict_do_update(
        index_elements=[
            OutreachDraft.person_id,
            OutreachDraft.channel,
            OutreachDraft.sequence_index,
        ],
        set_={
            "subject": insert_stmt.excluded.subject,
            "body": insert_stmt.excluded.body,
            # A redraft is a different email from the one that was sent, so
            # the send guard resets with it.
            "sent_at": None,
            "scheduled_for": None,
            "send_error": None,
            "send_claimed_at": None,
            "updated_at": func.now(),
        },
        # The conflict arm is a write like any other, so it carries the
        # user_id filter too - the unique index is on (person_id, channel,
        # sequence_index), which says nothing about who owns the row.
        where=and_(OutreachDraft.user_id == user_id, OutreachDraft.goal_id == goal_id),
    ).returning(OutreachDraft)
    # Without populate_existing, RETURNING hands back the identity map's
    # pre-update instance and the change appears to no-op.
    result = await db.execute(statement, execution_options={"populate_existing": True})
    drafts_out = sorted(result.scalars().all(), key=lambda draft: draft.channel)
    await db.commit()
    return drafts_out


async def update_draft(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    channel: str,
    sequence_index: int,
    values: dict[str, Any],
) -> OutreachDraft | None:
    """None rather than raising when the row isn't the caller's, so callers
    can phrase their own 404. user_id is in the WHERE clause, not just
    checked beforehand, so the write itself can't cross accounts."""
    statement = (
        update(OutreachDraft)
        .where(
            OutreachDraft.user_id == user_id,
            OutreachDraft.goal_id == goal_id,
            OutreachDraft.person_id == person_id,
            OutreachDraft.channel == channel,
            OutreachDraft.sequence_index == sequence_index,
        )
        .values(**values, updated_at=func.now())
        .returning(OutreachDraft)
    )
    result = await db.execute(statement, execution_options={"populate_existing": True})
    draft = result.scalar_one_or_none()
    await db.commit()
    return draft


def _waiting():
    """Scheduled emails that have not gone."""
    return and_(
        OutreachDraft.channel == "email",
        OutreachDraft.sent_at.is_(None),
        OutreachDraft.scheduled_for.is_not(None),
    )


async def users_with_due_sends(
    db: AsyncSession, *, now: datetime, claimed_before: datetime
) -> list[UUID]:
    """Every user with an email due to send from an active goal, or a send that
    never finished. A system-wide read for the send cron; it returns ids only."""
    rows = await db.scalars(
        select(OutreachDraft.user_id)
        .where(
            _waiting(),
            or_(
                and_(
                    OutreachDraft.send_claimed_at.is_(None),
                    OutreachDraft.scheduled_for <= now,
                    is_active(OutreachDraft.goal_id),
                ),
                OutreachDraft.send_claimed_at < claimed_before,
            ),
        )
        .distinct()
    )
    return list(rows)


async def next_due_send(db: AsyncSession, *, user_id: UUID, now: datetime) -> OutreachDraft | None:
    return await db.scalar(
        select(OutreachDraft)
        .where(
            OutreachDraft.user_id == user_id,
            _waiting(),
            OutreachDraft.send_claimed_at.is_(None),
            OutreachDraft.scheduled_for <= now,
            is_active(OutreachDraft.goal_id),
        )
        .order_by(OutreachDraft.scheduled_for, OutreachDraft.created_at)
        .limit(1)
        .execution_options(populate_existing=True)
    )


async def claim_send(
    db: AsyncSession, *, user_id: UUID, draft_id: UUID, planned: datetime, now: datetime
) -> bool:
    """Takes this send for one worker, committed before anything leaves. False
    when it was edited, rescheduled, cancelled or taken meanwhile, or its goal
    was paused or finished."""
    claimed = await db.scalar(
        update(OutreachDraft)
        .where(
            OutreachDraft.id == draft_id,
            OutreachDraft.user_id == user_id,
            OutreachDraft.scheduled_for == planned,
            OutreachDraft.sent_at.is_(None),
            OutreachDraft.send_claimed_at.is_(None),
            is_active(OutreachDraft.goal_id),
        )
        .values(send_claimed_at=now)
        .returning(OutreachDraft.id)
        .execution_options(synchronize_session=False)
    )
    await db.commit()
    return claimed is not None


async def finish_send(
    db: AsyncSession,
    *,
    user_id: UUID,
    draft_id: UUID,
    claimed_at: datetime,
    scheduled_for: datetime | None,
    send_error: str | None,
) -> None:
    """Closes a claim: a new time to try again, or none, with why. Nothing
    changes if the person edited or rescheduled the draft in between."""
    await db.execute(
        update(OutreachDraft)
        .where(
            OutreachDraft.id == draft_id,
            OutreachDraft.user_id == user_id,
            OutreachDraft.send_claimed_at == claimed_at,
        )
        .values(scheduled_for=scheduled_for, send_claimed_at=None, send_error=send_error)
        .execution_options(synchronize_session=False)
    )
    await db.commit()


async def fail_stale_claims(
    db: AsyncSession, *, user_id: UUID, claimed_before: datetime, reason: str
) -> None:
    """Sends that were claimed and never finished are not tried again."""
    await db.execute(
        update(OutreachDraft)
        .where(
            OutreachDraft.user_id == user_id,
            _waiting(),
            OutreachDraft.send_claimed_at < claimed_before,
        )
        .values(scheduled_for=None, send_claimed_at=None, send_error=reason)
        .execution_options(synchronize_session=False)
    )
    await db.commit()


async def stop_waiting_sends(
    db: AsyncSession, *, user_id: UUID, person_id: UUID, reason: str
) -> None:
    """Takes back everything still scheduled for a person. Does not commit."""
    await db.execute(
        update(OutreachDraft)
        .where(
            OutreachDraft.user_id == user_id,
            OutreachDraft.person_id == person_id,
            _waiting(),
            OutreachDraft.send_claimed_at.is_(None),
        )
        .values(scheduled_for=None, send_error=reason)
        .execution_options(synchronize_session=False)
    )


async def mark_sent(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    channel: str,
    sequence_index: int,
    commit: bool = True,
) -> OutreachDraft | None:
    """Stamp a draft as sent, optionally leaving the transaction open for a
    caller that must keep the contact row lock until an external send ends."""
    statement = (
        update(OutreachDraft)
        .where(
            OutreachDraft.user_id == user_id,
            OutreachDraft.goal_id == goal_id,
            OutreachDraft.person_id == person_id,
            OutreachDraft.channel == channel,
            OutreachDraft.sequence_index == sequence_index,
        )
        .values(sent_at=func.now(), send_error=None)
        .returning(OutreachDraft)
    )
    result = await db.execute(statement, execution_options={"populate_existing": True})
    draft = result.scalar_one_or_none()
    if commit:
        await db.commit()
    else:
        await db.flush()
    return draft


async def clear_sent(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    channel: str,
    sequence_index: int,
    commit: bool = True,
) -> OutreachDraft | None:
    """Remove a sent marker, with the same transaction control as mark_sent."""
    statement = (
        update(OutreachDraft)
        .where(
            OutreachDraft.user_id == user_id,
            OutreachDraft.goal_id == goal_id,
            OutreachDraft.person_id == person_id,
            OutreachDraft.channel == channel,
            OutreachDraft.sequence_index == sequence_index,
        )
        .values(sent_at=None)
        .returning(OutreachDraft)
    )
    result = await db.execute(statement, execution_options={"populate_existing": True})
    draft = result.scalar_one_or_none()
    if commit:
        await db.commit()
    else:
        await db.flush()
    return draft


async def recent_sent_bodies(
    db: AsyncSession, *, user_id: UUID, exclude_id: UUID | None, limit: int = 10
) -> list[str]:
    """The bodies of the user's last sent emails, newest first, across goals."""
    filters = [
        OutreachDraft.user_id == user_id,
        OutreachDraft.channel == "email",
        OutreachDraft.sent_at.is_not(None),
    ]
    if exclude_id is not None:
        filters.append(OutreachDraft.id != exclude_id)
    result = await db.execute(
        select(OutreachDraft.body)
        .where(*filters)
        .order_by(OutreachDraft.sent_at.desc())
        .limit(limit)
    )
    return list(result.scalars().all())


async def last_sent_by_company(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_ids: list[UUID]
) -> dict[UUID, datetime]:
    """When the user last sent anything to someone at each company."""
    if not company_ids:
        return {}
    result = await db.execute(
        select(Person.company_id, func.max(OutreachDraft.sent_at))
        .join(Person, Person.id == OutreachDraft.person_id)
        .where(
            OutreachDraft.user_id == user_id,
            OutreachDraft.goal_id == goal_id,
            Person.user_id == user_id,
            Person.goal_id == goal_id,
            Person.company_id.in_(company_ids),
            OutreachDraft.sent_at.is_not(None),
        )
        .group_by(Person.company_id)
    )
    return {company_id: sent for company_id, sent in result.all()}


async def next_unsent_by_person(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_ids: list[UUID]
) -> dict[UUID, OutreachDraft]:
    """Each person's earliest draft still to send, email before LinkedIn."""
    if not person_ids:
        return {}
    result = await db.execute(
        select(OutreachDraft)
        .where(
            OutreachDraft.user_id == user_id,
            OutreachDraft.goal_id == goal_id,
            OutreachDraft.person_id.in_(person_ids),
            OutreachDraft.sent_at.is_(None),
        )
        .order_by(OutreachDraft.sequence_index.asc(), OutreachDraft.channel.asc())
    )
    first: dict[UUID, OutreachDraft] = {}
    for draft in result.scalars().all():
        first.setdefault(draft.person_id, draft)
    return first


async def list_waiting(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, limit: int = 50
) -> list[tuple[OutreachDraft, Person, Company | None]]:
    """The goal's unsent email drafts with their person and company, newest
    first. A meet people person has no company."""
    result = await db.execute(
        select(OutreachDraft, Person, Company)
        .join(Person, and_(Person.id == OutreachDraft.person_id, Person.user_id == user_id))
        .outerjoin(Company, and_(Company.id == Person.company_id, Company.user_id == user_id))
        .where(
            OutreachDraft.user_id == user_id,
            OutreachDraft.goal_id == goal_id,
            OutreachDraft.channel == "email",
            OutreachDraft.sent_at.is_(None),
        )
        .order_by(OutreachDraft.created_at.desc())
        .limit(limit)
    )
    return [(d, p, c) for d, p, c in result.all()]


async def list_email_rows(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, limit: int = 600
) -> list[tuple[OutreachDraft, Person, Company | None]]:
    """Every email draft of the goal with its person and company, newest
    first. Sent, scheduled and unsent ones alike. A meet people person has
    no company."""
    result = await db.execute(
        select(OutreachDraft, Person, Company)
        .join(Person, and_(Person.id == OutreachDraft.person_id, Person.user_id == user_id))
        .outerjoin(Company, and_(Company.id == Person.company_id, Company.user_id == user_id))
        .where(
            OutreachDraft.user_id == user_id,
            OutreachDraft.goal_id == goal_id,
            OutreachDraft.channel == "email",
        )
        .order_by(OutreachDraft.updated_at.desc())
        .limit(limit)
    )
    return [(d, p, c) for d, p, c in result.all()]


async def set_gmail_ids(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    sequence_index: int,
    thread_id: str,
    message_id: str,
) -> None:
    """Where the sent email lives in the sender's Gmail. Does not commit."""
    await db.execute(
        update(OutreachDraft)
        .where(
            OutreachDraft.user_id == user_id,
            OutreachDraft.goal_id == goal_id,
            OutreachDraft.person_id == person_id,
            OutreachDraft.channel == "email",
            OutreachDraft.sequence_index == sequence_index,
        )
        .values(gmail_thread_id=thread_id, gmail_message_id=message_id)
    )


async def list_open_threads(
    db: AsyncSession, *, user_id: UUID, since: datetime
) -> list[tuple[OutreachDraft, Person, Company | None]]:
    """Sent emails with a Gmail thread, to people not yet marked as replied
    or closed, newest first: the threads a reply could still arrive in. A
    meet people person has no company."""
    result = await db.execute(
        select(OutreachDraft, Person, Company)
        .join(Person, and_(Person.id == OutreachDraft.person_id, Person.user_id == user_id))
        .outerjoin(Company, and_(Company.id == Person.company_id, Company.user_id == user_id))
        .where(
            OutreachDraft.user_id == user_id,
            OutreachDraft.channel == "email",
            OutreachDraft.gmail_thread_id.is_not(None),
            OutreachDraft.sent_at >= since,
            Person.stage.not_in(("replied", "closed")),
        )
        .order_by(OutreachDraft.sent_at.desc())
    )
    return [(d, p, c) for d, p, c in result.all()]


async def users_with_open_threads(db: AsyncSession, *, since: datetime) -> list[UUID]:
    """Every user with a sent email thread recent enough to watch for a reply.
    A system-wide read for the reply cron; it returns ids only."""
    rows = await db.scalars(
        select(OutreachDraft.user_id)
        .where(
            OutreachDraft.channel == "email",
            OutreachDraft.gmail_thread_id.is_not(None),
            OutreachDraft.sent_at >= since,
        )
        .distinct()
    )
    return list(rows)
