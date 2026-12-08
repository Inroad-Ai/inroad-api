"""What a person can change when a scan found nothing, in plain words, from why
the openings it checked were left out. Never loosens a rule: each line is a
change to their own profile."""

from __future__ import annotations

from app.pipelines.state import ProfileSnapshot
from app.services import role_widening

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


def _location_line(profile: ProfileSnapshot, count: int) -> str | None:
    preferences = {value.lower() for value in profile.work_preference}
    openings = _plural(count, "opening was", "openings were")
    if "relocation" not in preferences:
        return (
            f"{openings} not open where you can work. Turn on Open to relocation and pick "
            "the regions you would move to."
        )
    if not profile.regions:
        return (
            f"{openings} not open where you can work. Pick the regions you would move to, "
            "so those roles are searched."
        )
    if "remote" not in preferences:
        return f"{openings} not open where you can work. Add Remote to how you want to work."
    return None


def suggest(profile: ProfileSnapshot, rejected: dict[str, int]) -> list[str]:
    lines: list[tuple[int, str]] = []
    where = rejected.get("fit.location", 0)
    if where and (line := _location_line(profile, where)):
        lines.append((where, line))
    if roles := _role_family_count(rejected):
        near = role_widening.adjacent_roles(profile.target_roles, limit=1)
        hint = f" such as {near[0]}" if near else ""
        lines.append(
            (
                roles,
                f"{_plural(roles, 'opening was', 'openings were')} a different kind of role. "
                f"Add another role you would take{hint}.",
            )
        )
    if level := _count(rejected, _WRONG_LEVEL):
        lines.append(
            (
                level,
                f"{_plural(level, 'opening was', 'openings were')} the wrong level for your "
                "experience. Check the dates on your work history.",
            )
        )
    if skills := rejected.get(_NO_SKILLS, 0):
        lines.append(
            (
                skills,
                f"{_plural(skills, 'opening asked', 'openings asked')} for skills you do not "
                "list. Add the ones you have to your skills.",
            )
        )
    if not lines and _count(rejected, _NOT_FOUND):
        lines.append(
            (0, "Few open roles matched your titles. Try a more common title for the role.")
        )
    lines.sort(key=lambda item: -item[0])
    return [text for _, text in lines[:MAX_SUGGESTIONS]]
