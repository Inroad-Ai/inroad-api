from __future__ import annotations

import logging

from app.core.errors import AppError
from app.core.llm.base import BaseLLMProvider
from app.outreach_evidence.schemas import EvidencePack
from app.outreach_writer import channels, checker
from app.outreach_writer.angles import choose_angle
from app.outreach_writer.prompt import facts_section, instructions, user_message
from app.outreach_writer.purpose import Purpose
from app.outreach_writer.schemas import WriterAnswer
from app.schemas.outreach import DraftedOutreach

logger = logging.getLogger(__name__)

MAX_TRIES = 3

NOT_USABLE = AppError(
    "draft_not_usable",
    "We could not write a message that sticks to what we know about this person. Try again.",
    status_code=422,
)


def render(answer: WriterAnswer, *, person_name: str, sender_name: str) -> DraftedOutreach:
    """A checked message as both channels, greeting and sign-off added."""
    first_name = person_name.split()[0] if person_name.split() else person_name
    return DraftedOutreach(
        email_subject=answer.subject,
        email_body=channels.email_body(
            first_name=first_name, sender_name=sender_name, message=answer.message
        ),
        linkedin_message=channels.linkedin_message(first_name=first_name, message=answer.message),
    )


async def compose_message(
    provider: BaseLLMProvider,
    *,
    purpose: Purpose,
    pack: EvidencePack,
    person_name: str,
    org: str | None,
    sender_name: str,
    sender_context: str,
    style: str = "",
    step: int = 0,
    earlier: str = "",
    job: str = "",
) -> DraftedOutreach:
    """One message core, checked in code and repaired with the reason up to
    MAX_TRIES times, then rendered for each channel. Raises rather than
    returning a draft that breaks the rules. `step` above 0 writes a follow-up
    to the `earlier` messages. `job` is the open job the message must name."""
    rules = instructions(purpose=purpose, angle=choose_angle(pack), step=step)
    base = user_message(
        facts=facts_section(person_name, org, pack),
        sender=f"{sender_context}\n\n{style}".strip(),
        earlier=earlier if step else "",
    )
    note = ""
    for _ in range(MAX_TRIES):
        answer = checker.tidy(
            await provider.generate_structured(base + note, WriterAnswer, instructions=rules)
        )
        reason = checker.check(
            answer,
            pack,
            known=sender_context,
            person_name=person_name,
            org=org or "",
            job=job,
        )
        if reason is None:
            return render(answer, person_name=person_name, sender_name=sender_name)
        logger.warning("outreach draft rejected: %s", reason)
        note = checker.retry_note(reason)
    raise NOT_USABLE
