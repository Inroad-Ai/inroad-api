"""End-to-end wiring test for the company-match graph. Everything network-
touching is mocked at the module boundary (BaseLLMProvider, Olostep
search, run_research) - what's actually under test is the graph plumbing
itself: the Send fan-out, the researched-list reducer, and pipeline_steps
logging, not any of the tools those nodes call."""

from __future__ import annotations

from contextlib import asynccontextmanager
from uuid import UUID

import pytest
from sqlalchemy import select

from app.core.llm.base import BaseLLMProvider, SchemaT
from app.core.settings import settings as api_settings
from app.db import pipeline_run as pipeline_run_db
from app.models.pipeline_step import PipelineStep
from app.pipelines import discover_candidates as discover_candidates_module
from app.pipelines import research_candidate as research_candidate_module
from app.pipelines.company_match_graph import build_company_match_graph
from app.pipelines.state import CompanyMatchState, ProfileSnapshot
from app.schemas.dossier import CompanyDossier
from app.schemas.match import ExtractedPosting, ExtractedPostings, SearchQueries
from app.services import companies as companies_service
from app.services.olostep_client import SearchHit
from tests.goal_helpers import goal_for, goal_id_for
from tests.helpers import make_user


@pytest.fixture(autouse=True)
def legacy_match_backends(monkeypatch):
    """The legacy graph (API Olostep search + LLM extraction + inline
    research); the sourcing path is tests/test_match_discovery.py."""
    monkeypatch.setattr(api_settings, "match_discovery_backend", "legacy")
    monkeypatch.setattr(api_settings, "research_backend", "legacy")


pytestmark = pytest.mark.asyncio


class FakeProvider(BaseLLMProvider):
    def __init__(self, responses: dict[str, object]) -> None:
        self._responses = responses

    async def generate_structured(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        return self._responses[schema.__name__]


async def _steps_for(db_session, run_id: UUID) -> list[PipelineStep]:
    result = await db_session.execute(
        select(PipelineStep).where(PipelineStep.pipeline_run_id == run_id)
    )
    return list(result.scalars().all())


def _patch_research_candidate_session(monkeypatch, db_session) -> None:
    """research_candidate opens its own session (each Send branch runs
    concurrently, so it can't share the graph's one AsyncSession) - point
    that at the test's own session so its writes land in the same rolled-
    back transaction instead of leaking to the real database."""

    @asynccontextmanager
    async def fake_factory():
        yield db_session

    monkeypatch.setattr(research_candidate_module, "async_session_factory", fake_factory)


async def test_graph_discovers_researches_and_saves_a_match(db_session, monkeypatch):
    owner = await make_user(db_session, "match@pipeline.test")
    run = await pipeline_run_db.create_pipeline_run(
        db_session,
        user_id=owner,
        goal_id=(await goal_for(db_session, owner)).id,
        kind="company_match",
    )

    provider = FakeProvider(
        {
            "SearchQueries": SearchQueries(queries=["Backend Engineer remote Pakistan"]),
            "ExtractedPostings": ExtractedPostings(
                postings=[
                    ExtractedPosting(
                        company_name="Acme",
                        role_title="Backend Engineer",
                        posted_text="2 days ago",
                        source_url="https://indeed.com/x",
                    )
                ]
            ),
        }
    )

    async def fake_search(query, client=None):
        if "official website" in query:
            return [SearchHit(url="https://acme.com", title="Acme")]
        return [
            SearchHit(
                url="https://indeed.com/x",
                title="Backend Engineer at Acme",
                description="Acme is hiring",
            )
        ]

    monkeypatch.setattr(discover_candidates_module, "search", fake_search)

    async def fake_run_research(
        domain, client=None, *, use_cache=True, user_id=None, provider=None
    ):
        return CompanyDossier(domain=domain, partial=False, elapsed_ms=1)

    monkeypatch.setattr(research_candidate_module, "run_research", fake_run_research)
    _patch_research_candidate_session(monkeypatch, db_session)

    graph = build_company_match_graph()
    state = CompanyMatchState(
        db=db_session,
        provider=provider,
        pipeline_run_id=run.id,
        user_id=owner,
        goal_id=(await goal_for(db_session, owner)).id,
        profile=ProfileSnapshot(
            target_roles=["Backend Engineer"], work_preference=["remote"], location="Pakistan"
        ),
    )

    result = await graph.ainvoke(state)

    assert len(result["saved_company_ids"]) == 1
    assert result["candidates"][0].domain == "acme.com"
    assert result["candidates"][0].matched_role_title == "Backend Engineer"

    steps = await _steps_for(db_session, run.id)
    step_names = {step.step_name for step in steps}
    assert step_names == {
        "build_search_queries",
        "discover_candidates",
        "research_candidate",
        "save_matches",
    }
    assert all(step.status == "succeeded" for step in steps)


async def test_graph_handles_no_candidates_without_researching_anything(db_session, monkeypatch):
    owner = await make_user(db_session, "no-match@pipeline.test")
    run = await pipeline_run_db.create_pipeline_run(
        db_session,
        user_id=owner,
        goal_id=(await goal_for(db_session, owner)).id,
        kind="company_match",
    )

    provider = FakeProvider(
        {
            "SearchQueries": SearchQueries(queries=["Backend Engineer remote Pakistan"]),
            "ExtractedPostings": ExtractedPostings(postings=[]),
        }
    )

    async def fake_search(query, client=None):
        return []

    monkeypatch.setattr(discover_candidates_module, "search", fake_search)

    async def unreachable_run_research(*args, **kwargs):
        raise AssertionError("research_candidate should not run with no candidates")

    monkeypatch.setattr(research_candidate_module, "run_research", unreachable_run_research)

    graph = build_company_match_graph()
    state = CompanyMatchState(
        db=db_session,
        provider=provider,
        pipeline_run_id=run.id,
        user_id=owner,
        goal_id=(await goal_for(db_session, owner)).id,
        profile=ProfileSnapshot(target_roles=["Backend Engineer"]),
    )

    result = await graph.ainvoke(state)

    assert result["saved_company_ids"] == []
    steps = await _steps_for(db_session, run.id)
    assert {step.step_name for step in steps} == {
        "build_search_queries",
        "discover_candidates",
        "save_matches",
    }


async def test_graph_skips_a_candidate_already_saved_for_the_user(db_session, monkeypatch):
    """The dedup check: a domain the user already has must not be re-added."""
    owner = await make_user(db_session, "dedup@pipeline.test")
    await companies_service.save_research_result(
        db_session,
        user_id=owner,
        dossier=CompanyDossier(domain="acme.com", partial=False, elapsed_ms=1),
        goal_id=await goal_id_for(db_session, owner),
    )
    run = await pipeline_run_db.create_pipeline_run(
        db_session,
        user_id=owner,
        goal_id=(await goal_for(db_session, owner)).id,
        kind="company_match",
    )

    provider = FakeProvider(
        {
            "SearchQueries": SearchQueries(queries=["Backend Engineer"]),
            "ExtractedPostings": ExtractedPostings(
                postings=[ExtractedPosting(company_name="Acme", source_url="https://indeed.com/x")]
            ),
        }
    )

    async def fake_search(query, client=None):
        if "official website" in query:
            return [SearchHit(url="https://acme.com")]
        return [SearchHit(url="https://indeed.com/x", title="Acme")]

    monkeypatch.setattr(discover_candidates_module, "search", fake_search)

    async def unreachable_run_research(*args, **kwargs):
        raise AssertionError("an already-saved domain should never reach research")

    monkeypatch.setattr(research_candidate_module, "run_research", unreachable_run_research)

    graph = build_company_match_graph()
    state = CompanyMatchState(
        db=db_session,
        provider=provider,
        pipeline_run_id=run.id,
        user_id=owner,
        goal_id=(await goal_for(db_session, owner)).id,
        profile=ProfileSnapshot(target_roles=["Backend Engineer"]),
    )

    result = await graph.ainvoke(state)

    assert result["candidates"] == []
    assert result["saved_company_ids"] == []
