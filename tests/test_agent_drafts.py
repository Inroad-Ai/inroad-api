"""The daily drafts agents asks for: a first message for the best new
companies with a contact, the next follow-up where a sent message went quiet,
nothing for an item that already has a draft waiting, never more than asked.
Nothing is sent; drafts wait in Review."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.core.errors import AppError
from app.db import outreach as outreach_db
from app.schemas.company import CompanyStage
from app.services import agent_research, agent_tools, today
from app.services import outreach as outreach_service
from tests.goal_helpers import goal_id_for
from tests.test_contacts import _owner
from tests.test_today import _age_contact, _company


def _record(monkeypatch, fail_for: set[str] | None = None) -> list[tuple[str, int]]:
    calls: list[tuple[str, int]] = []

    async def start(db, *, user_id, goal_id, person_id, sequence_index=0):
        if str(person_id) in (fail_for or set()):
            raise AppError("person_do_not_contact", "closed", status_code=409)
        calls.append((str(person_id), sequence_index))

    monkeypatch.setattr(outreach_service, "start_outreach_draft_run", start)
    return calls


async def _person_for(db, owner, domain: str) -> str:
    queue = await today.queue(db, user_id=owner, goal_id=await goal_id_for(db, owner))
    return str(next(i for i in queue.items if i.domain == domain).contact.person_id)


async def test_first_messages_for_new_companies_and_follow_ups_where_quiet(db_session, monkeypatch):
    calls = _record(monkeypatch)
    owner = await _owner(db_session, "daily@drafts.test")
    goal_id = await goal_id_for(db_session, owner)
    await _company(db_session, owner, "fresh.com")
    quiet = await _company(db_session, owner, "quiet.com", CompanyStage.contacted)
    await _age_contact(db_session, owner, quiet, 9)
    quiet_person = await _person_for(db_session, owner, "quiet.com")
    await outreach_db.upsert_drafts(
        db_session,
        user_id=owner,
        person_id=quiet_person,
        drafts=[{"channel": c, "sequence_index": 0, "body": "Hi"} for c in ("email", "linkedin")],
        goal_id=goal_id,
    )
    for channel in ("email", "linkedin"):
        await outreach_db.mark_sent(
            db_session,
            user_id=owner,
            person_id=quiet_person,
            channel=channel,
            sequence_index=0,
            goal_id=goal_id,
        )
    # Sent nine days ago, so the follow-up is due.
    for draft in await outreach_db.list_drafts(
        db_session, user_id=owner, person_id=quiet_person, goal_id=goal_id
    ):
        draft.sent_at = datetime.now(UTC) - timedelta(days=9)
    await db_session.commit()

    started = await agent_tools.draft_today(db_session, user_id=owner, goal_id=goal_id, limit=3)

    fresh_person = await _person_for(db_session, owner, "fresh.com")
    assert sorted(calls) == sorted([(quiet_person, 1), (fresh_person, 0)])
    assert {(s.domain, s.kind) for s in started} == {
        ("quiet.com", "follow_up"),
        ("fresh.com", "reach_out"),
    }


async def test_a_waiting_draft_a_closed_person_and_the_limit_are_respected(db_session, monkeypatch):
    owner = await _owner(db_session, "limit@drafts.test")
    goal_id = await goal_id_for(db_session, owner)
    for domain in ("a.com", "b.com", "c.com", "d.com"):
        await _company(db_session, owner, domain)
    waiting = await _person_for(db_session, owner, "a.com")
    await outreach_db.upsert_drafts(
        db_session,
        user_id=owner,
        person_id=waiting,
        drafts=[{"channel": "email", "sequence_index": 0, "body": "Hi"}],
        goal_id=goal_id,
    )
    closed = await _person_for(db_session, owner, "b.com")
    calls = _record(monkeypatch, fail_for={closed})

    started = await agent_tools.draft_today(db_session, user_id=owner, goal_id=goal_id, limit=1)

    assert len(calls) == 1 and len(started) == 1
    assert calls[0][0] not in (waiting, closed)


async def test_no_drafts_for_a_founder_goal(db_session, monkeypatch):
    calls = _record(monkeypatch)
    owner = await _owner(db_session, "founder@drafts.test")
    goal_id = await goal_id_for(db_session, owner, "founder")
    assert await agent_tools.draft_today(db_session, user_id=owner, goal_id=goal_id, limit=3) == []
    assert calls == []


async def test_the_daily_drafts_retry_research_the_quota_dropped(db_session, monkeypatch):
    from app.services import companies as companies_service

    _record(monkeypatch)
    jobs: list[tuple] = []

    class _Pool:
        async def enqueue_job(self, name, *args, **kwargs):
            jobs.append((name, *args))

        async def set(self, *args, **kwargs):
            return None

        async def mget(self, keys):
            return [None] * len(keys)

    monkeypatch.setattr(agent_research, "get_arq_pool", lambda: _Pool())
    owner = await _owner(db_session, "retry@drafts.test")
    goal_id = await goal_id_for(db_session, owner)
    for domain, via in (("bare.example", "agents"), ("mine.example", None)):
        await companies_service.save_matched_company(
            db_session,
            user_id=owner,
            goal_id=goal_id,
            domain=domain,
            matched_role_title=None,
            matched_role_url=None,
            matched_posted_text=None,
            verified_via=via,
        )

    await agent_tools.draft_today(db_session, user_id=owner, goal_id=goal_id, limit=3)

    assert jobs == [("research_agent_matches", str(owner), str(goal_id), ["bare.example"])]


async def test_a_project_drafts_its_own_companies_even_when_today_leaves_them_out(
    db_session, monkeypatch
):
    # The person asked for these companies; a project doesn't wait for Today's fit score.
    calls = _record(monkeypatch)
    owner = await _owner(db_session, "only@drafts.test")
    goal_id = await goal_id_for(db_session, owner)
    for domain in ("in.com", "out.com"):
        await _company(db_session, owner, domain)

    async def nothing_today(db, *, user_id, goal_id):
        from app.schemas.today import TodayQueue

        return TodayQueue(items=[])

    monkeypatch.setattr(agent_tools.today_service, "queue", nothing_today)

    started = await agent_tools.draft_today(
        db_session, user_id=owner, goal_id=goal_id, limit=5, domains=["in.com"]
    )

    assert [(s.domain, s.kind) for s in started] == [("in.com", "reach_out")]
    assert [seq for _, seq in calls] == [0]


async def test_a_project_skips_a_company_with_a_draft_waiting(db_session, monkeypatch):
    calls = _record(monkeypatch)
    owner = await _owner(db_session, "waiting@drafts.test")
    goal_id = await goal_id_for(db_session, owner)
    await _company(db_session, owner, "w.com")
    person = await _person_for(db_session, owner, "w.com")
    await outreach_db.upsert_drafts(
        db_session,
        user_id=owner,
        person_id=person,
        drafts=[{"channel": "email", "sequence_index": 0, "body": "Hi"}],
        goal_id=goal_id,
    )
    started = await agent_tools.draft_today(
        db_session, user_id=owner, goal_id=goal_id, limit=5, domains=["w.com"]
    )
    assert started == [] and calls == []


async def test_company_status_says_researched_and_whom_to_write_to(db_session, monkeypatch):
    from app.services import companies as companies_service
    from tests.test_agent_research import _Redis

    monkeypatch.setattr(agent_research, "get_arq_pool", lambda: _Redis())

    owner = await _owner(db_session, "status@drafts.test")
    goal_id = await goal_id_for(db_session, owner)
    await _company(db_session, owner, "done.com")
    await companies_service.save_matched_company(
        db_session,
        user_id=owner,
        goal_id=goal_id,
        domain="bare.com",
        matched_role_title=None,
        matched_role_url=None,
        matched_posted_text=None,
    )

    rows = await agent_tools.company_status(
        db_session, user_id=owner, goal_id=goal_id, domains=["done.com", "bare.com", "none.com"]
    )

    assert [(r.domain, r.researched, r.has_contact) for r in rows] == [
        ("done.com", True, True),
        ("bare.com", False, False),
    ]


async def test_the_daily_drafts_fall_back_to_the_best_fits_today_leaves_out(
    db_session, monkeypatch
):
    # Today lists a reach-out only with a matched role; without one the daily
    # review still drafts for the best-fit researched companies with a contact.
    calls = _record(monkeypatch)
    owner = await _owner(db_session, "fallback@drafts.test")
    goal_id = await goal_id_for(db_session, owner)
    for domain in ("one.com", "two.com"):
        await _company(db_session, owner, domain)

    async def nothing_today(db, *, user_id, goal_id):
        from app.schemas.today import TodayQueue

        return TodayQueue(items=[])

    monkeypatch.setattr(agent_tools.today_service, "queue", nothing_today)

    started = await agent_tools.draft_today(db_session, user_id=owner, goal_id=goal_id, limit=1)

    assert len(started) == 1 and started[0].kind == "reach_out"
    assert [seq for _, seq in calls] == [0]
