"""Node: the whole profile in, up to MATCH_MAX_TARGET_ROLES grounded search
queries out. A bare "role + location" string finds generic openings, not
ones that match this person's actual level and stack - see
inroad-docs docs/architecture/services/api.md for why this node exists as its own step."""

from __future__ import annotations

from typing import Any

from app.core.config import settings
from app.core.settings import settings as api_settings
from app.pipelines.state import CompanyMatchState, ProfileSnapshot
from app.pipelines.step_logging import logged_step
from app.schemas.match import SearchQueries

_PROMPT = (
    "Write up to {max_queries} job-search-engine queries for this "
    "candidate's profile. Each query should combine one target role with "
    "the candidate's actual skills, seniority, work preference, and "
    "location, so it finds postings that genuinely match this person, not "
    "generic listings for the role title alone.\n\n"
    "Rules:\n"
    "- Ground every query in named skills, seniority implied by work "
    "history, stated location, and work preference (remote, hybrid, "
    "onsite, relocation).\n"
    "- One query per distinct target role, up to {max_queries}. If there "
    "are more target roles than that, pick the ones best supported by the "
    "candidate's skills and work history.\n"
    "- Do not invent a role, skill, or preference the profile doesn't "
    "state.\n\n"
    "Target roles: {target_roles}\n"
    "Work preference: {work_preference}\n"
    "Location: {location}\n"
    "Skills: {skills}\n"
    "Work history: {work_history}\n"
    "Projects: {projects}\n"
    "Summary: {summary}"
)


def _format_work_history(entries: list[dict[str, Any]]) -> str:
    if not entries:
        return "none given"
    return "; ".join(
        f"{entry.get('title', '?')} at {entry.get('company', '?')}" for entry in entries
    )


def _format_projects(entries: list[dict[str, Any]]) -> str:
    if not entries:
        return "none given"
    return "; ".join(entry.get("name", "?") for entry in entries)


def _build_prompt(profile: ProfileSnapshot) -> str:
    return _PROMPT.format(
        max_queries=settings.match_max_target_roles,
        target_roles=", ".join(profile.target_roles) or "none given",
        work_preference=", ".join(profile.work_preference) or "none given",
        location=profile.location or "not given",
        skills=", ".join(profile.skills) or "none given",
        work_history=_format_work_history(profile.work_history),
        projects=_format_projects(profile.projects),
        summary=profile.summary or "none given",
    )


@logged_step("build_search_queries")
async def build_search_queries(state: CompanyMatchState) -> dict[str, Any]:
    if api_settings.match_discovery_backend == "sourcing" or state.provider is None:
        # Sourcing builds its own queries from a structured request.
        return {"search_queries": []}
    result = await state.provider.generate_structured(_build_prompt(state.profile), SearchQueries)
    return {"search_queries": result.queries[: settings.match_max_target_roles]}
