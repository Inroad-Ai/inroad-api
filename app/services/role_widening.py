"""Extra role titles to search when a person's own find nothing. Each one is a
title their target already accepts (match_fit.role_fit), so the fit rule is
unchanged and only the search gets wider."""

from __future__ import annotations

from app.services import match_fit

_ALSO_SEARCH: dict[str, tuple[str, ...]] = {
    "frontend": ("Full Stack Engineer",),
    "backend": ("Full Stack Engineer",),
    "fullstack": ("Frontend Engineer", "Backend Engineer"),
    "ml": ("AI Engineer", "Machine Learning Engineer", "Data Scientist"),
}
# "Software Engineer" fits these targets and no specialist one.
_TAKES_SOFTWARE_ENGINEER = frozenset({"frontend", "backend", "fullstack"})
_GENERIC = "Software Engineer"


def adjacent_roles(target_roles: list[str], *, limit: int = 4) -> list[str]:
    own = {role.strip().lower() for role in target_roles}
    found: list[str] = []
    generic = False
    for role in target_roles:
        families = match_fit.role_families(role)
        generic = generic or bool(families & _TAKES_SOFTWARE_ENGINEER)
        for title in (t for family in sorted(families) for t in _ALSO_SEARCH.get(family, ())):
            if title.lower() not in own and title not in found:
                found.append(title)
    if generic and _GENERIC.lower() not in own:
        found.append(_GENERIC)
    return found[:limit]
