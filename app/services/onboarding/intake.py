"""One turn of the adaptive intake conversation. inroad-agents reads the answer into a
card and proposes the next question; this service keeps the card on the draft, counts
the limits and never lets a failure block onboarding: anything that goes wrong answers
`fallback`, and the web asks its two fixed questions instead.

Nothing the person wrote and no card is ever logged."""

from __future__ import annotations

import logging
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.rate_limit import enforce
from app.core.rate_limit_policies import (
    ONBOARDING_INTAKE_PER_USER,
    ONBOARDING_INTAKE_SESSION_PER_USER,
)
from app.core.settings import settings
from app.db import onboarding_drafts as drafts_db
from app.db import profiles as profiles_db
from app.models.onboarding_draft import OnboardingDraft
from app.schemas.onboarding import (
    IntakeDetailsOut,
    IntakeOptionOut,
    IntakeQuestionOut,
    IntakeResultOut,
    IntakeTurnIn,
    IntakeTurnOut,
    JourneyKey,
)
from app.schemas.resume import ResumeParseResult
from app.services import agents_client
from app.services.onboarding import drafts, intake_state

logger = logging.getLogger(__name__)

_ROW_LABELS = {"role": "Role", "company": "Company", "location": "Location"}
_MAX_SKILLS = 8


class _AgentsTurn(BaseModel):
    """What inroad-agents answers. Anything else is treated as a failure."""

    card: dict[str, Any]
    done: bool
    question: IntakeQuestionOut | None = None
    outcome: Literal["confident", "assumed", "options"] | None = None
    journey: JourneyKey | None = None
    label: str = ""
    reason: str = ""
    details: IntakeDetailsOut = Field(default_factory=IntakeDetailsOut)
    options: list[IntakeOptionOut] = Field(default_factory=list)


async def _facts(
    db: AsyncSession, draft: OnboardingDraft, *, user_id: UUID
) -> list[dict[str, str]]:
    """Role, company and location from the draft, and the latest title and skills from the
    resume, each with how sure we are. Never links or contact details."""
    presented = drafts.present(draft)
    facts: list[dict[str, str]] = []
    for row in presented.rows:
        label = _ROW_LABELS.get(row.key)
        if label and row.value:
            facts.append({"label": label, "value": row.value[:200], "basis": row.basis})
    profile = await profiles_db.get_profile_by_user_id(db, user_id=user_id)
    if profile is not None and profile.resume_parsed_json:
        resume = ResumeParseResult.model_validate(profile.resume_parsed_json)
        latest = next((w.title for w in resume.work_history if w.title), None)
        if latest:
            facts.append({"label": "Latest title", "value": latest[:200], "basis": "verified"})
        if resume.skills:
            skills = ", ".join(resume.skills[:_MAX_SKILLS])[:200]
            facts.append({"label": "Skills", "value": skills, "basis": "verified"})
    return facts[:12]


def _from_state(state: dict[str, Any]) -> IntakeTurnOut:
    card = state.get("card")
    result, question = state.get("result"), state.get("question")
    ended = IntakeResultOut(**result) if result else None
    return IntakeTurnOut(
        done=ended is not None,
        question=IntakeQuestionOut(**question) if question else None,
        outcome=ended.outcome if ended else None,
        journey=ended.journey if ended else None,
        label=ended.label if ended else "",
        reason=ended.reason if ended else "",
        details=ended.details if ended else IntakeDetailsOut(),
        options=ended.options if ended else [],
        card=intake_state.public_card(card),
        questions=intake_state.questions_asked(card),
    )


async def _allowed(draft: OnboardingDraft, *, user_id: UUID) -> bool:
    if draft.intake_turns >= settings.intake_max_turns_per_session:
        return False
    try:
        await enforce(ONBOARDING_INTAKE_PER_USER, str(user_id))
        if draft.intake is None:
            await enforce(ONBOARDING_INTAKE_SESSION_PER_USER, str(user_id))
    except AppError:
        return False
    return True


async def _ask_agents(
    state: dict[str, Any], body: IntakeTurnIn, facts: list[dict[str, str]]
) -> _AgentsTurn | None:
    pending = state.get("question") or {}
    payload = {
        "card": state.get("card") or {},
        "answer": body.answer,
        "question": str(pending.get("text") or body.question)[:300],
        "facts": facts,
    }
    try:
        response = await agents_client.call(
            "POST", "/v1/intake/turn", scope="plans:read", json=payload, intake=True
        )
        if response.status_code != 200:
            return None
        return _AgentsTurn.model_validate(response.json())
    except (AppError, ValidationError, ValueError) as exc:
        logger.info("onboarding intake: agents gave no answer (%s)", type(exc).__name__)
        return None


def _ending(turn: _AgentsTurn) -> dict[str, Any] | None:
    if not turn.done or turn.outcome is None:
        return None
    return IntakeResultOut(
        outcome=turn.outcome,
        journey=turn.journey,
        label=turn.label,
        reason=turn.reason,
        details=turn.details,
        options=turn.options,
    ).model_dump(mode="json", exclude_none=True)


async def turn(db: AsyncSession, *, user_id: UUID, body: IntakeTurnIn) -> IntakeTurnOut:
    fallback = IntakeTurnOut(fallback=True)
    if not settings.intake_enabled or not agents_client.reachable():
        return fallback
    draft = await drafts.live_draft(db, user_id=user_id)
    if draft is None:
        return fallback
    state = draft.intake or {}
    if body.restart and state:
        # The old ending no longer matches the person's words, even if this turn fails.
        state = {}
        await drafts_db.save_edits(db, user_id=user_id, values={"intake": state})
    # A finished conversation answers again from what it stored, without a model call.
    if state.get("result"):
        return _from_state(state)
    if not await _allowed(draft, user_id=user_id):
        return fallback

    facts = await _facts(db, draft, user_id=user_id)
    if draft.intake is None:
        # Marks the conversation as counted, so a retry after a failure is not a new one.
        await drafts_db.save_edits(db, user_id=user_id, values={"intake": {}})
    answered = await _ask_agents(state, body, facts)
    if answered is None:
        return fallback

    state = {
        "card": answered.card,
        "question": answered.question.model_dump(mode="json") if answered.question else None,
        "result": _ending(answered),
        "answers": [*state.get("answers", []), body.answer],
    }
    await drafts_db.save_edits(
        db, user_id=user_id, values={"intake": state, "intake_turns": draft.intake_turns + 1}
    )
    return _from_state(state)
