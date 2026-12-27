"""Outreach to a person a meet people search found: no company. The first
message is written by outreach_writer from the evidence pack; this builds the
sender's side of it."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.goals import db as goals_db
from app.models.person import Person
from app.models.profile import Profile
from app.schemas.resume import ResumeParseResult
from app.services.connectors import enrichment

_MAX_SKILLS = 12
_MAX_EVIDENCE = 3

NO_PERSON_CONTEXT = AppError(
    "person_context_missing",
    "Not enough is known about this person to write to them. Search again to find more.",
    status_code=409,
)


def _no_email_text(person: Person, providers: list[str]) -> str:
    if not providers:
        return (
            f"We found no public email for {person.name}. Connect Apollo or Hunter and we can "
            "look there too. They do not have everyone."
        )
    named = " or ".join(p.capitalize() for p in providers)
    # A bounced address was found, not missed: they can still be looked up.
    if person.email is None and person.email_checked_at is not None:
        return f"{named} has no email for {person.name}."
    return f"We can look in {named}. It may not have {person.name}."


async def ensure_email(db: AsyncSession, *, user_id: UUID, goal_id: UUID, person: Person) -> None:
    """People found by a people search (meet people and general goals): no usable
    email, no message. Other journeys are not checked here. Raised before any model call."""
    bounced = "bounced" in (person.email_status, person.outcome)
    if person.email and not bounced:
        return
    goal = await goals_db.get_goal(db, user_id=user_id, goal_id=goal_id)
    if goal is None or goal.journey not in ("meet_people", "general"):
        return
    credentials = await enrichment.resolve_credentials(db, user_id=user_id)
    raise AppError(
        "person_has_no_email", _no_email_text(person, sorted(credentials)), status_code=409
    )


def _section(title: str, body: str) -> str:
    return f"## {title}\n{body}\n\n" if body else ""


def _line(label: str, value: object) -> str:
    return f"{label}: {value}\n" if value else ""


def _evidence(person: Person) -> str:
    checks = [c for c in (person.fit_breakdown or []) if isinstance(c, dict)]
    found = [str(c["evidence"]) for c in checks if c.get("evidence")]
    return "; ".join(found[:_MAX_EVIDENCE])


def sender_name(profile: Profile) -> str:
    return " ".join(filter(None, [profile.first_name, profile.last_name]))


def sender_sections(profile: Profile, intent: dict[str, Any] | None) -> str:
    resume = ResumeParseResult.model_validate(profile.resume_parsed_json or {})
    wants = intent or {}
    body = (
        _line("Location", profile.location)
        + _line("Summary", resume.summary)
        + _line("Skills", ", ".join(resume.skills[:_MAX_SKILLS]))
    )
    meeting = (
        # A general goal says only what the person wants.
        _line("What they want", wants.get("what"))
        + _line("Who they want to meet", wants.get("who"))
        + _line("Why they want to meet them", wants.get("why"))
    )
    return _section("Sender", body.strip()) + _section(
        "What the sender wants from the meeting", meeting.strip()
    )
