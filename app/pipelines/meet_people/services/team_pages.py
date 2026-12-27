"""Team pages: the people a company's own site lists, through sourcing's
existing /v1/company-people endpoints, for the companies the search found.
Only staff whose title fits the plan's roles. Nothing here reads a page
itself or guesses an address."""

from __future__ import annotations

import asyncio
import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID

from app.pipelines.meet_people.schemas.meet import Candidate
from app.pipelines.meet_people.schemas.sourcing import (
    SourcingFoundCompany,
    SourcingPersonSource,
    SourcingPlan,
)
from app.schemas.sourcing import SourcingPeopleList, SourcingPerson, SourcingRunStatus
from app.services.sourcing_client import (
    SourcingClient,
    SourcingConflict,
    SourcingDisabled,
    SourcingError,
)
from app.services.sourcing_research import submit_people_when_free
from app.utils.domain import is_valid_domain, normalize_domain

logger = logging.getLogger(__name__)

TURNED_OFF_NOTE = "Team pages were not read, because reading people from websites is turned off."
_WORD = re.compile(r"[^\W_]+")
# The same words and rule as inroad-sourcing's gates/rules.py role_fits.
_STOP_WORDS = frozenset(
    {"a", "an", "and", "at", "for", "from", "in", "into", "of", "on", "or", "the", "to", "with",
     "who", "people", "person", "persons", "someone", "anyone", "working", "work", "works",
     "based"}
)  # fmt: skip
_MODIFIERS = frozenset(
    {"startup", "senior", "junior", "lead", "principal", "staff", "early", "stage", "aspiring"}
)
_FUNCTION_WORDS = frozenset(
    {"manager", "engineer", "developer", "designer", "director", "head", "lead", "officer",
     "founder", "cofounder", "co", "ceo", "cto", "cfo", "coo", "cmo", "cpo", "vp", "vice",
     "president", "chief", "specialist", "analyst", "consultant", "partner", "owner"}
)  # fmt: skip
_LEAD_WORDS = frozenset({"head", "lead", "director", "vp", "chief"})


@dataclass(frozen=True)
class TeamPagePolicy:
    max_companies: int = 5
    at_once: int = 2
    run_seconds: float = 60.0
    total_seconds: float = 150.0
    fresh_for: timedelta = timedelta(days=14)


DEFAULT_TEAM_PAGE_POLICY = TeamPagePolicy()


@dataclass
class TeamPages:
    people: list[Candidate] = field(default_factory=list)
    empty: int = 0
    failed: int = 0
    turned_off: bool = False
    removed: Counter[str] = field(default_factory=Counter)

    def notes(self) -> list[str]:
        # Empty and failed pages are totalled over the run and noted once at save.
        return [TURNED_OFF_NOTE] if self.turned_off else []


def _words(text: str | None) -> list[str]:
    out = []
    for word in _WORD.findall((text or "").lower()):
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        out.append(word)
    return out


def _with_joined(title: list[str]) -> set[str]:
    """The title's words, and each two side by side as one: "head teacher"
    and "headteacher" are the same job, as are "co-founder" and "cofounder"."""
    return {*title, *(a + b for a, b in zip(title, title[1:], strict=False))}


def title_fits(title: str | None, roles: list[str]) -> bool:
    """All the role's words are in the title, or the title leads the role's
    field: "Head of Product" fits "Product Manager". Modifiers are not needed."""
    have = _with_joined(_words(title))
    for role in roles:
        wanted = [w for w in _words(role) if w not in _STOP_WORDS and w not in _MODIFIERS]
        if wanted and (all(w in have for w in wanted) or "".join(wanted) in have):
            return True
        field = [w for w in wanted if w not in _FUNCTION_WORDS]
        if field and all(w in have for w in field) and have & _LEAD_WORDS:
            return True
    return False


def _is_fresh(listing: SourcingPeopleList, policy: TeamPagePolicy) -> bool:
    """Read recently, whoever was found: an empty team page stays empty."""
    since = datetime.now(UTC) - policy.fresh_for
    return any(
        c.last_attempt_outcome in ("succeeded", "no_sources")
        and c.last_attempt_at is not None
        and c.last_attempt_at >= since
        for c in listing.coverage
    )


def to_candidate(
    person: SourcingPerson, company: SourcingFoundCompany, roles: list[str]
) -> Candidate | None:
    for affiliation in person.affiliations:
        if affiliation.kind != "staff":
            continue
        for role in affiliation.roles:
            if not title_fits(role.title, roles):
                continue
            evidence = [*role.evidence, *affiliation.evidence]
            named = next(
                (e for e in evidence if e.excerpt and person.display_name in e.excerpt), None
            )
            page = named or (evidence[0] if evidence else None)
            quote = (
                named.excerpt if named and named.excerpt else f"{person.display_name}, {role.title}"
            )
            email = next((c.value for c in person.channels if c.kind == "email"), None)
            profiles = [c.value for c in person.channels if c.kind == "profile_link"]
            linkedin = next((u for u in profiles if "linkedin.com/" in u), None)
            github = next((u for u in profiles if u.startswith("https://github.com/")), None)
            return Candidate(
                name=person.display_name,
                title=role.title,
                org=company.name,
                org_domain=company.domain,
                links={"linkedin": linkedin, "github": github},
                sources=[
                    SourcingPersonSource(
                        url=page.page_url if page else f"https://{company.domain}/",
                        kind="company_site",
                        quote=quote[:300],
                        seen_at=page.observed_at if page else None,
                    )
                ],
                found_by=["team_page"],
                email=email,
                email_status="published" if email else None,
                email_provider="website" if email else None,
            )
    return None


async def _listing(
    client: SourcingClient, domain: str, run_id: UUID, policy: TeamPagePolicy
) -> SourcingPeopleList:
    listing = await client.list_people(domain)
    if _is_fresh(listing, policy):
        return listing
    run = await submit_people_when_free(
        client, domain, f"meet:{run_id}:{domain}"[:128], patience=policy.run_seconds
    )
    if not run.is_terminal:
        run = await client.wait_for_collection(
            client.get_people_run, run.id, timeout=policy.run_seconds
        )
    if run.status is SourcingRunStatus.failed:
        raise SourcingError(run.error.code if run.error else "unknown")
    return await client.list_people(domain)


async def read_team_pages(
    client: SourcingClient,
    companies: list[SourcingFoundCompany],
    plan: SourcingPlan | None,
    *,
    run_id: UUID,
    policy: TeamPagePolicy = DEFAULT_TEAM_PAGE_POLICY,
) -> TeamPages:
    """Never raises for one company: what failed is counted in a note."""
    found = TeamPages()
    roles = (plan.roles + plan.role_synonyms) if plan else []
    domains = []
    for company in companies:
        domain = normalize_domain(company.domain)
        if is_valid_domain(domain) and domain not in (d for d, _ in domains):
            domains.append((domain, company))
    domains = domains[: policy.max_companies]
    if not domains or not roles:
        return found
    gate = asyncio.Semaphore(policy.at_once)
    stop = asyncio.Event()

    async def look_up(domain: str, company: SourcingFoundCompany) -> None:
        async with gate:
            if stop.is_set():
                return
            try:
                listing = await _listing(client, domain, run_id, policy)
            except SourcingDisabled:
                found.turned_off = True
                stop.set()
                return
            except SourcingConflict:
                # The company asked not to be read: that is an answer.
                found.empty += 1
                return
            except Exception as exc:  # noqa: BLE001 - one domain never fails the run
                logger.warning("meet people team page failed: %s", type(exc).__name__)
                found.failed += 1
                return
            if not listing.people:
                found.empty += 1
                return
            for person in listing.people:
                candidate = to_candidate(person, company, roles)
                if candidate is None:
                    found.removed["role_does_not_fit"] += 1
                else:
                    found.people.append(candidate)

    tasks = [asyncio.create_task(look_up(*item)) for item in domains]
    _, pending = await asyncio.wait(tasks, timeout=policy.total_seconds)
    for task in pending:
        task.cancel()
        found.failed += 1
    await asyncio.gather(*tasks, return_exceptions=True)
    return found
