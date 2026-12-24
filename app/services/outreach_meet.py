"""Outreach to a person a meet people search found: no company. The first
message is written by outreach_writer from the evidence pack; this builds the
sender's side of it."""

from __future__ import annotations

from typing import Any

from app.core.errors import AppError
from app.models.person import Person
from app.models.profile import Profile
from app.schemas.resume import ResumeParseResult

_MAX_SKILLS = 12
_MAX_EVIDENCE = 3

NO_PERSON_CONTEXT = AppError(
    "person_context_missing",
    "Not enough is known about this person to write to them. Search again to find more.",
    status_code=409,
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
    meeting = _line("Who they want to meet", wants.get("who")) + _line(
        "Why they want to meet them", wants.get("why")
    )
    return _section("Sender", body.strip()) + _section(
        "What the sender wants from the meeting", meeting.strip()
    )
