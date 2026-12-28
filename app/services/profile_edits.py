"""Partial changes to a profile, shared by "found for you" and by Ask. A full save
from the profile form goes through services/profile.py instead."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import profiles as profiles_db
from app.models.profile import Profile
from app.schemas.resume import EducationEntry, ProjectEntry, WorkHistoryEntry

PROFILE_REQUIRED = AppError("profile_required", "Finish your profile first.", status_code=409)

# The same limits as a resume held during setup (schemas/onboarding.DraftResume).
_LIMITS = {"projects": 20, "work_history": 30, "education": 10, "skills": 100}


@dataclass(frozen=True)
class ListChanges:
    add_projects: Sequence[ProjectEntry] = ()
    remove_projects: Sequence[str] = ()
    add_experience: Sequence[WorkHistoryEntry] = ()
    remove_experience: Sequence[str] = ()
    add_education: Sequence[EducationEntry] = ()
    add_skills: Sequence[str] = ()
    remove_skills: Sequence[str] = ()
    # None keeps the saved summary; "" clears it.
    summary: str | None = field(default=None)

    def is_empty(self) -> bool:
        return self.summary is None and not any(
            (
                self.add_projects,
                self.remove_projects,
                self.add_experience,
                self.remove_experience,
                self.add_education,
                self.add_skills,
                self.remove_skills,
            )
        )


def text_key(*parts: str | None) -> str:
    return "|".join(" ".join((part or "").split()).casefold() for part in parts)


def project_key(entry: dict[str, Any]) -> str:
    return text_key(entry.get("name"))


def job_key(entry: dict[str, Any]) -> str:
    return text_key(entry.get("company"), entry.get("title"))


def education_key(entry: dict[str, Any]) -> str:
    return text_key(entry.get("institution"), entry.get("degree"))


def _upsert(
    entries: list[dict[str, Any]], added: Sequence[BaseModel], key: Any, *, newest_first: bool
) -> list[dict[str, Any]]:
    """An entry already there takes the new values it was given; others are added."""
    result = [dict(entry) for entry in entries]
    fresh: list[dict[str, Any]] = []
    for item in added:
        values = item.model_dump(exclude_none=True)
        match = next((e for e in [*result, *fresh] if key(e) == key(values)), None)
        if match is None:
            fresh.append(item.model_dump())
        else:
            match.update(values)
    return [*fresh, *result] if newest_first else [*result, *fresh]


def _without_job(entries: list[dict[str, Any]], wanted: str) -> list[dict[str, Any]]:
    """`wanted` names a company, a title, or "title at company"."""
    name = text_key(wanted)

    def names(entry: dict[str, Any]) -> set[str]:
        title, company = entry.get("title") or "", entry.get("company") or ""
        return {text_key(title), text_key(company), text_key(f"{title} at {company}")} - {""}

    matched = [entry for entry in entries if name in names(entry)]
    if not matched:
        raise AppError(
            "profile_entry_not_found",
            f'No job called "{wanted[:80]}" is on your profile.',
            status_code=404,
        )
    if len(matched) > 1:
        raise AppError(
            "profile_entry_ambiguous",
            f'More than one job matches "{wanted[:80]}". Say the title and the company.',
            status_code=409,
        )
    return [entry for entry in entries if entry is not matched[0]]


def _without_project(entries: list[dict[str, Any]], wanted: str) -> list[dict[str, Any]]:
    kept = [entry for entry in entries if project_key(entry) != text_key(wanted)]
    if len(kept) == len(entries):
        raise AppError(
            "profile_entry_not_found",
            f'No project called "{wanted[:80]}" is on your profile.',
            status_code=404,
        )
    return kept


def _skills(current: list[str], add: Sequence[str], remove: Sequence[str]) -> list[str]:
    gone = {text_key(skill) for skill in remove}
    kept = [skill for skill in current if text_key(skill) not in gone]
    have = {text_key(skill) for skill in kept}
    for skill in add:
        text = " ".join(skill.split())
        if text and text_key(text) not in have:
            kept.append(text)
            have.add(text_key(text))
    return kept


def merge_lists(stored: dict[str, Any] | None, changes: ListChanges) -> dict[str, Any]:
    """The new resume_parsed_json. Keys the changes do not touch are left as they are."""
    merged = dict(stored or {})
    if changes.summary is not None:
        merged["summary"] = changes.summary or None

    if changes.add_projects or changes.remove_projects:
        projects = list(merged.get("projects") or [])
        for name in changes.remove_projects:
            projects = _without_project(projects, name)
        merged["projects"] = _upsert(
            projects, changes.add_projects, project_key, newest_first=False
        )
    if changes.add_experience or changes.remove_experience:
        jobs = list(merged.get("work_history") or [])
        for name in changes.remove_experience:
            jobs = _without_job(jobs, name)
        merged["work_history"] = _upsert(jobs, changes.add_experience, job_key, newest_first=True)
    if changes.add_education:
        merged["education"] = _upsert(
            list(merged.get("education") or []),
            changes.add_education,
            education_key,
            newest_first=False,
        )
    if changes.add_skills or changes.remove_skills:
        merged["skills"] = _skills(
            list(merged.get("skills") or []), changes.add_skills, changes.remove_skills
        )

    for name, limit in _LIMITS.items():
        if len(merged.get(name) or []) > max(limit, len((stored or {}).get(name) or [])):
            raise AppError(
                "profile_list_full",
                f"Your profile holds up to {limit} {name.replace('_', ' ')} entries. "
                "Remove one first.",
                status_code=409,
            )
    return merged


async def apply(
    db: AsyncSession,
    *,
    user_id: UUID,
    columns: dict[str, str | None],
    lists: ListChanges | None = None,
) -> Profile:
    """Changes only what is given on an existing profile."""
    profile = await profiles_db.get_profile_by_user_id(db, user_id=user_id)
    if profile is None:
        raise PROFILE_REQUIRED
    values: dict[str, Any] = dict(columns)
    if lists is not None and not lists.is_empty():
        values["resume_parsed_json"] = merge_lists(profile.resume_parsed_json, lists)
    if not values:
        return profile
    updated = await profiles_db.update_profile_fields(db, user_id=user_id, values=values)
    if updated is None:
        raise PROFILE_REQUIRED
    return updated
