"""/internal/v1: inroad-agents' tools. Service token only, scoped, every read
and write limited to the user named, and run writes only on a run handed off
to agents."""

from __future__ import annotations

import uuid

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.inbound_auth.service_auth import get_service_auth
from app.core.inbound_auth.service_auth_keys import build_binding
from app.core.settings import settings
from app.db import pipeline_run as pipeline_run_db
from app.db.session import get_db
from app.main import app
from app.schemas.profile import ProfileUpsert
from app.services import agent_capability, pipeline_runs
from app.services import profile as profile_service
from tests.agents_tokens import AGENTS, Issuer, bearer, trusted
from tests.goal_helpers import goal_id_for
from tests.helpers import make_user

STRANGER = Issuer("inroad-web", "k-web")


class _Caps:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def set(self, key: str, value: str, ex: int) -> None:
        self.values[key] = value

    async def get(self, key: str) -> str | None:
        return self.values.get(key)


@pytest.fixture
def caps(monkeypatch):
    store = _Caps()
    monkeypatch.setattr(agent_capability, "_override", store)
    return store


async def cap_for(user) -> dict[str, str]:
    return {"X-Inroad-Capability": await agent_capability.mint(user, ttl_seconds=60)}


@pytest.fixture
async def client(db_session, monkeypatch, caps):
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_service_auth] = lambda: build_binding(trusted(AGENTS.entry()))
    monkeypatch.setattr(settings, "agents_callers", ["inroad-agents"])
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test", headers=bearer()
        ) as c:
            yield c
    finally:
        app.dependency_overrides.clear()


async def test_without_keys_is_503(client):
    app.dependency_overrides[get_service_auth] = lambda: None
    response = await client.get(f"/internal/v1/users/{uuid.uuid4()}/context")
    assert response.status_code == 503


async def test_untrusted_issuer_is_401(client):
    response = await client.get(
        f"/internal/v1/users/{uuid.uuid4()}/context", headers=bearer(issuer=STRANGER)
    )
    assert response.status_code == 401


async def test_write_needs_write_scope(client, db_session):
    user = await make_user(db_session, "scope@example.com")
    response = await client.post(
        f"/internal/v1/users/{user}/goals/order",
        json={"goal_ids": [str(uuid.uuid4())]},
        headers={**bearer("tools:read"), **(await cap_for(user))},
    )
    assert response.json()["error"]["code"] == "insufficient_scope"


async def test_context_has_goals_and_keeps_identity_out_of_the_profile(client, db_session):
    user = await make_user(db_session, "ctx@example.com")
    goal_id = await goal_id_for(db_session, user)
    body = (
        await client.get(f"/internal/v1/users/{user}/context", headers=await cap_for(user))
    ).json()
    assert [g["id"] for g in body["goals"]] == [str(goal_id)]
    # Name and email only in the `user` block, for agents' observability records.
    assert body["user"] == {"name": None, "email": "ctx@example.com"}
    rest = {k: v for k, v in body.items() if k != "user"}
    assert "ctx@example.com" not in str(rest)


async def test_llm_choice_defaults_to_platform(client, db_session):
    user = await make_user(db_session, "llm@example.com")
    headers = {**bearer("tools:read llm:keys"), **(await cap_for(user))}
    body = (
        await client.get(f"/internal/v1/users/{user}/llm/agent_concierge", headers=headers)
    ).json()
    assert body == {"source": "platform", "provider": None, "model": None, "api_key": None}


async def test_unknown_purpose_is_rejected(client):
    user = uuid.uuid4()
    headers = {**bearer("tools:read llm:keys"), **(await cap_for(user))}
    response = await client.get(f"/internal/v1/users/{user}/llm/outreach_draft", headers=headers)
    assert response.status_code == 422


async def test_save_matches_on_own_goal(client, db_session):
    user = await make_user(db_session, "save@example.com")
    goal_id = await goal_id_for(db_session, user)
    response = await client.post(
        f"/internal/v1/users/{user}/goals/{goal_id}/matches",
        json={"matches": [{"domain": "Example.COM", "fit_score": 80, "fit_reasons": ["role"]}]},
        headers=await cap_for(user),
    )
    assert response.status_code == 200
    assert len(response.json()["company_ids"]) == 1


async def test_saved_matches_get_researched_like_the_fixed_pipeline(
    client, db_session, monkeypatch
):
    # Today ranks reach-outs by a score read from research; an unresearched match never shows.
    from app.services import agent_research

    class _Pool:
        jobs: list[tuple] = []

        async def enqueue_job(self, name, *args, **kwargs):
            self.jobs.append((name, *args))

        async def set(self, *args, **kwargs):
            return None

        async def mget(self, keys):
            return [None] * len(keys)

    pool = _Pool()
    monkeypatch.setattr(agent_research, "get_arq_pool", lambda: pool)
    user = await make_user(db_session, "research@example.com")
    goal_id = await goal_id_for(db_session, user)
    url = f"/internal/v1/users/{user}/goals/{goal_id}/matches"
    matches = {
        "matches": [
            {"domain": f"m{i}.example", "fit_score": score}
            for i, score in enumerate([40, 90, 70, 60, 80, 50, 30, 20])
        ]
    }

    assert (await client.post(url, json=matches, headers=await cap_for(user))).status_code == 200
    # One job, best fits first, no more than sourcing's research quota allows per save.
    assert pool.jobs == [
        (
            "research_agent_matches",
            str(user),
            str(goal_id),
            ["m1.example", "m4.example", "m2.example", "m3.example", "m5.example", "m0.example"],
        )
    ]


async def test_a_failed_research_start_still_saves_the_matches(client, db_session, monkeypatch):
    from app.services import agent_research

    class _Down:
        async def enqueue_job(self, *args, **kwargs):
            raise ConnectionError("redis down")

        async def set(self, *args, **kwargs):
            raise ConnectionError("redis down")

    monkeypatch.setattr(agent_research, "get_arq_pool", lambda: _Down())
    user = await make_user(db_session, "research-down@example.com")
    goal_id = await goal_id_for(db_session, user)
    response = await client.post(
        f"/internal/v1/users/{user}/goals/{goal_id}/matches",
        json={"matches": [{"domain": "three.example"}]},
        headers=await cap_for(user),
    )
    assert response.status_code == 200 and len(response.json()["company_ids"]) == 1


async def test_save_matches_on_someone_elses_goal_is_404(client, db_session):
    owner = await make_user(db_session, "owner@example.com")
    other = await make_user(db_session, "other@example.com")
    goal_id = await goal_id_for(db_session, owner)
    response = await client.post(
        f"/internal/v1/users/{other}/goals/{goal_id}/matches",
        json={"matches": [{"domain": "x.example"}]},
        headers=await cap_for(other),
    )
    assert response.status_code == 404


async def test_finish_only_a_handed_off_running_run(client, db_session):
    user = await make_user(db_session, "run@example.com")
    goal_id = await goal_id_for(db_session, user)
    run = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=user, goal_id=goal_id, kind="company_match"
    )
    body = {"user_id": str(user), "status": "completed"}
    cap = await cap_for(user)
    assert (
        await client.post(f"/internal/v1/runs/{run.id}/finish", json=body, headers=cap)
    ).status_code == 404

    await pipeline_run_db.claim_run(db_session, run_id=run.id)
    await pipeline_run_db.mark_handed_off(
        db_session, user_id=user, run_id=run.id, to="inroad-agents"
    )
    assert (
        await client.post(f"/internal/v1/runs/{run.id}/finish", json=body, headers=cap)
    ).status_code == 204

    stranger_id = uuid.uuid4()
    stranger = {"user_id": str(stranger_id), "status": "completed"}
    assert (
        await client.post(
            f"/internal/v1/runs/{run.id}/finish", json=stranger, headers=await cap_for(stranger_id)
        )
    ).status_code == 404


async def test_reorder_sets_priority(client, db_session):
    user = await make_user(db_session, "order@example.com")
    first = await goal_id_for(db_session, user)
    response = await client.post(
        f"/internal/v1/users/{user}/goals/order",
        json={"goal_ids": [str(first)]},
        headers=await cap_for(user),
    )
    assert response.status_code == 204
    body = (
        await client.get(f"/internal/v1/users/{user}/context", headers=await cap_for(user))
    ).json()
    assert body["goals"][0]["priority"] == 1


async def test_ask_is_503_when_agents_disabled(db_session, monkeypatch):
    monkeypatch.setattr(settings, "agents_enabled", False)
    from app.core.auth import require_user_id

    app.dependency_overrides[require_user_id] = lambda: uuid.uuid4()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            response = await c.post("/api/ask/threads/thread-0001/messages", json={"text": "hi"})
        assert response.status_code == 503
    finally:
        app.dependency_overrides.clear()


async def test_match_url_must_be_http(client, db_session):
    user = await make_user(db_session, "url@example.com")
    goal_id = await goal_id_for(db_session, user)
    response = await client.post(
        f"/internal/v1/users/{user}/goals/{goal_id}/matches",
        json={"matches": [{"domain": "x.example", "matched_role_url": "javascript:alert(1)"}]},
        headers=await cap_for(user),
    )
    assert response.status_code == 422


def test_resume_is_rate_limited_like_messages():
    from app.routers.ask import router

    limited = {
        route.path: any(
            "limit" in getattr(d.dependency, "__qualname__", "") for d in route.dependencies
        )
        for route in router.routes
    }
    assert limited["/api/ask/threads/{thread_id}/messages"]
    assert limited["/api/ask/threads/{thread_id}/resume"]


async def test_context_needs_a_capability_for_that_user(client, db_session):
    user = await make_user(db_session, "cap1@example.com")
    other = await make_user(db_session, "cap2@example.com")
    assert (await client.get(f"/internal/v1/users/{user}/context")).status_code == 403
    response = await client.get(f"/internal/v1/users/{user}/context", headers=await cap_for(other))
    assert response.status_code == 403
    response = await client.get(f"/internal/v1/users/{user}/context", headers=await cap_for(user))
    assert response.status_code == 200


async def test_keys_need_their_own_scope(client, db_session):
    user = await make_user(db_session, "keys@example.com")
    headers = {**bearer("tools:read tools:write"), **(await cap_for(user))}
    response = await client.get(f"/internal/v1/users/{user}/llm/agent_concierge", headers=headers)
    assert response.json()["error"]["code"] == "insufficient_scope"


async def test_saved_matches_show_on_the_run(client, db_session):
    from app.services import matching as matching_service

    user = await make_user(db_session, "runmatch@example.com")
    goal_id = await goal_id_for(db_session, user)
    run = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=user, goal_id=goal_id, kind="company_match"
    )
    await pipeline_run_db.claim_run(db_session, run_id=run.id)
    await pipeline_run_db.mark_handed_off(
        db_session, user_id=user, run_id=run.id, to="inroad-agents"
    )
    for domain in ("a-match.example", "b-match.example"):
        response = await client.post(
            f"/internal/v1/users/{user}/goals/{goal_id}/matches",
            json={
                "run_id": str(run.id),
                "matches": [{"domain": domain, "matched_role_title": "Backend Engineer"}],
            },
            headers=await cap_for(user),
        )
        assert response.status_code == 200
    result = await matching_service.get_match_run(
        db_session, user_id=user, goal_id=goal_id, run_id=run.id
    )
    assert len(result.matched_company_ids) == 2


async def test_agent_purposes_can_be_saved(db_session):
    from app.db import llm_assignments as llm_assignments_db

    user = await make_user(db_session, "purpose@example.com")
    await llm_assignments_db.upsert_assignment(
        db_session, user_id=user, purpose="agent_concierge", provider="openai", model="gpt-6-luna"
    )


async def test_new_and_unlisted_goals_sort_after_ordered_ones(client, db_session):
    from app.goals import db as goals_db

    user = await make_user(db_session, "prio@example.com")
    await goals_db.create_goal(
        db_session, user_id=user, journey="job_seeker", title="One", intent={}
    )
    second = await goals_db.create_goal(
        db_session, user_id=user, journey="founder", title="Two", intent={}
    )
    await goals_db.set_priorities(db_session, user_id=user, ordered_ids=[second.id])
    third = await goals_db.create_goal(
        db_session, user_id=user, journey="job_seeker", title="Three", intent={}
    )
    titles = [g.title for g in await goals_db.list_goals(db_session, user_id=user)]
    assert titles == ["Two", "One", "Three"]
    assert third.priority == 3


async def test_capability_works_without_the_arq_pool(monkeypatch):
    """The API worker (where hand-offs mint) never starts the arq pool."""
    monkeypatch.setattr(agent_capability, "_override", None)
    monkeypatch.setattr(agent_capability, "_client", None)
    monkeypatch.setattr(settings, "redis_url", "redis://localhost:6379/7")
    user = uuid.uuid4()
    token = await agent_capability.mint(user, ttl_seconds=30)
    assert await agent_capability.allows(token, user)
    assert not await agent_capability.allows(token, uuid.uuid4())


async def test_hand_off_sends_agents_the_run_and_a_capability(db_session, monkeypatch, caps):
    from app.jobs.pipeline_job import HANDED_OFF
    from app.services import agent_handoff, agents_client

    sent: dict = {}

    async def fake_call(method, path, *, scope, json=None, params=None):
        sent.update(json)

        class _R:
            status_code = 202

        return _R()

    monkeypatch.setattr(agents_client, "call", fake_call)
    user = await make_user(db_session, "handoff@example.com")
    goal_id = await goal_id_for(db_session, user)
    run = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=user, goal_id=goal_id, kind="company_match"
    )
    outcome = await agent_handoff.hand_off(
        db_session,
        run_id=run.id,
        user_id=user,
        goal_id=goal_id,
        journey="job_seeker",
        kind="company_match",
    )
    assert outcome is HANDED_OFF
    assert sent["run_id"] == str(run.id)
    assert await agent_capability.allows(sent["capability"], user)


async def test_daily_drafts_only_on_the_users_own_goal(client, db_session):
    owner = await make_user(db_session, "drafts-owner@example.com")
    other = await make_user(db_session, "drafts-other@example.com")
    goal_id = await goal_id_for(db_session, owner)
    response = await client.post(
        f"/internal/v1/users/{other}/goals/{goal_id}/drafts",
        json={"limit": 2},
        headers=await cap_for(other),
    )
    assert response.status_code == 404
    response = await client.post(
        f"/internal/v1/users/{owner}/goals/{goal_id}/drafts",
        json={"limit": 9},
        headers=await cap_for(owner),
    )
    assert response.status_code == 422


async def test_founder_matches_are_not_researched(client, db_session, monkeypatch):
    # Founder customers don't show on a founder screen, and research spends sourcing's people quota.
    from app.services import agent_research

    class _Pool:
        jobs: list[tuple] = []

        async def enqueue_job(self, name, *args, **kwargs):
            self.jobs.append((name, *args))

        async def set(self, *args, **kwargs):
            return None

        async def mget(self, keys):
            return [None] * len(keys)

    pool = _Pool()
    monkeypatch.setattr(agent_research, "get_arq_pool", lambda: pool)
    user = await make_user(db_session, "founder-save@example.com")
    goal_id = await goal_id_for(db_session, user, "founder")
    response = await client.post(
        f"/internal/v1/users/{user}/goals/{goal_id}/matches",
        json={"matches": [{"domain": "clinic.example", "fit_score": 70}]},
        headers=await cap_for(user),
    )
    assert response.status_code == 200 and pool.jobs == []


async def test_context_carries_years_of_experience_for_the_seniority_rule(db_session, monkeypatch):
    # Agents mirrors match_fit.seniority_fit; without years it can't tell a staff role from a fit.
    from app.pipelines.state import ProfileSnapshot
    from app.services import agent_tools

    async def snapshot(db, *, user_id):
        return ProfileSnapshot(target_roles=["Backend Engineer"], summary="8 years of experience")

    monkeypatch.setattr(agent_tools.profile_service, "find_snapshot", snapshot)
    user = await make_user(db_session, "years@example.com")

    context = await agent_tools.context(db_session, user_id=user)

    assert context.profile is not None and context.profile.experience_years == 8.0


async def test_profile_found_is_read_for_the_user_the_capability_names(
    client, db_session, monkeypatch
):
    pool = []

    class _Pool:
        async def enqueue_job(self, name, *args):
            pool.append(args)

    monkeypatch.setattr(pipeline_runs, "get_arq_pool", lambda: _Pool())
    user = await make_user(db_session, "found-own@example.com")
    other = await make_user(db_session, "found-other@example.com")
    for owner, email in ((user, "found-own@example.com"), (other, "found-other@example.com")):
        await profile_service.save_profile(
            db_session,
            user_id=owner,
            data=ProfileUpsert(first_name="Ada", last_name="L", email=email),
        )

    refused = await client.post(
        f"/internal/v1/users/{other}/profile-found", json={}, headers=await cap_for(user)
    )
    looked = await client.post(
        f"/internal/v1/users/{user}/profile-found", json={}, headers=await cap_for(user)
    )

    assert refused.status_code in (401, 403) and looked.json()["status"] == "pending"
    assert len(pool) == 1


async def test_research_and_people_routes_are_the_users_own(client, db_session, monkeypatch):
    from app.services import agent_research
    from app.services.connectors import enrichment
    from tests.test_agent_research import _Redis

    async def no_keys(db, *, user_id):
        return {}

    monkeypatch.setattr(agent_research, "get_arq_pool", lambda: _Redis())
    monkeypatch.setattr(enrichment, "resolve_credentials", no_keys)
    owner = await make_user(db_session, "rp-owner@example.com")
    other = await make_user(db_session, "rp-other@example.com")
    goal_id = await goal_id_for(db_session, owner)
    base = f"/internal/v1/users/{owner}/goals/{goal_id}"
    body = {"domains": ["a.example"]}

    assert (
        await client.post(f"{base}/research", json=body, headers=await cap_for(owner))
    ).json() == {"queued": []}
    people = await client.post(f"{base}/people", json=body, headers=await cap_for(owner))
    assert people.json() == {"items": [{"domain": "a.example", "outcome": "no_key"}]}
    stranger = await client.post(
        f"/internal/v1/users/{other}/goals/{goal_id}/people",
        json=body,
        headers=await cap_for(other),
    )
    assert stranger.status_code == 404


async def test_founder_stages_only_for_a_run_handed_off_on_that_goal(
    client, db_session, monkeypatch
):
    from app.pipelines.founder_customers.services import agent_stages
    from tests.career_arc_builders import FakeRedis

    fake = FakeRedis()
    monkeypatch.setattr(agent_stages, "get_arq_pool", lambda: fake)
    user = await make_user(db_session, "stages@example.com")
    goal_id = await goal_id_for(db_session, user)
    run = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=user, goal_id=goal_id, kind="founder_customers"
    )
    cap = await cap_for(user)
    path = f"/internal/v1/users/{user}/goals/{goal_id}/founder/runs/{run.id}/stages/buyers"
    assert (await client.post(path, headers=cap)).status_code == 404  # not handed off

    await pipeline_run_db.claim_run(db_session, run_id=run.id)
    await pipeline_run_db.mark_handed_off(
        db_session, user_id=user, run_id=run.id, to="inroad-agents"
    )
    started = await client.post(path, headers=cap)
    assert started.status_code == 202 and started.json()["status"] == "queued"
    assert (await client.get(path, headers=cap)).json()["status"] == "queued"

    other_goal = (
        f"/internal/v1/users/{user}/goals/{uuid.uuid4()}/founder/runs/{run.id}/stages/buyers"
    )
    assert (await client.post(other_goal, headers=cap)).status_code == 404


async def test_founder_stages_refuse_a_job_search_run(client, db_session):
    user = await make_user(db_session, "stages-kind@example.com")
    goal_id = await goal_id_for(db_session, user)
    run = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=user, goal_id=goal_id, kind="company_match"
    )
    await pipeline_run_db.claim_run(db_session, run_id=run.id)
    await pipeline_run_db.mark_handed_off(
        db_session, user_id=user, run_id=run.id, to="inroad-agents"
    )
    path = f"/internal/v1/users/{user}/goals/{goal_id}/founder/runs/{run.id}/result"
    assert (await client.post(path, headers=await cap_for(user))).status_code == 404


async def _profile(db_session, email: str, **values):
    from app.db import profiles as profiles_db

    user = await make_user(db_session, email)
    base = {"first_name": "Test", "last_name": "User", "email": email, "phone": "+440000000"}
    await profiles_db.upsert_profile(db_session, user_id=user, values={**base, **values})
    return user


async def test_a_goal_is_renamed_not_added(client, db_session):
    user = await make_user(db_session, "rename@example.com")
    goal_id = await goal_id_for(db_session, user)

    response = await client.patch(
        f"/internal/v1/users/{user}/goals/{goal_id}",
        json={"title": "DevOps engineer"},
        headers=await cap_for(user),
    )

    assert response.status_code == 200
    assert response.json()["id"] == str(goal_id) and response.json()["title"] == "DevOps engineer"
    context = (
        await client.get(f"/internal/v1/users/{user}/context", headers=await cap_for(user))
    ).json()
    assert [g["title"] for g in context["goals"]] == ["DevOps engineer"]


async def test_renaming_into_another_goals_title_is_409(client, db_session):
    from app.goals import db as goals_db

    user = await make_user(db_session, "dupe@example.com")
    goal_id = await goal_id_for(db_session, user)
    await goals_db.create_goal(
        db_session, user_id=user, journey="job_seeker", title="DevOps engineer", intent={}
    )

    response = await client.patch(
        f"/internal/v1/users/{user}/goals/{goal_id}",
        json={"title": "devops engineer"},
        headers=await cap_for(user),
    )

    assert response.status_code == 409


async def test_someone_elses_goal_cannot_be_renamed(client, db_session):
    user = await make_user(db_session, "mine@example.com")
    other = await make_user(db_session, "theirs@example.com")
    theirs = await goal_id_for(db_session, other)

    response = await client.patch(
        f"/internal/v1/users/{user}/goals/{theirs}",
        json={"title": "Mine now"},
        headers=await cap_for(user),
    )

    assert response.status_code == 404


async def test_new_target_roles_change_the_goal_and_the_profile_it_follows(client, db_session):
    from app.db import profiles as profiles_db
    from app.journeys.job_seeker import service as job_seeker

    user = await _profile(db_session, "roles@example.com", target_roles=["Backend Engineer"])
    goal = await job_seeker.default_goal(db_session, user_id=user)

    response = await client.patch(
        f"/internal/v1/users/{user}/goals/{goal.id}",
        json={"title": "DevOps engineer", "target_roles": ["DevOps Engineer"]},
        headers=await cap_for(user),
    )

    assert response.json()["intent"]["target_roles"] == ["DevOps Engineer"]
    profile = await profiles_db.get_profile_by_user_id(db_session, user_id=user)
    assert profile is not None and profile.target_roles == ["DevOps Engineer"]
    # The default goal is re-synced from the profile on every read; it must keep the edit.
    again = await job_seeker.default_goal(db_session, user_id=user)
    assert again.intent["target_roles"] == ["DevOps Engineer"]


async def test_search_preferences_update_the_profile_and_the_job_goals(client, db_session):
    from app.db import profiles as profiles_db
    from app.journeys.job_seeker import service as job_seeker

    user = await _profile(
        db_session,
        "prefs@example.com",
        work_preference=["onsite"],
        regions=["us"],
        location="Karachi, PK",
    )
    goal = await job_seeker.default_goal(db_session, user_id=user)

    response = await client.patch(
        f"/internal/v1/users/{user}/search-preferences",
        json={
            "work_preference": ["onsite", "relocation"],
            "regions": ["us", "canada"],
            "excluded_places": ["il"],
        },
        headers=await cap_for(user),
    )

    assert response.status_code == 200
    profile = await profiles_db.get_profile_by_user_id(db_session, user_id=user)
    assert profile is not None
    assert profile.work_preference == ["onsite", "relocation"]
    assert profile.regions == ["us", "canada"] and profile.excluded_places == ["IL"]
    assert profile.location == "Karachi, PK"  # not sent, so not touched
    after = (
        await client.get(f"/internal/v1/users/{user}/context", headers=await cap_for(user))
    ).json()["goals"]
    assert [g["id"] for g in after] == [str(goal.id)]
    assert after[0]["intent"]["regions"] == ["us", "canada"]
    assert after[0]["intent"]["excluded_places"] == ["IL"]


async def test_an_unknown_region_is_refused(client, db_session):
    user = await _profile(db_session, "bad@example.com")

    response = await client.patch(
        f"/internal/v1/users/{user}/search-preferences",
        json={"regions": ["mars"]},
        headers=await cap_for(user),
    )

    assert response.status_code == 422


async def test_search_preferences_need_a_profile(client, db_session):
    user = await make_user(db_session, "noprofile@example.com")

    response = await client.patch(
        f"/internal/v1/users/{user}/search-preferences",
        json={"regions": ["canada"]},
        headers=await cap_for(user),
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "profile_required"


async def test_context_gives_country_codes_and_the_field_never_licences(client, db_session):
    from app.goals import db as goals_db

    user = await _profile(
        db_session,
        "ctx-field@example.com",
        location="Lahore, Pakistan",
        target_roles=["ICU Staff Nurse"],
        shifts=["night"],
        resume_parsed_json={"certificates": [{"name": "PNC Registered Nurse", "issuer": "PNC"}]},
    )
    await goals_db.create_goal(
        db_session,
        user_id=user,
        journey="job_seeker",
        title="Dubai",
        intent={"location": "Dubai", "target_roles": ["ICU Staff Nurse"]},
    )
    body = (
        await client.get(f"/internal/v1/users/{user}/context", headers=await cap_for(user))
    ).json()
    profile = body["profile"]
    assert (profile["country"], profile["career_field"], profile["field_label"]) == (
        "PK",
        "nursing",
        "Nursing",
    )
    assert profile["shifts"] == ["night"]
    assert "AE" in {g["country"] for g in body["goals"]}
    assert "PNC" not in str(body)
    assert body["readiness"] is None  # the readiness check is off


async def test_context_carries_readiness_when_it_is_on(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "job_seeker_readiness_enabled", True)
    user = await _profile(db_session, "ctx-ready@example.com", target_roles=["Staff Nurse"])
    await goal_id_for(db_session, user)
    body = (
        await client.get(f"/internal/v1/users/{user}/context", headers=await cap_for(user))
    ).json()
    readiness = body["readiness"]
    assert 0 <= readiness["score"] <= 100 and readiness["asks"]


async def test_profile_details_are_checked_and_saved(client, db_session):
    user = await _profile(db_session, "details@example.com", target_roles=["Staff Nurse"])
    path = f"/internal/v1/users/{user}/profile-details"
    cap = await cap_for(user)

    saved = await client.patch(
        path,
        json={"career_field": "nursing", "specialties": ["ICU"], "shifts": ["night"], "years": 6},
        headers=cap,
    )
    assert saved.status_code == 200
    assert (saved.json()["specialties"], saved.json()["shifts"]) == (["ICU"], ["night"])
    assert saved.json()["experience_years"] == 6

    assert (
        await client.patch(path, json={"career_field": "astronaut"}, headers=cap)
    ).status_code == 422
    assert (
        await client.patch(path, json={"shifts": ["sometimes"]}, headers=cap)
    ).status_code == 422
    assert (await client.patch(path, json={}, headers=cap)).status_code == 422


async def test_profile_details_need_a_profile(client, db_session):
    user = await make_user(db_session, "details-none@example.com")
    response = await client.patch(
        f"/internal/v1/users/{user}/profile-details",
        json={"shifts": ["day"]},
        headers=await cap_for(user),
    )
    assert response.status_code == 409


async def test_job_search_stages_only_on_its_own_handed_off_run(client, db_session, monkeypatch):
    from app.pipelines.job_seeker.services import agent_search
    from tests.career_arc_builders import FakeRedis

    fake = FakeRedis()
    monkeypatch.setattr(agent_search, "get_arq_pool", lambda: fake)
    user = await make_user(db_session, "job-stages@example.com")
    goal_id = await goal_id_for(db_session, user)
    cap = await cap_for(user)

    opened = await client.post(
        f"/internal/v1/users/{user}/goals/{goal_id}/job-seeker/runs", headers=cap
    )
    assert opened.status_code == 201
    run_id = opened.json()["run_id"]
    path = f"/internal/v1/users/{user}/goals/{goal_id}/job-seeker/runs/{run_id}/stages/search"
    started = await client.post(path, headers=cap)
    assert started.status_code == 202
    assert fake.enqueued == [("job_seeker_agent_stage_job", (run_id, str(user), "search"))]
    assert (await client.get(path, headers=cap)).json()["status"] == "queued"

    other_goal = path.replace(str(goal_id), str(uuid.uuid4()))
    assert (await client.post(other_goal, headers=cap)).status_code == 404
    unknown = path.replace("/search", "/drafts")
    assert (await client.post(unknown, headers=cap)).status_code == 422

    stranger = await make_user(db_session, "job-stages-other@example.com")
    theirs = path.replace(str(user), str(stranger), 1)
    assert (await client.post(theirs, headers=await cap_for(stranger))).status_code == 404


async def test_job_search_stages_refuse_a_founder_run(client, db_session):
    user = await make_user(db_session, "job-stages-founder@example.com")
    goal_id = await goal_id_for(db_session, user)
    run = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=user, goal_id=goal_id, kind="founder_customers"
    )
    await pipeline_run_db.claim_run(db_session, run_id=run.id)
    await pipeline_run_db.mark_handed_off(
        db_session, user_id=user, run_id=run.id, to="inroad-agents"
    )
    path = f"/internal/v1/users/{user}/goals/{goal_id}/job-seeker/runs/{run.id}/stages/search"
    assert (await client.post(path, headers=await cap_for(user))).status_code == 404


async def test_job_search_routes_need_a_capability(client, db_session):
    user = await make_user(db_session, "job-stages-cap@example.com")
    goal_id = await goal_id_for(db_session, user)
    response = await client.post(f"/internal/v1/users/{user}/goals/{goal_id}/job-seeker/runs")
    assert response.status_code == 403


@pytest.mark.parametrize(("status", "then"), [("paused", "paused"), ("finished", "done")])
async def test_ask_can_pause_or_finish_a_goal_and_resume_it(client, db_session, status, then):
    user = await make_user(db_session, f"pause-{status}@example.com")
    goal_id = await goal_id_for(db_session, user)
    url = f"/internal/v1/users/{user}/goals/{goal_id}"

    changed = await client.patch(url, json={"status": status}, headers=await cap_for(user))
    back = await client.patch(url, json={"status": "active"}, headers=await cap_for(user))

    assert changed.status_code == 200, changed.text
    assert changed.json()["status"] == then
    assert back.status_code == 200 and back.json()["status"] == "active"


async def test_a_run_agents_acts_on_is_marked_and_a_failed_one_says_what_happened(
    client, db_session
):
    user = await make_user(db_session, "seen@example.com")
    goal_id = await goal_id_for(db_session, user)
    run = await pipeline_run_db.create_handed_off_run(
        db_session, user_id=user, goal_id=goal_id, kind="company_match", to="inroad-agents"
    )

    response = await client.post(
        f"/internal/v1/runs/{run.id}/finish",
        json={"user_id": str(user), "status": "failed", "error_code": "source_failed"},
        headers=await cap_for(user),
    )

    assert response.status_code == 204
    await db_session.refresh(run)
    assert run.params == {"agents_seen": True}
    assert run.error.startswith("A data source did not answer")
