"""Outreach as a decision timeline: suppression, address, approval, dispatch,
provider and reply, each with its source. Missing evidence shows as unknown.
Message bodies are never returned."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_panel import db as panel_db
from app.admin_panel.access import window
from app.admin_panel.models import OutreachPause
from app.admin_panel.schemas import (
    CountItem,
    DecisionEvent,
    OutreachDecisions,
    OutreachOverview,
    OutreachPauseRow,
    Window,
)
from app.core.errors import AppError
from app.services.outreach_scheduling import BOUNCED, REPLIED, UNCONFIRMED


def pause_row(row: OutreachPause) -> OutreachPauseRow:
    now = datetime.now(UTC)
    return OutreachPauseRow(
        id=row.id,
        user_id=row.user_id,
        scope="all" if row.user_id is None else "user",
        reason=row.reason,
        case_reference=row.case_reference,
        created_by=row.created_by,
        created_at=row.created_at,
        expires_at=row.expires_at,
        lifted_at=row.lifted_at,
        active=row.lifted_at is None and row.expires_at > now,
    )


async def overview(db: AsyncSession, days: int) -> OutreachOverview:
    start, end = window(days)
    totals = await panel_db.outreach_totals(db, start, end)
    replies, bounced = await panel_db.replies_and_bounces(db, start, end)
    return OutreachOverview(
        window=Window(days=days, start=start, end=end),
        drafts=int(totals.drafts),
        scheduled=int(totals.scheduled),
        sent=int(totals.sent),
        failed=int(totals.failed),
        delivery_unknown=int(totals.unknown),
        replies=int(replies or 0),
        bounced=int(bounced or 0),
        log_actions=[
            CountItem(key=str(action), label=str(action).replace("_", " "), value=int(count))
            for action, count in await panel_db.send_log_actions(db, start, end)
        ],
        pauses=[pause_row(row) for row in await panel_db.pauses(db)],
    )


async def decisions(db: AsyncSession, user_id: UUID, draft_id: UUID) -> OutreachDecisions:
    draft = await panel_db.get_draft(db, user_id, draft_id)
    if draft is None:
        raise AppError("draft_not_found", "Message not found for this account", status_code=404)
    person = await panel_db.get_person(db, user_id, draft.person_id)
    settings_row = await panel_db.get_settings(db, user_id)
    mode = settings_row.sending_mode if settings_row else "manual"
    blocked = await panel_db.suppression(db, user_id, person.email if person else None)
    pause = await panel_db.active_pause(db, user_id)
    events: list[DecisionEvent] = [
        DecisionEvent(
            at=draft.created_at,
            step="drafted",
            decision=f"{draft.channel} message {draft.sequence_index + 1} drafted",
            reason=None,
            sequence_index=draft.sequence_index,
            source="outreach_drafts",
        ),
        DecisionEvent(
            at=None,
            step="suppression_check",
            decision="blocked" if blocked else "clear",
            reason=(f"{blocked.kind} on the do-not-contact list" if blocked else None)
            or (f"paused by staff: {pause.reason}" if pause else None),
            source="do_not_contact (checked now; sending repeats it before each dispatch)",
        ),
        DecisionEvent(
            at=person.email_checked_at if person else None,
            step="address_check",
            decision=(person.email_status or "unknown")
            if person and person.email
            else "no address",
            reason=f"confidence {person.email_confidence}"
            if person and person.email_confidence is not None
            else None,
            source="people.email_status",
        ),
    ]
    for log in await panel_db.send_log(db, user_id, draft.goal_id, draft.person_id):
        events.append(
            DecisionEvent(
                at=log.created_at,
                step="approval" if log.action in {"scheduled", "skipped"} else "log",
                decision=f"automatic policy: {log.action}",
                reason=log.reason,
                sequence_index=log.sequence_index,
                source="outreach_send_log",
            )
        )
    if draft.scheduled_for is not None:
        events.append(
            DecisionEvent(
                at=draft.scheduled_for,
                step="scheduled",
                decision="scheduled to send",
                reason=None,
                sequence_index=draft.sequence_index,
                source="outreach_drafts.scheduled_for",
            )
        )
    if draft.send_claimed_at is not None:
        events.append(
            DecisionEvent(
                at=draft.send_claimed_at,
                step="dispatch",
                decision="worker claimed the send",
                reason=None,
                sequence_index=draft.sequence_index,
                source="outreach_drafts.send_claimed_at",
            )
        )
    if draft.sent_at is not None:
        events.append(
            DecisionEvent(
                at=draft.sent_at,
                step="provider",
                decision="Gmail accepted the message" if draft.gmail_message_id else "marked sent",
                reason=None if draft.gmail_message_id else "no provider message id recorded",
                sequence_index=draft.sequence_index,
                source="outreach_drafts.gmail_message_id",
            )
        )
    elif draft.send_error:
        events.append(
            DecisionEvent(
                at=draft.updated_at,
                step="stop" if draft.send_error in {REPLIED, BOUNCED} else "provider",
                decision="not sent",
                reason=draft.send_error[:200],
                sequence_index=draft.sequence_index,
                source="outreach_drafts.send_error",
            )
        )
    if person and person.replied_at:
        events.append(
            DecisionEvent(
                at=person.replied_at,
                step="reply",
                decision="reply seen in mailbox headers; pending follow-ups stop",
                reason=None,
                source="people.replied_at",
            )
        )
    events.sort(key=lambda event: (event.at is None, event.at or datetime.min.replace(tzinfo=UTC)))
    delivery, next_step = _delivery(draft, mode, bool(blocked), pause is not None)
    return OutreachDecisions(
        draft_id=draft.id,
        goal_id=draft.goal_id,
        person_id=draft.person_id,
        channel=draft.channel,
        sequence_index=draft.sequence_index,
        address_class=(person.email_status or "unknown") if person and person.email else None,
        address_confidence=person.email_confidence if person else None,
        suppressed=bool(blocked),
        suppression_reason=blocked.kind if blocked else None,
        sending_mode=mode,
        delivery=delivery,  # type: ignore[arg-type]
        next_step=next_step,
        events=events,
    )


def _delivery(draft, mode: str, blocked: bool, paused: bool) -> tuple[str, str]:  # type: ignore[no-untyped-def]
    if draft.sent_at is not None:
        return "accepted", "Nothing to do; replies stop later steps."
    if draft.send_error == UNCONFIRMED:
        return (
            "delivery_unknown",
            "Ask the person to check Gmail Sent before anything is sent again. "
            "Never resend in bulk.",
        )
    if draft.send_error in {REPLIED, BOUNCED}:
        return "stopped", "Stopped by design."
    if draft.send_error:
        return "failed", "The person picks a new time or edits the draft."
    if draft.send_claimed_at is not None:
        return "sending", "A worker holds the send; it confirms or gives up within 10 minutes."
    if blocked:
        return (
            "scheduled" if draft.scheduled_for else "draft",
            "Blocked by the do-not-contact list.",
        )
    if paused:
        return (
            "scheduled" if draft.scheduled_for else "draft",
            "Held by a staff pause until it ends.",
        )
    if draft.scheduled_for is not None:
        return "scheduled", f"Sends at the scheduled time ({mode} mode)."
    return (
        "draft",
        "Waits for the person to approve it."
        if mode == "manual"
        else f"Waits for the {mode} policy.",
    )
