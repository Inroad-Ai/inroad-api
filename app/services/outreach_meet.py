"""Outreach to a person a meet people search found: no company, so the draft
is written from why they were picked, what their public page says, and what
the sender wants from the meeting."""

from __future__ import annotations

from typing import Any

from app.core.errors import AppError
from app.models.person import Person
from app.models.profile import Profile
from app.schemas.resume import ResumeParseResult

LINKEDIN_MAX_CHARS = 600
_MAX_SKILLS = 12
_MAX_EVIDENCE = 3

NO_PERSON_CONTEXT = AppError(
    "person_context_missing",
    "Not enough is known about this person to write to them. Search again to find more.",
    status_code=409,
)

PROMPT = (
    "Write two short messages from the sender to a person they want to meet: one "
    "email, one LinkedIn DM. The sender found this person on a public page and "
    "wants a conversation, advice or a pointer. Never imply the sender knows "
    "them, has worked with them, or has experience their background does not "
    "show.\n\n"
    "Rules:\n"
    "- Open on one specific, true fact about the person, taken from 'Why the "
    "sender picked them' or 'What their public page says'. Never open with a "
    "generic compliment or 'I've been following your work'. Never add a fact "
    "that is not in the input.\n"
    "- Say in one sentence why the sender wants to meet them, using what the "
    "sender wants from the meeting.\n"
    "- Ask for one small thing: a short call, a reply, or a pointer to the right "
    "person. Never ask for a job or money.\n"
    "- Address the person by first name. Write like one person to another, plain "
    "and direct. No 'I hope this finds you well,' 'I am reaching out because,' "
    "'leverage,' 'synergy,' 'passionate about,' 'excited to,' 'game-changing.' "
    "No exclamation points. No em-dashes.\n"
    "- email_subject: under 60 characters, specific to this person. Not "
    "clickbait.\n"
    "- email_body: 50 to 80 words. Open with 'Hi <first name>,' on its own line, "
    "then a blank line. Close with 'Regards,' on its own line, the sender's full "
    "name directly after it, nothing more (no title, no phone number, no "
    "links).\n"
    f"- linkedin_message: under {LINKEDIN_MAX_CHARS} characters, no subject line, "
    "no sign-off. Same hook as the email, shorter, not a copy of it.\n\n"
    "{sections}"
)


def _section(title: str, body: str) -> str:
    return f"## {title}\n{body}\n\n" if body else ""


def _line(label: str, value: object) -> str:
    return f"{label}: {value}\n" if value else ""


def _evidence(person: Person) -> str:
    checks = [c for c in (person.fit_breakdown or []) if isinstance(c, dict)]
    found = [str(c["evidence"]) for c in checks if c.get("evidence")]
    return "; ".join(found[:_MAX_EVIDENCE])


def _person_section(person: Person) -> str:
    evidence = _evidence(person)
    if not (person.why or evidence):
        raise NO_PERSON_CONTEXT
    body = (
        _line("Name", person.name)
        + _line("Title", person.title)
        + _line("Organisation", person.org_name)
        + _line("Place", person.location)
        + _line("Why the sender picked them", person.why)
        + _line("What their public page says", evidence)
        + _line("Public page", person.source_url)
    )
    return _section("Person you are writing to", body.strip())


def _sender_section(profile: Profile, intent: dict[str, Any] | None) -> str:
    resume = ResumeParseResult.model_validate(profile.resume_parsed_json or {})
    wants = intent or {}
    body = (
        _line("Name", " ".join(filter(None, [profile.first_name, profile.last_name])))
        + _line("Location", profile.location)
        + _line("Summary", resume.summary)
        + _line("Skills", ", ".join(resume.skills[:_MAX_SKILLS]))
    )
    meeting = _line("Who they want to meet", wants.get("who")) + _line(
        "Why they want to meet them", wants.get("why")
    )
    return _section("Sender", body.strip()) + _section(
        "What the sender wants from the meeting", meeting.strip()
    )


def build_sections(*, person: Person, profile: Profile, intent: dict[str, Any] | None) -> str:
    return (_person_section(person) + _sender_section(profile, intent)).strip()
