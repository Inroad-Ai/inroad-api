"""What a person can change when a scan found nothing, in plain words, from why
the openings it checked were left out. Never loosens a rule: each line is a
change to their own profile."""

from __future__ import annotations

from app.pipelines.state import ProfileSnapshot
from app.services import career_fields, role_widening
from app.services.coach.core import Candidate
from app.services.match_fit import OTHER_CITY
from app.utils.countries import country_code

MAX_SUGGESTIONS = 3
_WRONG_ROLE = (
    "fit.different role",
    "fit.different stack",
    "fit.management role",
    "fit.generic role for a specialist target",
)
_WRONG_LEVEL = ("fit.junior role", "fit.senior role", "fit.staff-level role")
_NO_SKILLS = "fit.none of the skills it asks for"
_NOT_FOUND = ("sourcing.no_matching_posting", "sourcing.irrelevant")


def _count(rejected: dict[str, int], keys: tuple[str, ...]) -> int:
    return sum(rejected.get(key, 0) for key in keys)


def _role_family_count(rejected: dict[str, int]) -> int:
    """A posting of another family is left out as "fit.<families> role"; the rest
    are named in _WRONG_ROLE. A set, so no reason is counted twice."""
    keys = {
        key
        for key in rejected
        if key.startswith("fit.") and key.endswith(" role") and key not in _WRONG_LEVEL
    } | set(_WRONG_ROLE)
    return _count(rejected, tuple(keys))


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def _location_line(profile: ProfileSnapshot, count: int) -> tuple[str, str] | None:
    preferences = {value.lower() for value in profile.work_preference}
    if not country_code(profile.location or "") or not preferences:
        return (
            f"{_plural(count, 'opening', 'openings')} could not be checked against where you "
            "can work. Add your country and how you want to work.",
            "add_where",
        )
    openings = _plural(count, "opening was", "openings were")
    if "relocation" not in preferences:
        return (
            f"{openings} not open where you can work. Turn on Open to relocation and pick "
            "the regions you would move to.",
            "open_relocation",
        )
    if not profile.regions:
        return (
            f"{openings} not open where you can work. Pick the regions you would move to, "
            "so those roles are searched.",
            "pick_regions",
        )
    field, _ = career_fields.field_of(profile)
    if "remote" not in preferences and not (field and field.onsite):
        return (
            f"{openings} not open where you can work. Add Remote to how you want to work.",
            "add_remote",
        )
    return None


def suggest(profile: ProfileSnapshot, rejected: dict[str, int]) -> list[str]:
    found = sorted(signals(profile, rejected), key=lambda c: -c.weight)
    return [c.text for c in found[:MAX_SUGGESTIONS]]


def signals(profile: ProfileSnapshot, rejected: dict[str, int]) -> list[Candidate]:
    """One candidate per reason openings were left out; the action names the
    profile change that would open more up."""
    lines: list[Candidate] = []
    where = rejected.get("fit.location", 0)
    if where and (line := _location_line(profile, where)):
        lines.append(Candidate(line[0], line[1], where))
    if away := rejected.get(f"fit.{OTHER_CITY}", 0):
        lines.append(
            Candidate(
                f"{_plural(away, 'opening was', 'openings were')} in person in another city. "
                "Turn on Open to relocation to see jobs like these.",
                "open_relocation",
                away,
            )
        )
    if roles := _role_family_count(rejected):
        near = role_widening.adjacent_roles(profile.target_roles, limit=1)
        hint = f" such as {near[0]}" if near else ""
        lines.append(
            Candidate(
                f"{_plural(roles, 'opening was', 'openings were')} a different kind of role. "
                f"Add another role you would take{hint}.",
                "add_role",
                roles,
            )
        )
    if level := _count(rejected, _WRONG_LEVEL):
        lines.append(
            Candidate(
                f"{_plural(level, 'opening was', 'openings were')} the wrong level for your "
                + (
                    "experience. Check the dates on your work history."
                    if profile.work_history
                    else "experience. Check the years of experience on your profile."
                ),
                "check_history",
                level,
            )
        )
    if skills := rejected.get(_NO_SKILLS, 0):
        lines.append(
            Candidate(
                f"{_plural(skills, 'opening asked', 'openings asked')} for skills you do not "
                "list. Add the ones you have to your skills.",
                "add_skills",
                skills,
            )
        )
    if not lines and _count(rejected, _NOT_FOUND):
        lines.append(
            Candidate(
                "Few open roles matched your titles. Try a more common title for the role.",
                "add_role",
            )
        )
    return lines
