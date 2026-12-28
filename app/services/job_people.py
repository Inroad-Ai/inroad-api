"""Finds someone to write to about one saved job: the company's own team page
first, then the public web. Nobody is guessed. When nobody is listed anywhere it
says so and hands back the other ways in: careers page, LinkedIn, general inbox."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote_plus
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import companies as companies_db
from app.db import people as people_db
from app.db import pipeline_run as pipeline_run_db
from app.db import pipeline_step as pipeline_step_db
from app.db import research_run as research_run_db
from app.goals import runs as goal_runs
from app.models.company import Company
from app.models.pipeline_run import PipelineRun
from app.schemas.dossier import CompanyDossier, PeopleResult
from app.schemas.job_people import JobPeopleRun, PeopleSearchStage, WayIn, WayInKind
from app.schemas.sourcing import SourcingPeopleList
from app.services import companies as companies_service
from app.services import contacts, people_search
from app.services.people_search import WebPeopleClient
from app.services.profile import find_snapshot
from app.services.sourcing_client import SourcingError
from app.services.sourcing_research import (
    SourcingResearchFailed,
    apply_people,
    collect_people,
    research_via_sourcing,
)
from app.utils.countries import country_code
from app.utils.domain import company_name

logger = logging.getLogger(__name__)

KIND = "job_people_find"
_COMPANY_NOT_FOUND = AppError("company_not_found", "Company not found", status_code=404)
_COULD_NOT_READ = AppError(
    "people_search_unavailable",
    "We could not read public pages just now. Try again in a few minutes.",
    status_code=409,
)
# A team page read in the last day has not changed enough to read again.
_FRESH_FOR = timedelta(days=1)
_TEAM_PAGE_SECONDS = 60.0
_WEB_SECONDS = 120.0


async def start(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID
) -> JobPeopleRun:
    await companies_service.get_company(db, user_id=user_id, goal_id=goal_id, company_id=company_id)
    run = await goal_runs.start_goal_run(
        db,
        user_id=user_id,
        goal_id=goal_id,
        kind=KIND,
        params={"company_id": str(company_id)},
        subject=str(company_id),
    )
    return await _view(db, run)


async def latest(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID
) -> JobPeopleRun | None:
    run = await pipeline_run_db.get_latest_run(
        db, user_id=user_id, goal_id=goal_id, kind=KIND, subject=str(company_id)
    )
    return await _view(db, run) if run else None


async def _view(db: AsyncSession, run: PipelineRun) -> JobPeopleRun:
    steps = await pipeline_step_db.list_steps(db, pipeline_run_id=run.id)
    result: dict[str, Any] = next(
        (step.output for step in reversed(steps) if step.output and "ways" in step.output), {}
    )
    current = next((step.step_name for step in reversed(steps) if step.status == "started"), None)
    return JobPeopleRun(
        run_id=run.id,
        status=run.status,
        stage=PeopleSearchStage(current) if current else None,
        found=result.get("found", 0),
        ways=result.get("ways", []),
        error=run.error,
    )


async def find(db: AsyncSession, *, user_id: UUID, goal_id: UUID, run_id: UUID) -> None:
    run = await pipeline_run_db.get_pipeline_run(
        db, user_id=user_id, run_id=run_id, goal_id=goal_id
    )
    company_id = UUID((run.params or {})["company_id"]) if run else None
    company = company_id and await companies_db.get_company(
        db, user_id=user_id, company_id=company_id, goal_id=goal_id
    )
    if not company:
        raise _COMPANY_NOT_FOUND
    search = _Search(db, user_id=user_id, goal_id=goal_id, run_id=run_id, company=company)
    await search.run()


class _Search:
    def __init__(
        self, db: AsyncSession, *, user_id: UUID, goal_id: UUID, run_id: UUID, company: Company
    ) -> None:
        self._db = db
        self._owner: dict[str, UUID] = {"user_id": user_id, "goal_id": goal_id}
        self._run_id = run_id
        self._company = company
        self._company_id = company.id
        self._domain = company.domain
        self._country = country_code((company.match_facts or {}).get("place"))
        self._unread: set[PeopleSearchStage] = set()

    async def run(self) -> None:
        dossier = await self._dossier()
        listing: SourcingPeopleList | None = None
        before = await self._names()
        # Picks saved under older rules are chosen again before they end the search.
        await self._save(None, dossier)
        if not await self._someone_fits():
            listing = await self._step(PeopleSearchStage.team_page, self._team_page(dossier))
            if not await self._someone_fits():
                await self._step(PeopleSearchStage.web, self._web(dossier))
        fits = await self._someone_fits()
        # Both places unreadable is not "nobody is listed".
        if not fits and {PeopleSearchStage.team_page, PeopleSearchStage.web} <= self._unread:
            raise _COULD_NOT_READ
        step = await pipeline_step_db.start_step(
            self._db, pipeline_run_id=self._run_id, step_name="ways_in"
        )
        found = len(await self._names() - before)
        ways = [way.model_dump(mode="json") for way in self._ways(dossier, listing)]
        await pipeline_step_db.finish_step(
            self._db, step_id=step.id, status="succeeded", output={"found": found, "ways": ways}
        )

    async def _dossier(self) -> CompanyDossier:
        """What research read, reading the company first when it never was."""
        runs, _count = await research_run_db.list_research_runs(
            self._db, company_id=self._company_id, limit=1, **self._owner
        )
        if runs:
            return CompanyDossier.model_validate(runs[0].raw_response)
        read = await self._step(PeopleSearchStage.company, self._research())
        # Their site could not be read: the web may still name someone.
        return read or CompanyDossier(domain=self._domain)

    async def _research(self) -> CompanyDossier:
        dossier = await research_via_sourcing(self._domain)
        await companies_service.save_research_result(self._db, dossier=dossier, **self._owner)
        return dossier

    async def _step(self, stage: PeopleSearchStage, work: Any) -> Any:
        step = await pipeline_step_db.start_step(
            self._db, pipeline_run_id=self._run_id, step_name=stage.value
        )
        # Read now: a rollback below expires the row.
        step_id = step.id
        try:
            result = await work
        except (SourcingError, SourcingResearchFailed) as exc:
            # One place that cannot be read does not end the search.
            logger.warning("job people %s failed: %s", stage.value, type(exc).__name__)
            await self._db.rollback()
            await pipeline_step_db.finish_step(
                self._db, step_id=step_id, status="failed", error=type(exc).__name__
            )
            self._unread.add(stage)
            return None
        except Exception as exc:
            await self._db.rollback()
            await pipeline_step_db.finish_step(
                self._db, step_id=step_id, status="failed", error=type(exc).__name__
            )
            raise
        await pipeline_step_db.finish_step(self._db, step_id=step_id, status="succeeded")
        return result

    async def _team_page(self, dossier: CompanyDossier) -> SourcingPeopleList:
        listing = await collect_people(
            self._domain,
            f"job-people:{self._run_id}",
            timeout=_TEAM_PAGE_SECONDS,
            unless_read_since=datetime.now(UTC) - _FRESH_FOR,
        )
        read = dossier.model_copy(deep=True)
        apply_people(read, ("ok", listing))
        await self._save(read.people, dossier)
        return listing

    async def _web(self, dossier: CompanyDossier) -> None:
        name = self._name(dossier)
        client = WebPeopleClient.from_settings()
        try:
            result = await client.search(
                people_search.request_body(
                    run_id=self._run_id,
                    company=name,
                    domain=self._domain,
                    title=await self._title(dossier),
                ),
                timeout=_WEB_SECONDS,
            )
        finally:
            await client.aclose()
        people = people_search.people_at(
            result.people, company=name, domain=self._domain, country=self._country
        )
        await self._save(PeopleResult(people=people), dossier)

    async def _save(self, found: PeopleResult | None, dossier: CompanyDossier) -> None:
        if found and found.people:
            await people_db.upsert_people(
                self._db, company_id=self._company_id, people=found.people, **self._owner
            )
        await contacts.repick_contacts(
            self._db, company_id=self._company_id, unread=dossier, **self._owner
        )
        await self._db.commit()

    async def _someone_fits(self) -> bool:
        return any(row.contact_rank and not row.contact_fallback for row in await self._rows())

    async def _names(self) -> set[str]:
        return {row.name.lower() for row in await self._rows()}

    async def _rows(self) -> list[Any]:
        return await people_db.list_people_for_company(
            self._db, company_id=self._company_id, **self._owner
        )

    async def _title(self, dossier: CompanyDossier) -> str:
        profile = await find_snapshot(self._db, user_id=self._owner["user_id"])
        company = await companies_db.get_company(
            self._db, company_id=self._company_id, **self._owner
        )
        assert company is not None
        return contacts.search_title(company, dossier, profile) or "Recruiter"

    def _name(self, dossier: CompanyDossier) -> str:
        stated = dossier.hiring.company_name if dossier.hiring else None
        return stated or company_name(self._domain)

    def _ways(self, dossier: CompanyDossier, listing: SourcingPeopleList | None) -> list[WayIn]:
        ways: list[WayIn] = []
        hiring = dossier.hiring
        careers = (hiring.company_careers_url or hiring.careers_url) if hiring else None
        if careers:
            ways.append(WayIn(kind=WayInKind.careers, label="Careers page", value=careers))
        page = dossier.homepage.linkedin_url if dossier.homepage else None
        ways.append(
            WayIn(kind=WayInKind.linkedin, label="Company page on LinkedIn", value=page)
            if page
            else WayIn(
                kind=WayInKind.linkedin,
                label="Search LinkedIn for the team",
                value="https://www.linkedin.com/search/results/people/?keywords="
                + quote_plus(f"{self._name(dossier)} recruiter"),
            )
        )
        inbox = next(
            (c.value for c in (listing.company_channels if listing else []) if c.kind == "email"),
            None,
        )
        if inbox:
            ways.append(WayIn(kind=WayInKind.email, label="General address", value=inbox))
        return ways
