"""Why a company has the people it has, or none, in one of six states. Pure."""

from __future__ import annotations

from collections.abc import Iterable

from app.schemas.dossier import CompanyDossier, PeopleState, PeopleStatus

PEOPLE_SUPPRESSED_REASON = "this company asked not to have its people listed"
_OFF_REASON = "people collection is turned off"
_NOT_ATTEMPTED_REASON = "no people collection attempt was recorded"

# Sourcing's last_attempt_outcome values that say pages were read.
_READ = frozenset({"succeeded", "partial"})


def people_status(
    *,
    people: int,
    error: str | None = None,
    not_collected: str | None = None,
    attempts: Iterable[str | None] = (),
) -> PeopleStatus:
    """`error` / `not_collected` are the collection's own reasons when it did not
    run to the end; `attempts` are sourcing's last_attempt_outcome per provider,
    which say what a run that did finish actually read."""
    if people:
        return PeopleStatus(
            state=PeopleState.found,
            reason=f"{people} {'person' if people == 1 else 'people'} listed",
        )
    if error:
        return PeopleStatus(state=PeopleState.failed, reason=error)
    if not_collected:
        state = (
            PeopleState.suppressed
            if not_collected == PEOPLE_SUPPRESSED_REASON
            else PeopleState.not_collected
        )
        return PeopleStatus(state=state, reason=not_collected)

    outcomes = set(attempts)
    if outcomes & _READ:
        return PeopleStatus(
            state=PeopleState.none_listed,
            reason="no one is named on the pages read"
            + ("; some pages could not be read" if "partial" in outcomes else ""),
        )
    if "no_sources" in outcomes:
        return PeopleStatus(
            state=PeopleState.no_page,
            reason="no team page was found",
        )
    if "failed" in outcomes:
        return PeopleStatus(state=PeopleState.failed, reason="people collection failed")
    reason = _OFF_REASON if "disabled" in outcomes else _NOT_ATTEMPTED_REASON
    return PeopleStatus(state=PeopleState.not_collected, reason=reason)


def status_for_company(dossier: CompanyDossier | None, stored_people: int) -> PeopleStatus | None:
    """The company page's status: people stored for it win (they may come from
    a provider search, not the research); else what the latest research
    recorded, derived from its notes when it predates the recorded status."""
    if dossier is None:
        return None
    if stored_people:
        return people_status(people=stored_people)
    if dossier.people_status is not None:
        return dossier.people_status
    return people_status(
        people=0,
        error=dossier.errors.get("people"),
        not_collected=dossier.not_collected.get("people"),
    )
