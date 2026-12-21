"""HTTP layer for outreach drafts. Person-scoped, so these live under
/api/people/{person_id} rather than a top-level /api/outreach - a draft has
no meaning apart from the person it was written for."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import OUTREACH_DRAFT_PER_USER
from app.db.session import get_db
from app.journeys.job_seeker.scope import selected_goal_id
from app.schemas.outreach import (
    GmailDraftOut,
    GmailSendOut,
    OutreachChannel,
    OutreachDraftEdit,
    OutreachDraftOut,
    OutreachDraftRunResult,
    ScheduleSendIn,
)
from app.schemas.pipeline import PipelineRunOut
from app.services import outreach as outreach_service
from app.services import outreach_gmail as outreach_gmail_service
from app.services import outreach_scheduling

router = APIRouter(prefix="/people/{person_id}/outreach", tags=["outreach"])

_OUTREACH_CLOSED_RESPONSE = {
    409: {"description": "Outreach is closed for this contact."},
}


@router.get("", response_model=list[OutreachDraftOut])
async def list_outreach_drafts(
    person_id: UUID,
    goal_id: UUID = Depends(selected_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> list[OutreachDraftOut]:
    """Unpaginated, unlike every other list route: capped at one row per
    channel per sequence position, and a sequence position is capped in
    turn by the user's follow-up cadence."""
    drafts = await outreach_service.list_drafts(
        db, user_id=user_id, person_id=person_id, goal_id=goal_id
    )
    return [OutreachDraftOut.model_validate(draft) for draft in drafts]


@router.post(
    "/{sequence_index}",
    response_model=PipelineRunOut,
    status_code=202,
    responses=_OUTREACH_CLOSED_RESPONSE,
    dependencies=[Depends(limit_by_user(OUTREACH_DRAFT_PER_USER))],
)
async def draft_outreach(
    person_id: UUID,
    sequence_index: int,
    goal_id: UUID = Depends(selected_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> PipelineRunOut:
    """Queues the draft and returns the run; poll GET .../runs/{run_id} for
    the drafts. A run already in flight for this position is returned instead
    of a second one. sequence_index 0 is the initial message; higher is a
    follow-up, drafted with the earlier steps as context."""
    run = await outreach_service.start_outreach_draft_run(
        db, user_id=user_id, person_id=person_id, sequence_index=sequence_index, goal_id=goal_id
    )
    return PipelineRunOut.model_validate(run)


@router.get("/runs", response_model=list[OutreachDraftRunResult])
async def list_active_outreach_draft_runs(
    person_id: UUID,
    goal_id: UUID = Depends(selected_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> list[OutreachDraftRunResult]:
    """Draft runs still pending or running for this person, newest first."""
    return await outreach_service.list_active_draft_runs(
        db, user_id=user_id, person_id=person_id, goal_id=goal_id
    )


@router.get("/runs/{run_id}", response_model=OutreachDraftRunResult)
async def get_outreach_draft_run(
    person_id: UUID,
    run_id: UUID,
    goal_id: UUID = Depends(selected_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> OutreachDraftRunResult:
    """Poll target for a draft run: the run status, plus the drafts once it
    has completed."""
    return await outreach_service.get_outreach_draft_run(
        db, user_id=user_id, person_id=person_id, run_id=run_id, goal_id=goal_id
    )


@router.patch(
    "/{channel}/{sequence_index}",
    response_model=OutreachDraftOut,
    responses=_OUTREACH_CLOSED_RESPONSE,
)
async def save_outreach_draft(
    person_id: UUID,
    channel: OutreachChannel,
    sequence_index: int,
    body: OutreachDraftEdit,
    goal_id: UUID = Depends(selected_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> OutreachDraftOut:
    draft = await outreach_service.save_draft_edit(
        db,
        user_id=user_id,
        person_id=person_id,
        channel=channel,
        sequence_index=sequence_index,
        edit=body,
        goal_id=goal_id,
    )
    out = OutreachDraftOut.model_validate(draft)
    out.warnings = await outreach_service.draft_warnings(db, user_id=user_id, draft=draft)
    return out


@router.post(
    "/gmail-draft/{sequence_index}",
    response_model=GmailDraftOut,
    responses=_OUTREACH_CLOSED_RESPONSE,
)
async def create_gmail_draft(
    person_id: UUID,
    sequence_index: int,
    goal_id: UUID = Depends(selected_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> GmailDraftOut:
    draft = await outreach_gmail_service.create_gmail_draft(
        db, user_id=user_id, person_id=person_id, sequence_index=sequence_index, goal_id=goal_id
    )
    return GmailDraftOut(draft_id=draft.draft_id, message_id=draft.message_id, url=draft.url)


@router.post(
    "/send/{sequence_index}",
    response_model=GmailSendOut,
    responses=_OUTREACH_CLOSED_RESPONSE,
)
async def send_outreach_email(
    person_id: UUID,
    sequence_index: int,
    allow_risky: bool = Query(
        default=False,
        description="Send to an address that is not verified (accept_all, unverified, unknown).",
    ),
    goal_id: UUID = Depends(selected_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> GmailSendOut:
    """Irreversible: Gmail has no unsend. The confirm step is on the client,
    deliberately - a second server round trip would not make it any safer."""
    sent = await outreach_gmail_service.send_outreach_email(
        db,
        user_id=user_id,
        person_id=person_id,
        sequence_index=sequence_index,
        goal_id=goal_id,
        allow_risky=allow_risky,
    )
    return GmailSendOut(message_id=sent.message_id, thread_id=sent.thread_id)


@router.post(
    "/send/{sequence_index}/schedule",
    response_model=OutreachDraftOut,
    responses=_OUTREACH_CLOSED_RESPONSE,
)
async def schedule_outreach_email(
    person_id: UUID,
    sequence_index: int,
    body: ScheduleSendIn,
    goal_id: UUID = Depends(selected_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> OutreachDraftOut:
    """Sends the saved email draft at `send_at`. Editing or redrafting it
    takes the schedule back."""
    draft = await outreach_scheduling.schedule(
        db,
        user_id=user_id,
        goal_id=goal_id,
        person_id=person_id,
        sequence_index=sequence_index,
        send_at=body.send_at,
    )
    return OutreachDraftOut.model_validate(draft)


@router.delete("/send/{sequence_index}/schedule", status_code=status.HTTP_204_NO_CONTENT)
async def cancel_scheduled_email(
    person_id: UUID,
    sequence_index: int,
    goal_id: UUID = Depends(selected_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Response:
    await outreach_scheduling.cancel(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id, sequence_index=sequence_index
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
