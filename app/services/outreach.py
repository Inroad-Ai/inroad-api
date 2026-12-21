"""Drafting an email and a LinkedIn DM for one person, from that person's
company dossier and the sender's own profile. One LLM call, both channels.

The model call runs on the arq worker, not in the request:
start_outreach_draft_run checks the cheap preconditions and queues
draft_outreach_job, which calls draft_outreach here. Callers poll
get_outreach_draft_run for the result.
"""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.llm.base import BaseLLMProvider, LLMInvalidResponseError
from app.db import companies as companies_db
from app.db import outreach as outreach_db
from app.db import pipeline_run as pipeline_run_db
from app.db import pipeline_step as pipeline_step_db
from app.goals import db as goals_db
from app.goals import runs as goal_runs
from app.models.company import Company
from app.models.outreach_draft import OutreachDraft
from app.models.person import Person
from app.models.pipeline_run import PipelineRun
from app.models.profile import Profile
from app.outreach_evidence import service as evidence_service
from app.outreach_evidence.schemas import EvidenceStatus
from app.outreach_writer.compose import compose_first_message
from app.schemas.career_arc import CareerArcDocument
from app.schemas.dossier import CompanyProfile
from app.schemas.outreach import (
    DraftedOutreach,
    OutreachChannel,
    OutreachDraftEdit,
    OutreachDraftOut,
    OutreachDraftRunResult,
    WaitingDraft,
)
from app.schemas.pipeline import RunStep
from app.schemas.resume import ResumeParseResult
from app.services import outreach_founder, outreach_meet, people_records
from app.services import profile as profile_service
from app.services import settings as settings_service
from app.services.career_arc_relevance import choose_stories, strengths_proved_by

_DRAFT_KIND = "outreach_draft"
DRAFT_STEP_NAME = "draft_outreach"

_PERSON_NOT_FOUND = AppError("person_not_found", "Person not found", status_code=404)
_RUN_NOT_FOUND = AppError(
    "outreach_draft_run_not_found", "Outreach draft run not found", status_code=404
)
_DRAFT_NOT_FOUND = AppError(
    "outreach_draft_not_found", "No draft for that channel", status_code=404
)
_NO_COMPANY_CONTEXT = AppError(
    "company_context_missing",
    "Not enough research on this company to draft from. Re-run its research first.",
    status_code=409,
)
_FOLLOW_UP_LIMIT_REACHED = AppError(
    "follow_up_limit_reached",
    "This sequence has no more follow-ups at your current cadence. Change it in Settings.",
    status_code=400,
)
_PREVIOUS_FOLLOW_UP_MISSING = AppError(
    "previous_follow_up_missing", "Draft the previous follow-up first", status_code=409
)

_LINKEDIN_MAX_CHARS = 600
# Added to an AI-drafted email that lacks it; the user may delete it.
OPT_OUT_LINE = "If this is not relevant, tell me and I won't write again."
_SIMILAR_AT = 0.9
_SIMILAR_TO_LAST = 10

# Enough of the sender's history to ground one specific connection, not the
# whole resume: a longer prompt buys nothing here and the model picks worse
# details when given twenty of them.
_MAX_WORK_HISTORY = 3
_MAX_PROJECTS = 2
_MAX_SKILLS = 20
_MAX_ROLES = 8
_MAX_DESCRIPTION_CHARS = 400
_MAX_CAREER_STORIES = 3
_MAX_PRINCIPLE_CHARS = 200
_MAX_STRENGTHS_SHOWN = 3

_PROMPT = (
    "Write two outreach messages from the sender to the person below: one "
    "email, one LinkedIn DM. Never imply the sender has experience their "
    "background doesn't show.\n\n"
    "Rules:\n"
    "- Open on the strongest specific, true detail available, in this "
    "order: why_reach_out_now, then biggest_challenge, then a specific "
    "detail from tech_stack or the role itself. Never open with a generic "
    "compliment about the mission or 'I've been following your work'. If "
    "none of those fields are populated, use whatever single concrete "
    "fact the input does give you rather than writing something "
    "generic.\n"
    "- Connect one concrete thing from the sender's background to "
    "something this company actually needs (an open role, the tech stack, "
    "the challenge listed). One connection made well, not a list of "
    "everything the sender has done.\n"
    "- If the sender's career stories are given, prefer them over the recent "
    "work and projects: make the one that fits best the sender's concrete "
    "connection, one sentence naming what they did and its result, in the "
    "story's own words. Use at most one, and skip them only if none relates "
    "to the company. Never add a detail or number the story does not "
    "contain.\n"
    "- Address the person by first name. Pitch to who they are: a founder "
    "cares about the problem being solved, a recruiter cares about role "
    "fit, an engineer cares about the work itself.\n"
    "- Ask for one small, concrete next step: a short call, a reply, a "
    "pointer to the right person. Never ask for a job outright.\n"
    "- Write like one person emailing another. Direct and plain. No 'I "
    "hope this finds you well,' 'I am reaching out because,' 'leverage,' "
    "'synergy,' 'passionate about,' 'excited to,' 'game-changing.' No "
    "exclamation points. No em-dashes.\n"
    "- email_subject: under 60 characters, specific to this company. Not "
    "'Application for...' and not clickbait.\n"
    "- email_body: 60 to 90 words. Open with 'Hi <first name>,' on its "
    "own line, then a blank line. Close with 'Regards,' on its own line, "
    "the sender's full name directly after it, nothing more (no title, no "
    "phone number, no links).\n"
    f"- linkedin_message: under {_LINKEDIN_MAX_CHARS} characters, no "
    "subject line, no sign-off, since LinkedIn already shows who sent it. "
    "Same hook as the email, shorter, not a copy of it.\n\n"
    "{sections}"
)

_FOUNDER_PROMPT = (
    "Write two outreach messages from a founder to a possible customer: one "
    "email, one LinkedIn DM. The founder sells the product below; the "
    "person may buy it or point to who would. Never claim a customer, a "
    "result or a feature the product section does not state.\n\n"
    "Rules:\n"
    "- Open on one specific, true detail about their company from the "
    "input (what they do, a challenge, a recent change). Never open with a "
    "generic compliment.\n"
    "- In one or two sentences, connect what the product does to that "
    "detail: the problem it would take off their plate.\n"
    "- Ask for one small, concrete next step: a 15-minute call, a reply, "
    "or a pointer to whoever owns this. Never a hard sell.\n"
    "- Write like one person emailing another. Direct and plain. No 'I "
    "hope this finds you well,' 'I am reaching out because,' 'leverage,' "
    "'synergy,' 'game-changing,' 'revolutionize.' No exclamation points. "
    "No em-dashes.\n"
    "- email_subject: under 60 characters, specific to this company.\n"
    "- email_body: 60 to 100 words. Open with 'Hi <first name>,' on its "
    "own line, then a blank line. Close with 'Regards,' on its own line, "
    "the sender's full name directly after it, nothing more.\n"
    f"- linkedin_message: under {_LINKEDIN_MAX_CHARS} characters, no "
    "subject line, no sign-off. Same hook as the email, shorter.\n\n"
    "{sections}"
)

_FOLLOW_UP_PROMPT = (
    "Write the next messages in an ongoing outreach sequence: one "
    "follow-up email, one follow-up LinkedIn DM, continuing after the "
    "earlier messages below. This is follow-up #{step}.\n\n"
    "Rules:\n"
    "- Do not reintroduce the sender or repeat the original pitch. Assume "
    "the person already read the earlier messages.\n"
    "- Reference the earlier outreach in one clause, not a recap, then add "
    "one new, small reason to reply: a different angle, a relevant "
    "update, or a direct nudge.\n"
    "- Escalate naturally as the sequence goes on: later follow-ups can be "
    "shorter and more direct, never more apologetic or more desperate.\n"
    "- Keep the same tone and addressee as the earlier messages.\n"
    "- Ask for one small, concrete next step, same as before.\n"
    "- Write like one person emailing another. Direct and plain. No 'I "
    "hope this finds you well,' 'just following up,' 'circling back,' "
    "'leverage,' 'synergy,' 'passionate about,' 'excited to,' "
    "'game-changing.' No exclamation points. No em-dashes.\n"
    "- email_subject: under 60 characters, distinct from every earlier "
    "subject in this sequence.\n"
    "- email_body: 25 to 50 words, shorter than the previous email. Open "
    "with 'Hi <first name>,' on its own line, then a blank line. Close "
    "with 'Regards,' on its own line, the sender's full name directly "
    "after it, nothing more.\n"
    f"- linkedin_message: under {_LINKEDIN_MAX_CHARS} characters, shorter "
    "than the previous LinkedIn message, no subject line, no sign-off.\n\n"
    "{sections}"
)


def _section(title: str, body: str) -> str:
    return f"## {title}\n{body}\n\n" if body else ""


def _line(label: str, value: object) -> str:
    return f"{label}: {value}\n" if value else ""


def _company_section(company: Company) -> str:
    profile = CompanyProfile.model_validate(company.profile_json or {})
    body = (
        _line("Name", company.homepage_title or company.domain)
        + _line("Domain", company.domain)
        + _line("What it does", profile.what_it_does or company.homepage_description)
        + _line("Problem it solves", profile.problem_solved)
        + _line("Funding", profile.funding)
        + _line("Team size", profile.company_size)
        + _line("Current challenge", profile.biggest_challenge)
        + _line("Tech stack", ", ".join(profile.tech_stack))
        + _line("Why reach out now", profile.why_reach_out_now)
        + _line("Open roles", ", ".join(company.sample_roles[:_MAX_ROLES]))
    )
    # Domain alone is not something to personalize on, and a draft written
    # from it would be the generic outreach this product exists to avoid.
    has_substance = any(
        line for line in body.splitlines() if not line.startswith(("Name:", "Domain:"))
    )
    if not has_substance:
        raise _NO_COMPANY_CONTEXT
    return _section("Company", body.strip())


def _person_section(person: Person) -> str:
    body = (
        _line("Name", person.name)
        + _line("Title", person.title)
        + _line("Role at the company", person.role_category.replace("_", " "))
    )
    return _section("Person you are writing to", body.strip())


def _work_history(resume: ResumeParseResult) -> str:
    entries = []
    for entry in resume.work_history[:_MAX_WORK_HISTORY]:
        dates = " to ".join(filter(None, [entry.start_date, entry.end_date]))
        header = " at ".join(filter(None, [entry.title, entry.company]))
        description = (entry.description or "")[:_MAX_DESCRIPTION_CHARS]
        entries.append(f"- {header} ({dates})\n  {description}".rstrip())
    return "\n".join(entries)


def _projects(resume: ResumeParseResult) -> str:
    entries = []
    for project in resume.projects[:_MAX_PROJECTS]:
        description = (project.description or "")[:_MAX_DESCRIPTION_CHARS]
        # name is optional on a parsed resume, and an f-string would put the
        # literal "None" in front of the model.
        label = ": ".join(filter(None, [project.name, description]))
        if label:
            entries.append(f"- {label}")
    return "\n".join(entries)


def _company_context(company: Company) -> str:
    profile = CompanyProfile.model_validate(company.profile_json or {})
    return " ".join(
        filter(
            None,
            [
                profile.what_it_does,
                profile.problem_solved,
                profile.biggest_challenge,
                profile.why_reach_out_now,
                *profile.tech_stack,
                *company.sample_roles[:_MAX_ROLES],
            ],
        )
    )


def _career_stories(profile: Profile, company: Company) -> str:
    if not profile.career_arc_parsed_json:
        return ""
    document = CareerArcDocument.model_validate(profile.career_arc_parsed_json)
    entries = []
    chosen = choose_stories(document, _company_context(company), limit=_MAX_CAREER_STORIES)
    for role, story in chosen:
        where = " at ".join(filter(None, [role.role, role.organization]))
        lines = [f"- {', '.join(filter(None, [story.title, where]))}"]
        for label, value in (
            ("Did", story.actions),
            ("Trade-off", story.trade_offs),
            ("Result", story.outcome),
            ("Limit", story.limits),
        ):
            if value:
                lines.append(f"  {label}: {value[:_MAX_DESCRIPTION_CHARS]}")
        entries.append("\n".join(lines))
    if not entries:
        return ""
    how = "; ".join(principle[:_MAX_PRINCIPLE_CHARS] for principle in document.principles[:3])
    proved = strengths_proved_by(document, [story for _, story in chosen])[:_MAX_STRENGTHS_SHOWN]
    strengths = "; ".join(
        f"{s.skill}: {s.how_it_shows[:_MAX_PRINCIPLE_CHARS]}" if s.how_it_shows else s.skill
        for s in proved
    )
    return (
        "\n".join(entries)
        + (f"\nStrengths these stories show: {strengths}" if strengths else "")
        + (f"\nHow the sender works: {how}" if how else "")
    )


def _sender_section(profile: Profile, company: Company) -> str:
    resume = ResumeParseResult.model_validate(profile.resume_parsed_json or {})
    body = (
        _line("Name", f"{profile.first_name} {profile.last_name}")
        + _line("Location", profile.location)
        + _line("Looking for", ", ".join(profile.target_roles))
        + _line("Work preference", ", ".join(profile.work_preference))
        + _line("Summary", resume.summary)
        + _line("Skills", ", ".join(resume.skills[:_MAX_SKILLS]))
    )
    return (
        _section("Sender", body.strip())
        + _section("Sender's career stories", _career_stories(profile, company))
        + _section("Sender's recent work", _work_history(resume))
        + _section("Sender's projects", _projects(resume))
    )


def _build_sections(*, person: Person, company: Company, profile: Profile) -> str:
    return (
        _company_section(company) + _person_section(person) + _sender_section(profile, company)
    ).strip()


def _build_founder_sections(
    *, person: Person, company: Company, profile: Profile, intent: dict[str, Any] | None
) -> str:
    """A founder sells a product: the product goes in, the sender's CV does not."""
    product = (intent or {}).get("product") or {}
    features = [str(f) for f in product.get("features") or []][:5]
    body = (
        _line("Name", product.get("name"))
        + _line("One line", product.get("one_liner"))
        + _line("What it does", str(product.get("description") or "")[:_MAX_DESCRIPTION_CHARS])
        + _line("Features", ", ".join(features) if features else None)
        + _line("Sender's name", " ".join(filter(None, [profile.first_name, profile.last_name])))
    )
    return (
        _company_section(company) + _person_section(person) + _section("Product", body.strip())
    ).strip()


def _prior_section(prior: list[OutreachDraft]) -> str:
    """Every earlier step in the sequence, oldest first, both channels
    together - what the follow-up prompt escalates from."""
    steps: dict[int, dict[str, OutreachDraft]] = {}
    for draft in prior:
        steps.setdefault(draft.sequence_index, {})[draft.channel] = draft

    parts = []
    for step in sorted(steps):
        label = "Initial message" if step == 0 else f"Follow-up {step}"
        email = steps[step].get(OutreachChannel.email.value)
        linkedin = steps[step].get(OutreachChannel.linkedin.value)
        body = (
            _line("Email subject", email.subject if email else None)
            + _line("Email body", email.body if email else None)
            + _line("LinkedIn message", linkedin.body if linkedin else None)
        )
        parts.append(_section(label, body.strip()))
    return "".join(parts)


def with_opt_out(body: str) -> str:
    if "won't write again" in body.lower() or "will not write again" in body.lower():
        return body
    return f"{body.rstrip()}\n\n{OPT_OUT_LINE}"


def _shingles(text: str) -> set[tuple[str, ...]]:
    words = re.findall(r"[^\W_]+", text.lower())
    return {tuple(words[i : i + 5]) for i in range(len(words) - 4)}


def similarity(a: str, b: str) -> float:
    """Jaccard similarity of word 5-grams."""
    left, right = _shingles(a), _shingles(b)
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


async def draft_warnings(db: AsyncSession, *, user_id: UUID, draft: OutreachDraft) -> list[str]:
    """A warning only: an email that reads almost like one already sent."""
    if draft.channel != OutreachChannel.email.value:
        return []
    sent = await outreach_db.recent_sent_bodies(
        db, user_id=user_id, exclude_id=draft.id, limit=_SIMILAR_TO_LAST
    )
    if any(similarity(draft.body, body) >= _SIMILAR_AT for body in sent):
        return ["message_too_similar"]
    return []


def _validate(drafted: DraftedOutreach | outreach_founder.FounderDrafted) -> DraftedOutreach:
    """Structured output that parsed is not the same as output worth
    showing: a blank field validates against the schema and renders as an
    empty draft section."""
    stripped = DraftedOutreach(
        # Collapsed, not just stripped: a subject is an email header, and a
        # linefeed in one is rejected outright further down the line.
        email_subject=" ".join(drafted.email_subject.split()),
        email_body=drafted.email_body.strip(),
        linkedin_message=drafted.linkedin_message.strip(),
    )
    empty = [field for field, value in stripped if not value]
    if empty:
        raise LLMInvalidResponseError(
            "Model returned an empty outreach field", details={"fields": empty}
        )
    return stripped


async def _generate(
    provider: BaseLLMProvider,
    prompt: str,
    facts: outreach_founder.FounderFacts | None,
    also_known: str,
) -> DraftedOutreach:
    """A customer draft is checked in code and tried again with the reason. If
    it still breaks the rules it fails and nothing is saved."""
    if facts is None:
        return _validate(await provider.generate_structured(prompt, DraftedOutreach))
    note = ""
    for _ in range(outreach_founder.MAX_TRIES):
        answer = await provider.generate_structured(prompt + note, outreach_founder.FounderDrafted)
        drafted = _validate(outreach_founder.tidy(answer))
        reason = outreach_founder.check(drafted, facts, also_known=also_known)
        if reason is None:
            return drafted
        note = outreach_founder.retry_note(reason)
    raise outreach_founder.NOT_USABLE


async def _ensure_can_draft(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID, sequence_index: int
) -> tuple[Person, list[OutreachDraft]]:
    """The cheap, non-model preconditions: the person exists and is open to
    outreach, and a follow-up is only draftable once the step before it
    exists for both channels. Returns the person and the earlier drafts a
    follow-up builds on. Runs at enqueue time (for an immediate error) and
    again in the job."""
    person = await people_records.get_person(
        db, user_id=user_id, person_id=person_id, goal_id=goal_id
    )
    people_records.ensure_outreach_open(person)

    if sequence_index == 0:
        return person, []

    user_settings = await settings_service.get_settings(db, user_id=user_id)
    if sequence_index > user_settings.max_sequence_index:
        raise _FOLLOW_UP_LIMIT_REACHED
    existing = await outreach_db.list_drafts(
        db, user_id=user_id, person_id=person_id, goal_id=goal_id
    )
    prior = [draft for draft in existing if draft.sequence_index < sequence_index]
    previous_step_channels = {
        draft.channel for draft in prior if draft.sequence_index == sequence_index - 1
    }
    required_channels = {OutreachChannel.email.value, OutreachChannel.linkedin.value}
    if not required_channels <= previous_step_channels:
        raise _PREVIOUS_FOLLOW_UP_MISSING
    return person, prior


async def _meet_first_message(
    db: AsyncSession,
    provider: BaseLLMProvider,
    *,
    user_id: UUID,
    goal_id: UUID,
    person: Person,
    profile: Profile,
    intent: dict[str, Any] | None,
) -> DraftedOutreach:
    pack = await evidence_service.get_evidence_pack(
        db, user_id=user_id, goal_id=goal_id, person_id=person.id
    )
    if pack.status is EvidenceStatus.needs_context:
        raise outreach_meet.NO_PERSON_CONTEXT
    return await compose_first_message(
        provider,
        pack=pack,
        person_name=person.name,
        org=person.org_name,
        sender_name=outreach_meet.sender_name(profile),
        sender_context=outreach_meet.sender_sections(profile, intent),
    )


async def draft_outreach(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    provider: BaseLLMProvider,
    sequence_index: int = 0,
) -> list[OutreachDraft]:
    """Both channels, drafted together and saved over whatever was at this
    sequence position. Raises rather than returning a partial set: a page
    showing one of the two sections filled would read as a product
    decision, not a failure.

    sequence_index 0 is the initial message. Anything higher is a
    follow-up, capped by the user's configured cadence and only draftable
    once the step before it exists for both channels - follow-ups draft in
    order, one at a time, on demand.
    """
    person, prior = await _ensure_can_draft(
        db, user_id=user_id, person_id=person_id, sequence_index=sequence_index, goal_id=goal_id
    )

    profile = await profile_service.get_profile(db, user_id=user_id)
    goal = await goals_db.get_goal(db, user_id=user_id, goal_id=goal_id)
    founder = goal is not None and goal.journey == "founder"
    facts = (
        await outreach_founder.facts_for(
            db, user_id=user_id, goal_id=goal_id, person=person, profile=profile
        )
        if founder
        else None
    )
    also_known = ""
    prompt = ""
    drafted: DraftedOutreach | None = None
    if facts is not None:
        sections = outreach_founder.sections(facts)
        also_known = _prior_section(prior)
        prompt = (
            outreach_founder.PROMPT.format(greeting=facts.greeting, sections=sections)
            if sequence_index == 0
            else _FOLLOW_UP_PROMPT.format(
                step=sequence_index,
                sections=f"{sections}\n\n## Greeting\nStart the email with exactly: "
                f"{facts.greeting}\n\n{also_known}",
            )
        )
    elif person.company_id is None:
        if founder:
            raise outreach_founder.NO_FOUNDER_CONTEXT
        # A meet people person has no company: written from their public page.
        intent = goal.intent if goal else None
        if sequence_index == 0:
            drafted = await _meet_first_message(
                db,
                provider,
                user_id=user_id,
                goal_id=goal_id,
                person=person,
                profile=profile,
                intent=intent,
            )
        else:
            prompt = _FOLLOW_UP_PROMPT.format(
                step=sequence_index,
                sections=outreach_meet.build_sections(person=person, profile=profile, intent=intent)
                + _prior_section(prior),
            )
    else:
        company = await companies_db.get_company(
            db, user_id=user_id, company_id=person.company_id, goal_id=goal_id
        )
        if company is None:
            raise _PERSON_NOT_FOUND
        intent = goal.intent if goal else None
        if founder:
            from app.journeys.founder import service as founder_service

            product = await founder_service.brief_product(db, user_id=user_id, goal_id=goal_id)
            intent = product.intent if product else intent
        sections = (
            _build_founder_sections(person=person, company=company, profile=profile, intent=intent)
            if founder
            else _build_sections(person=person, company=company, profile=profile)
        )
        prompt = (
            (_FOUNDER_PROMPT if founder else _PROMPT).format(sections=sections)
            if sequence_index == 0
            else _FOLLOW_UP_PROMPT.format(
                step=sequence_index, sections=sections + _prior_section(prior)
            )
        )
    if drafted is None:
        drafted = await _generate(provider, prompt, facts, also_known)

    person = await people_records.get_person(
        db, user_id=user_id, person_id=person_id, for_update=True, goal_id=goal_id
    )
    people_records.ensure_outreach_open(person)

    return await outreach_db.upsert_drafts(
        db,
        user_id=user_id,
        person_id=person_id,
        drafts=[
            {
                "channel": OutreachChannel.email.value,
                "sequence_index": sequence_index,
                "subject": drafted.email_subject,
                "body": with_opt_out(drafted.email_body),
            },
            {
                "channel": OutreachChannel.linkedin.value,
                "sequence_index": sequence_index,
                "subject": None,
                "body": drafted.linkedin_message,
            },
        ],
        goal_id=goal_id,
    )


def _run_params(person_id: UUID, sequence_index: int) -> dict[str, Any]:
    return {"person_id": str(person_id), "sequence_index": sequence_index}


async def start_outreach_draft_run(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID, sequence_index: int = 0
) -> PipelineRun:
    """Checks the cheap preconditions now, so a bad request fails with an
    immediate 404/409/400, then hands the model call to the worker. A second
    click for the same person and position gets the run already in flight,
    so the model is never called twice for one draft."""
    await _ensure_can_draft(
        db, user_id=user_id, person_id=person_id, sequence_index=sequence_index, goal_id=goal_id
    )
    return await goal_runs.start_goal_run(
        db,
        user_id=user_id,
        goal_id=goal_id,
        kind=_DRAFT_KIND,
        params=_run_params(person_id, sequence_index),
        subject=f"{person_id}:{sequence_index}",
    )


async def _run_result(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID, run: PipelineRun
) -> OutreachDraftRunResult:
    drafts: list[OutreachDraft] = []
    if run.status == "completed":
        step = await pipeline_step_db.get_latest_step(
            db, pipeline_run_id=run.id, step_name=DRAFT_STEP_NAME
        )
        draft_ids = set((step.output or {}).get("draft_ids", [])) if step else set()
        rows = await outreach_db.list_drafts(
            db, user_id=user_id, person_id=person_id, goal_id=goal_id
        )
        drafts = [row for row in rows if str(row.id) in draft_ids]
    return OutreachDraftRunResult.model_validate(run).model_copy(
        update={
            "sequence_index": (run.params or {}).get("sequence_index", 0),
            "drafts": [OutreachDraftOut.model_validate(row) for row in drafts],
            "steps": await _run_steps(
                db, user_id=user_id, goal_id=goal_id, person_id=person_id, run=run
            ),
        }
    )


async def _run_steps(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID, run: PipelineRun
) -> list[RunStep]:
    """Read from the run and its step row: what the draft job has done so far."""
    step = await pipeline_step_db.get_latest_step(
        db, pipeline_run_id=run.id, step_name=DRAFT_STEP_NAME
    )
    if step is None:
        if run.status in ("pending", "running"):
            return [RunStep(label="Waiting for a free worker", state="running")]
        return []
    person = await people_records.get_person(
        db, user_id=user_id, person_id=person_id, goal_id=goal_id
    )
    company = await companies_db.get_company(
        db, user_id=user_id, company_id=person.company_id, goal_id=goal_id
    )
    who = ", ".join(filter(None, [person.name, person.title]))
    if company is not None:
        who = f"{who} at {company.homepage_title or company.domain}"
    state = {"completed": "done", "failed": "failed"}.get(run.status, "running")
    return [
        RunStep(label="Reading what we know about them", state="done", detail=who),
        RunStep(label="Writing the email and LinkedIn message", state=state),
    ]


async def get_outreach_draft_run(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID, run_id: UUID
) -> OutreachDraftRunResult:
    run = await pipeline_run_db.get_pipeline_run(
        db, user_id=user_id, run_id=run_id, goal_id=goal_id
    )
    # The run must be a draft run for this person, not just one of this
    # user's runs: otherwise a match run's id would read back as drafts.
    if (
        run is None
        or run.kind != _DRAFT_KIND
        or (run.params or {}).get("person_id") != str(person_id)
    ):
        raise _RUN_NOT_FOUND
    return await _run_result(db, user_id=user_id, person_id=person_id, run=run, goal_id=goal_id)


async def list_active_draft_runs(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID
) -> list[OutreachDraftRunResult]:
    """Draft runs still in flight for this person, so a page opened (or
    reloaded) mid-draft can pick up where the last one left off."""
    await people_records.get_person(db, user_id=user_id, person_id=person_id, goal_id=goal_id)
    runs = await pipeline_run_db.list_active_runs(
        db, user_id=user_id, goal_id=goal_id, kind=_DRAFT_KIND, params={"person_id": str(person_id)}
    )
    return [
        await _run_result(db, user_id=user_id, person_id=person_id, run=run, goal_id=goal_id)
        for run in runs
    ]


async def list_drafts(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID
) -> list[OutreachDraft]:
    await people_records.get_person(db, user_id=user_id, person_id=person_id, goal_id=goal_id)
    return await outreach_db.list_drafts(db, user_id=user_id, person_id=person_id, goal_id=goal_id)


async def save_draft_edit(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    channel: OutreachChannel,
    edit: OutreachDraftEdit,
    sequence_index: int = 0,
) -> OutreachDraft:
    """Only the fields the request actually carried are written: a PATCH
    that sends a body alone must not blank the subject it never mentioned."""
    person = await people_records.get_person(
        db, user_id=user_id, person_id=person_id, for_update=True, goal_id=goal_id
    )
    people_records.ensure_outreach_open(person)
    values: dict[str, object] = dict(edit.model_dump(exclude_unset=True))
    # A DM has no subject line, so one sent for that channel is ignored
    # rather than stored.
    if channel is not OutreachChannel.email:
        values.pop("subject", None)
    # An edit makes this a different email from the one that was sent, so
    # the send guard resets with it.
    values["sent_at"] = None
    # A scheduled send was for the text as it was; an edit takes it back.
    values["scheduled_for"] = None
    values["send_error"] = None
    values["send_claimed_at"] = None

    draft = await outreach_db.update_draft(
        db,
        user_id=user_id,
        person_id=person_id,
        channel=channel.value,
        sequence_index=sequence_index,
        values=values,
        goal_id=goal_id,
    )
    if draft is None:
        raise _DRAFT_NOT_FOUND
    return draft


async def waiting_for_review(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID
) -> list[WaitingDraft]:
    rows = await outreach_db.list_waiting(db, user_id=user_id, goal_id=goal_id)
    return [
        WaitingDraft(
            person_id=person.id,
            person_name=person.name,
            person_title=person.title,
            company_id=company.id if company else None,
            company_domain=company.domain if company else None,
            company_name=company.homepage_title if company else None,
            sequence_index=draft.sequence_index,
            subject=draft.subject,
            body=draft.body,
            created_at=draft.created_at,
        )
        for draft, person, company in rows
    ]
