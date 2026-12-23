"""The intake conversation as kept on the draft and as shown to the browser. The
card holds the person's own quotes; they stay on the server."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from app.schemas.onboarding import (
    IntakeCardOut,
    IntakeFactOut,
    IntakeQuestionOut,
    IntakeResultOut,
    IntakeSlotOut,
)


def public_card(card: dict[str, Any] | None) -> IntakeCardOut | None:
    """The agents card without quotes. None when there is no card or it is unreadable."""
    if not card:
        return None
    try:
        slots = {
            name: IntakeSlotOut(value=slot["value"], basis=slot["basis"])
            for name, slot in (card.get("slots") or {}).items()
        }
        facts = [IntakeFactOut(**fact) for fact in card.get("facts") or []]
        return IntakeCardOut(slots=slots, facts=facts)
    except (KeyError, TypeError, ValidationError):
        return None


def questions_asked(card: dict[str, Any] | None) -> int:
    return len((card or {}).get("asked") or [])


def resume_fields(state: dict[str, Any] | None) -> dict[str, Any]:
    """The draft's intake fields, for the draft route, so a refresh resumes the talk."""
    if not state:
        return {}
    card = state.get("card")
    question, result = state.get("question"), state.get("result")
    try:
        return {
            "intake": public_card(card),
            "intake_question": IntakeQuestionOut(**question) if question else None,
            "intake_result": IntakeResultOut(**result) if result else None,
            "intake_questions": questions_asked(card),
            "intake_answers": state.get("answers") or [],
        }
    except (TypeError, ValidationError):
        return {}
