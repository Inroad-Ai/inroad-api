""" "Found for you", the partial edits Ask makes, and what setup now keeps. Providers
answer through httpx.MockTransport and the queue is a fake: nothing leaves the test."""

from __future__ import annotations

from uuid import uuid4

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from app.core.errors import AppError
from app.core.security import create_access_token
from app.db.session import get_db
from app.goals import dispatch
from app.main import app
from app.schemas.agents import ProfileDetailsIn
from app.schemas.onboarding import DraftRowIn, OnboardingCompleteIn, OnboardingDraftIn
from app.schemas.profile import ProfileOut, ProfileUpsert
from app.schemas.resume import ProjectEntry, WorkHistoryEntry
from app.services import agent_tools, pipeline_runs, profile_found
from app.services import profile as profile_service
from app.services.onboarding import complete, drafts, lookup
from tests.helpers import make_user


class FakePool:
    def __init__(self) -> None:
        self.enqueued: list[str] = []

    async def enqueue_job(self, name, *args):
        self.enqueued.append(name)


@pytest.fixture
def pool(monkeypatch):
    fake = FakePool()
    monkeypatch.setattr(pipeline_runs, "get_arq_pool", lambda: fake)
    monkeypatch.setattr(dispatch, "get_arq_pool", lambda: fake)
    return fake


def github_api(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if request.url.host != "api.github.com":
        return httpx.Response(404, json={})
    if path == "/search/users":
        return httpx.Response(200, json={"total_count": 1, "items": [{"login": "ada"}]})
    if path == "/users/ada":
        return httpx.Response(
            200,
            json={
                "html_url": "https://github.com/ada",
                "company": "@engines",
                "location": "London",
                "bio": "Writes compilers.",
                "avatar_url": "https://avatars.githubusercontent.com/u/1",
            },
        )
    if path == "/users/ada/social_accounts":
        return httpx.Response(
            200, json=[{"provider": "linkedin", "url": "https://linkedin.com/in/ada"}]
        )
    if path == "/users/ada/repos":
        return httpx.Response(
            200,
            json=[
                {
                    "name": "analyser",
                    "description": "Analytical engine tools",
                    "html_url": "https://github.com/ada/analyser",
                    "stargazers_count": 9,
                },
                {"name": "a-fork", "description": "Not theirs", "fork": True},
                {"name": "scratch", "description": None},
            ],
        )
    return httpx.Response(404, json={})


@pytest.fixture(autouse=True)
def providers(monkeypatch):
    monkeypatch.setattr(
        lookup, "build_http", lambda: httpx.AsyncClient(transport=httpx.MockTransport(github_api))
    )
    monkeypatch.setattr(
        lookup,
        "build_public_web",
        lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(404))
        ),
    )


async def _user(db_session, email="ada@example.com", **profile):
    user_id = await make_user(db_session, email)
    fields = {"first_name": "Ada", "last_name": "Lovelace", "email": email, **profile}
    await profile_service.save_profile(db_session, user_id=user_id, data=ProfileUpsert(**fields))
    return user_id


async def _looked_up(db_session, user_id):
    started = await profile_found.refresh(db_session, user_id=user_id)
    assert started.status == "pending"
    row = await profile_found.lookups_db.get(db_session, user_id=user_id)
    await profile_found.run(db_session, user_id=user_id, run_id=row.run_id, client=None)
    return await profile_found.get(db_session, user_id=user_id)


def _pick(found, **wanted):
    return next(s for s in found.suggestions if all(getattr(s, k) == v for k, v in wanted.items()))


async def test_one_lookup_is_queued_until_it_finishes(db_session, pool):
    user_id = await _user(db_session)

    assert (await profile_found.get(db_session, user_id=user_id)).status == "never"
    await profile_found.refresh(db_session, user_id=user_id)
    again = await profile_found.refresh(db_session, user_id=user_id)

    assert again.status == "pending" and pool.enqueued == ["profile_lookup_job"]


async def test_the_lookup_offers_details_and_writes_nothing(db_session, pool):
    user_id = await _user(db_session)

    found = await _looked_up(db_session, user_id)

    assert found.status == "ready"
    offered = {s.field: s.value for s in found.suggestions if s.kind == "detail"}
    assert offered["github_url"] == "https://github.com/ada"
    assert offered["linkedin_url"] == "https://www.linkedin.com/in/ada"
    assert offered["company"] == "engines"
    assert offered["photo_url"] == "https://avatars.githubusercontent.com/u/1"
    assert [s.value for s in found.suggestions if s.kind == "project"] == ["analyser"]
    profile = await profile_service.get_profile(db_session, user_id=user_id)
    assert profile.github_url is None and profile.company is None


async def test_only_accepted_details_are_saved_and_refusals_are_remembered(db_session, pool):
    user_id = await _user(db_session)
    found = await _looked_up(db_session, user_id)
    linkedin = _pick(found, field="linkedin_url")
    project = _pick(found, kind="project")
    company = _pick(found, field="company")

    decided = await profile_found.decide(
        db_session, user_id=user_id, accept=[linkedin.id, project.id], dismiss=[company.id]
    )

    assert decided.profile.linkedin_url == "https://www.linkedin.com/in/ada"
    assert [p.name for p in decided.profile.projects] == ["analyser"]
    assert decided.profile.company is None
    left = {s.id for s in decided.found.suggestions}
    assert not left & {linkedin.id, project.id, company.id}
    # A later lookup reads the same things and still does not offer the refused one.
    again = await _looked_up(db_session, user_id)
    assert company.id not in {s.id for s in again.suggestions}


async def test_a_street_address_is_never_offered_or_kept(db_session, pool, monkeypatch):
    def with_street(request):
        response = github_api(request)
        if request.url.path != "/users/ada":
            return response
        place = "House 12, Street 4, Lahore, Pakistan"
        return httpx.Response(200, json={**response.json(), "location": place})

    monkeypatch.setattr(
        lookup, "build_http", lambda: httpx.AsyncClient(transport=httpx.MockTransport(with_street))
    )
    user_id = await _user(db_session)

    found = await _looked_up(db_session, user_id)
    place = _pick(found, field="location")

    assert place.value == "Lahore, Pakistan"
    row = await profile_found.lookups_db.get(db_session, user_id=user_id)
    assert "Street" not in str(row.found)
    decided = await profile_found.decide(db_session, user_id=user_id, accept=[place.id], dismiss=[])
    assert decided.profile.location == "Lahore, Pakistan"
    assert "location" not in {s.field for s in decided.found.suggestions}


async def test_one_person_cannot_accept_into_anothers_profile(db_session, pool):
    ada = await _user(db_session)
    found = await _looked_up(db_session, ada)
    other = await _user(db_session, "grace@example.com")

    decided = await profile_found.decide(
        db_session, user_id=other, accept=[s.id for s in found.suggestions], dismiss=[]
    )

    assert decided.profile.github_url is None and decided.profile.projects == []


async def test_a_pasted_linkedin_link_is_offered_without_opening_it(db_session):
    user_id = await _user(db_session)

    def refuse(request):
        raise AssertionError(f"nothing should be fetched: {request.url}")

    web = httpx.AsyncClient(transport=httpx.MockTransport(refuse))
    found = await profile_found.add_link(
        db_session,
        user_id=user_id,
        url="linkedin.com/in/ada-lovelace",
        github_http=web,
        web_http=web,
        site_provider=None,
        resume_provider=None,
    )

    link = _pick(found, field="linkedin_url")
    assert link.value == "https://www.linkedin.com/in/ada-lovelace"
    assert link.source_name == "Link you added"


async def test_a_pasted_github_link_offers_the_picture_and_stays(db_session, pool, monkeypatch):
    user_id = await _user(db_session, "not-on-github@example.com")

    def cannot_place_the_address(request):
        if request.url.path.startswith("/search/"):
            return httpx.Response(200, json={"total_count": 0, "items": []})
        return github_api(request)

    monkeypatch.setattr(
        lookup,
        "build_http",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(cannot_place_the_address)),
    )
    web = httpx.AsyncClient(transport=httpx.MockTransport(github_api))

    found = await profile_found.add_link(
        db_session,
        user_id=user_id,
        url="github.com/ada",
        github_http=web,
        web_http=web,
        site_provider=None,
        resume_provider=None,
    )

    assert _pick(found, field="photo_url").value.startswith("https://avatars.")
    assert _pick(found, kind="project").value == "analyser"
    # A later lookup that cannot place the address still offers what was pasted.
    again = await _looked_up(db_session, user_id)
    assert {s.field for s in again.suggestions} >= {"photo_url", "github_url"}
    assert "analyser" in {s.value for s in again.suggestions}

    # Pasting the same link again stores nothing twice.
    before = len((await profile_found.lookups_db.get(db_session, user_id=user_id)).items)
    await profile_found.add_link(
        db_session,
        user_id=user_id,
        url="github.com/ada",
        github_http=web,
        web_http=web,
        site_provider=None,
        resume_provider=None,
    )
    assert len((await profile_found.lookups_db.get(db_session, user_id=user_id)).items) == before


async def test_a_page_that_gives_nothing_says_so(db_session):
    user_id = await _user(db_session)
    web = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(404)))

    with pytest.raises(AppError) as raised:
        await profile_found.add_link(
            db_session,
            user_id=user_id,
            url="https://nothing.example",
            github_http=web,
            web_http=web,
            site_provider=None,
            resume_provider=None,
        )

    assert raised.value.code == "nothing_found_at_link"


async def test_ask_changes_only_what_it_was_told(db_session):
    user_id = await _user(
        db_session,
        phone="+1 555 0100",
        skills=["Python"],
        projects=[ProjectEntry(name="Notes", description="Old words")],
        work_history=[WorkHistoryEntry(company="Engines", title="Analyst")],
    )

    brief = await agent_tools.update_profile_details(
        db_session,
        user_id=user_id,
        body=ProfileDetailsIn(
            headline="Founder",
            website_url="ada.example",
            add_skills=["python", "Go"],
            add_projects=[ProjectEntry(name="notes", description="New words")],
            add_experience=[WorkHistoryEntry(company="Introlee", title="Founder")],
        ),
    )

    saved = ProfileOut.from_profile(await profile_service.get_profile(db_session, user_id=user_id))
    assert saved.headline == "Founder" and saved.portfolio_url == "https://ada.example"
    assert saved.phone == "+1 555 0100" and saved.skills == ["Python", "Go"]
    assert [(p.name, p.description) for p in saved.projects] == [("notes", "New words")]
    assert [j.company for j in saved.work_history] == ["Introlee", "Engines"]
    # What agents get back names what is filled, never the link or the number.
    assert brief.headline == "Founder" and {"website", "phone", "projects"} <= set(brief.filled)
    sent = brief.model_dump_json()
    assert "ada.example" not in sent and "555 0100" not in sent


async def test_an_unknown_job_saves_nothing(db_session):
    user_id = await _user(db_session)

    with pytest.raises(AppError) as raised:
        await agent_tools.update_profile_details(
            db_session,
            user_id=user_id,
            body=ProfileDetailsIn(headline="Founder", remove_experience=["Nowhere"]),
        )

    assert raised.value.code == "profile_entry_not_found"
    assert (await profile_service.get_profile(db_session, user_id=user_id)).headline is None


async def test_chat_can_set_where_they_are(db_session):
    user_id = await _user(db_session)

    await agent_tools.update_profile_details(
        db_session, user_id=user_id, body=ProfileDetailsIn(location="Berlin, Germany")
    )

    saved = await profile_service.get_profile(db_session, user_id=user_id)
    assert saved.location == "Berlin, Germany"


@pytest.mark.parametrize("address", ["javascript:alert(1)", "not a link", "ftp://ada.example"])
async def test_ask_cannot_save_something_that_is_not_a_web_address(address):
    with pytest.raises(ValidationError):
        ProfileDetailsIn(website_url=address)


async def test_a_form_save_without_the_new_fields_keeps_them(db_session):
    user_id = await _user(db_session, headline="Founder", company="Introlee")

    await profile_service.save_profile(
        db_session,
        user_id=user_id,
        data=ProfileUpsert(first_name="Ada", last_name="L", email="ada@example.com"),
    )

    profile = await profile_service.get_profile(db_session, user_id=user_id)
    assert profile.headline == "Founder" and profile.company == "Introlee"


def test_a_picture_from_anywhere_else_is_refused():
    with pytest.raises(ValidationError):
        ProfileUpsert(
            first_name="Ada",
            last_name="L",
            email="ada@example.com",
            photo_url="https://tracker.example/pixel.png",
        )


async def test_finishing_setup_keeps_the_company_and_role_it_showed(db_session, pool):
    user_id = await make_user(db_session, f"{uuid4().hex}@example.com")
    await drafts.save_draft(
        db_session,
        user_id=user_id,
        body=OnboardingDraftIn(
            step=3,
            rows=[
                DraftRowIn(key="company", value="Analytical Engines"),
                DraftRowIn(key="role", value="Founder"),
            ],
        ),
    )

    done = await complete.complete(
        db_session,
        user_id=user_id,
        body=OnboardingCompleteIn(
            journey="explore",
            profile=ProfileUpsert(first_name="Ada", last_name="L", email="ada@example.com"),
            intent={"industry": "robotics"},
        ),
        start_search=False,
    )

    assert done.profile.company == "Analytical Engines" and done.profile.headline == "Founder"


async def test_the_routes_need_a_session_and_use_the_callers_profile(db_session, pool):
    user_id = await _user(db_session)
    app.dependency_overrides[get_db] = lambda: db_session
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            assert (await client.get("/api/profile/found")).status_code == 401
            headers = {"Authorization": f"Bearer {create_access_token(user_id=user_id)}"}
            response = await client.get("/api/profile/found", headers=headers)
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200 and response.json()["status"] == "never"
