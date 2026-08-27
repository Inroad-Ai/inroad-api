"""synthesize_profile: building the prompt sections and the emptiness guard.
The provider itself is mocked at the BaseLLMProvider boundary, same as
resume parsing - there's no HTTP layer here to fake instead."""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from app.core.llm.base import BaseLLMProvider, LLMInvalidResponseError, SchemaT
from app.schemas.dossier import (
    CompanyProfile,
    HiringResult,
    HomepageResult,
    LinkedInCompanyResult,
    NewsItem,
    NewsResult,
)
from app.services.synthesis import synthesize_profile

pytestmark = pytest.mark.asyncio

HOMEPAGE = HomepageResult(
    url="https://acme.com/",
    final_url="https://acme.com/",
    status_code=200,
    title="Acme",
    description="We build rockets.",
    body_text="Acme builds reusable rockets for orbital delivery." * 5,
)

PROFILE = CompanyProfile(
    what_it_does="Builds reusable rockets.",
    problem_solved="Orbital launches are too expensive.",
)


class FakeProvider(BaseLLMProvider):
    def __init__(self, result: BaseModel | Exception) -> None:
        self._result = result
        self.prompts: list[str] = []

    async def generate_structured(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        self.prompts.append(prompt)
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


async def test_synthesizes_from_homepage_alone():
    provider = FakeProvider(PROFILE)

    result = await synthesize_profile(
        homepage=HOMEPAGE, linkedin=None, hiring=None, news=None, provider=provider
    )

    assert result == PROFILE
    assert "Acme builds reusable rockets" in provider.prompts[0]


async def test_includes_job_posting_requirements_when_present():
    provider = FakeProvider(PROFILE)
    hiring = HiringResult(
        is_hiring=True,
        sample_roles=["Backend Engineer", "Frontend Engineer"],
        sample_role_descriptions=[
            "Backend Engineer: Experience with Python, FastAPI, PostgreSQL.",
            "Frontend Engineer: Experience with React, TypeScript.",
        ],
    )

    await synthesize_profile(
        homepage=HOMEPAGE, linkedin=None, hiring=hiring, news=None, provider=provider
    )

    prompt = provider.prompts[0]
    assert "Job posting requirements" in prompt
    assert "FastAPI, PostgreSQL" in prompt
    assert "React, TypeScript" in prompt


async def test_includes_linkedin_hiring_and_news_when_present():
    provider = FakeProvider(PROFILE)
    linkedin = LinkedInCompanyResult(
        url="https://linkedin.com/company/acme", raw_text="Acme Inc, 200 employees"
    )
    hiring = HiringResult(is_hiring=True, sample_roles=["Propulsion Engineer"])
    news = NewsResult(query="Acme", items=[NewsItem(title="Acme raises Series B")])

    await synthesize_profile(
        homepage=HOMEPAGE, linkedin=linkedin, hiring=hiring, news=news, provider=provider
    )

    prompt = provider.prompts[0]
    assert "200 employees" in prompt
    assert "Propulsion Engineer" in prompt
    assert "Acme raises Series B" in prompt


async def test_returns_none_when_nothing_scraped():
    provider = FakeProvider(PROFILE)

    result = await synthesize_profile(
        homepage=None, linkedin=None, hiring=None, news=None, provider=provider
    )

    assert result is None
    assert provider.prompts == []


async def test_rejects_empty_profile_from_substantial_input():
    provider = FakeProvider(CompanyProfile())

    with pytest.raises(LLMInvalidResponseError):
        await synthesize_profile(
            homepage=HOMEPAGE, linkedin=None, hiring=None, news=None, provider=provider
        )


async def test_allows_empty_profile_from_thin_input():
    thin_homepage = HomepageResult(
        url="https://acme.com/",
        final_url="https://acme.com/",
        status_code=200,
        title="Acme",
    )
    provider = FakeProvider(CompanyProfile())

    result = await synthesize_profile(
        homepage=thin_homepage, linkedin=None, hiring=None, news=None, provider=provider
    )

    assert result == CompanyProfile()
