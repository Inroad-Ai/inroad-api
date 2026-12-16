"""What agents gets to tailor a resume to one role: the role as the company's
research lists it, what the company does, and the resume's own words. Never
the person's contact details."""

from __future__ import annotations

import pytest

from app.core.errors import AppError
from app.schemas.dossier import CompanyDossier, CompanyProfile, HiringResult, RolePosting
from app.services import agent_tailor
from app.services import companies as companies_service
from tests.goal_helpers import goal_id_for
from tests.helpers import make_user
from tests.test_outreach import _make_profile


async def _company(db, owner):
    dossier = CompanyDossier(
        domain="acme.com",
        profile=CompanyProfile(what_it_does="Builds reusable rockets."),
        hiring=HiringResult(
            is_hiring=True,
            role_postings=[
                RolePosting(title="Data Engineer", skills=["Spark"]),
                RolePosting(
                    title="Platform Engineer", skills=["Go", "Postgres"], location="Remote"
                ),
            ],
        ),
    )
    return await companies_service.save_research_result(
        db, user_id=owner, goal_id=await goal_id_for(db, owner), dossier=dossier
    )


async def test_the_input_is_the_named_role_the_company_and_the_resume_without_contacts(
    db_session,
):
    owner = await make_user(db_session, "tailor@agents.test")
    await _make_profile(db_session, owner)
    company = await _company(db_session, owner)

    found = await agent_tailor.tailor_input(
        db_session,
        user_id=owner,
        goal_id=await goal_id_for(db_session, owner),
        company_id=company.id,
        role="platform engineer",
    )

    assert found["role"]["title"] == "Platform Engineer"
    assert found["role"]["skills"] == ["Go", "Postgres"]
    assert found["roles"] == ["Data Engineer", "Platform Engineer"]
    assert found["company"]["what_it_does"] == "Builds reusable rockets."
    assert found["resume"]["work_history"][0]["description"] == "Rebuilt the ingest pipeline."
    text = str(found)
    assert "ada@example.com" not in text and "555" not in text


async def test_no_resume_means_nothing_to_tailor(db_session):
    owner = await make_user(db_session, "tailor-none@agents.test")
    company = await _company(db_session, owner)
    with pytest.raises(AppError) as missing:
        await agent_tailor.tailor_input(
            db_session,
            user_id=owner,
            goal_id=await goal_id_for(db_session, owner),
            company_id=company.id,
            role=None,
        )
    assert missing.value.code == "no_resume"


async def test_tailoring_is_started_and_read_through_the_api():
    import httpx

    from app.main import app

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        paths = (await client.get("/openapi.json")).json()["paths"]
    assert "post" in paths["/api/companies/{company_id}/tailor"]
    assert "get" in paths["/api/tailor/{job_id}"]
