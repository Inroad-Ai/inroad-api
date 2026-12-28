"""One search looked at more widely, because the person asked for it on the page.
Never saved to their profile, and never applied by itself."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from app.pipelines.state import ProfileSnapshot
from app.schemas.job_match import Widen, WidenOption
from app.services import career_fields
from app.services.role_fit import MAX_AGE

PARAM = "widen"
OLDER_MAX_AGE = timedelta(days=180)
OLD_REASON = "posted over 90 days ago"


def asked(params: dict[str, Any] | None) -> list[Widen]:
    """What a run was started with; a value this version does not know is ignored."""
    known = {option.value for option in Widen}
    return [Widen(key) for key in (params or {}).get(PARAM, []) if key in known]


def profile_for(profile: ProfileSnapshot, widen: list[Widen]) -> ProfileSnapshot:
    if Widen.remote not in widen or _takes_remote(profile):
        return profile
    return profile.model_copy(update={"work_preference": [*profile.work_preference, "remote"]})


def max_age(widen: list[Widen]) -> timedelta:
    return OLDER_MAX_AGE if Widen.older in widen else MAX_AGE


def options(profile: ProfileSnapshot, rejected: dict[str, int], used: list[Widen]) -> list[dict]:
    """The wider searches that would have kept something this one left out."""
    found: list[WidenOption] = []
    where = rejected.get("fit.location", 0)
    field, _ = career_fields.field_of(profile)
    if (
        where
        and Widen.remote not in used
        and not _takes_remote(profile)
        and not (field and field.onsite)
    ):
        found.append(WidenOption(key=Widen.remote, label="Include remote jobs", count=where))
    old = rejected.get(f"fit.{OLD_REASON}", 0)
    if old and Widen.older not in used:
        found.append(
            WidenOption(key=Widen.older, label="Include jobs up to 6 months old", count=old)
        )
    return [option.model_dump(mode="json") for option in found]


def _takes_remote(profile: ProfileSnapshot) -> bool:
    return "remote" in {value.lower() for value in profile.work_preference}
