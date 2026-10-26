"""HTTP layer for outreach drafts. Person-scoped, so these live under
/api/people/{person_id} rather than a top-level /api/outreach - a draft has
no meaning apart from the person it was written for."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.llm.base import BaseLLMProvider
from app.db.session import get_db
from app.schemas.outreach import (
    GmailDraftOut,
    GmailSendOut,
    OutreachChannel,
    OutreachDraftEdit,
    OutreachDraftOut,
)
from app.services import outreach as outreach_service
from app.services import outreach_gmail as outreach_gmail_service
from app.services.llm_resolver import require_llm_provider

router = APIRouter(prefix="/api/people/{person_id}/outreach", tags=["outreach"])

_OUTREACH_CLOSED_RESPONSE = {
    409: {"description": "Outreach is closed for this contact."},
}

# Built once at import, not per request: the dependency does the per-user
# resolution; this just binds it to the outreach_draft purpose.
_outreach_provider = require_llm_provider("outreach_draft")


@router.get("", response_model=list[OutreachDraftOut])
async def list_outreach_drafts(
    person_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> list[OutreachDraftOut]:
    """Unpaginated, unlike every other list route: capped at one row per
    channel per sequence position, and a sequence position is capped in
    turn by the user's follow-up cadence."""
    drafts = await outreach_service.list_drafts(db, user_id=user_id, person_id=person_id)
    return [OutreachDraftOut.model_validate(draft) for draft in drafts]


@router.post(
    "/{sequence_index}", response_model=list[OutreachDraftOut], responses=_OUTREACH_CLOSED_RESPONSE
)
async def draft_outreach(
    person_id: UUID,
    sequence_index: int,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
    provider: BaseLLMProvider = Depends(_outreach_provider),
) -> list[OutreachDraftOut]:
    """sequence_index 0 is the initial message; higher is a follow-up,
    drafted with the earlier steps in the sequence as context."""
    drafts = await outreach_service.draft_outreach(
        db, user_id=user_id, person_id=person_id, provider=provider, sequence_index=sequence_index
    )
    return [OutreachDraftOut.model_validate(draft) for draft in drafts]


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
    )
    return OutreachDraftOut.model_validate(draft)


@router.post(
    "/gmail-draft/{sequence_index}",
    response_model=GmailDraftOut,
    responses=_OUTREACH_CLOSED_RESPONSE,
)
async def create_gmail_draft(
    person_id: UUID,
    sequence_index: int,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> GmailDraftOut:
    draft = await outreach_gmail_service.create_gmail_draft(
        db, user_id=user_id, person_id=person_id, sequence_index=sequence_index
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
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> GmailSendOut:
    """Irreversible: Gmail has no unsend. The confirm step is on the client,
    deliberately - a second server round trip would not make it any safer."""
    sent = await outreach_gmail_service.send_outreach_email(
        db, user_id=user_id, person_id=person_id, sequence_index=sequence_index
    )
    return GmailSendOut(message_id=sent.message_id, thread_id=sent.thread_id)
