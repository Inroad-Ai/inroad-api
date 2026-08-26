"""HTTP layer for outreach drafts. Person-scoped, so these live under
/api/people/{person_id} rather than a top-level /api/outreach - a draft has
no meaning apart from the person it was written for."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.llm.base import BaseLLMProvider
from app.core.llm.provider import get_llm_provider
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

router = APIRouter(prefix="/api/people/{person_id}/outreach", tags=["outreach"])


@router.get("", response_model=list[OutreachDraftOut])
async def list_outreach_drafts(
    person_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> list[OutreachDraftOut]:
    """Unpaginated, unlike every other list route: a unique constraint on
    (person_id, channel) caps this at one row per channel."""
    drafts = await outreach_service.list_drafts(db, user_id=user_id, person_id=person_id)
    return [OutreachDraftOut.model_validate(draft) for draft in drafts]


@router.post("", response_model=list[OutreachDraftOut])
async def draft_outreach(
    person_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
    provider: BaseLLMProvider = Depends(get_llm_provider),
) -> list[OutreachDraftOut]:
    drafts = await outreach_service.draft_outreach(
        db, user_id=user_id, person_id=person_id, provider=provider
    )
    return [OutreachDraftOut.model_validate(draft) for draft in drafts]


@router.patch("/{channel}", response_model=OutreachDraftOut)
async def save_outreach_draft(
    person_id: UUID,
    channel: OutreachChannel,
    body: OutreachDraftEdit,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> OutreachDraftOut:
    draft = await outreach_service.save_draft_edit(
        db,
        user_id=user_id,
        person_id=person_id,
        channel=channel,
        subject=body.subject,
        body=body.body,
    )
    return OutreachDraftOut.model_validate(draft)


@router.post("/gmail-draft", response_model=GmailDraftOut)
async def create_gmail_draft(
    person_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> GmailDraftOut:
    draft = await outreach_gmail_service.create_gmail_draft(
        db, user_id=user_id, person_id=person_id
    )
    return GmailDraftOut(draft_id=draft.draft_id, message_id=draft.message_id, url=draft.url)


@router.post("/send", response_model=GmailSendOut)
async def send_outreach_email(
    person_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> GmailSendOut:
    """Irreversible: Gmail has no unsend. The confirm step is on the client,
    deliberately - a second server round trip would not make it any safer."""
    sent = await outreach_gmail_service.send_outreach_email(
        db, user_id=user_id, person_id=person_id
    )
    return GmailSendOut(message_id=sent.message_id, thread_id=sent.thread_id)
