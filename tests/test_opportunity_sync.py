"""Opportunity alerts end to end inside this service: the snapshot that
crosses to inroad-intelligence, the sync job (services/opportunity_sync.py,
jobs/sync_opportunities.py) against a scripted intelligence, and the
notification routes' service layer. Real Postgres; no real request."""

from __future__ import annotations

import uuid
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.core.errors import AppError
from app.core.service_tokens import generate_keypair
from app.core.settings import settings
from app.jobs import sync_opportunities as job
from app.jobs.worker import WorkerSettings
from app.models.company import Company
from app.models.notification import Notification
from app.models.opportunity_sync import OpportunitySnapshot
from app.models.profile import Profile
from app.schemas.notification import NotificationAction
from app.services import notifications as notifications_service
from app.services import opportunity_sync
from app.services import settings as settings_service
from app.services.intelligence_client import IntelligenceClient
from tests.fake_intelligence import BASE, FakeIntelligence, same_session
from tests.goal_helpers import goal_id_for
from tests.helpers import make_user


async def opted_in_user(db, email: str, **profile: Any) -> uuid.UUID:  # type: ignore[no-untyped-def]
    user_id = await make_user(db, email)
    db.add(
        Profile(
            user_id=user_id,
            first_name="Sam",
            last_name="Lee",
            email=email,
            phone="+10000000000",
            location=profile.get("location", "Berlin, Germany"),
            target_roles=profile.get("target_roles", ["Backend Engineer"]),
            work_preference=profile.get("work_preference", ["remote"]),
            resume_parsed_json=profile.get("resume", {"skills": ["Python", "Postgres"]}),
        )
    )
    await db.flush()
    await goal_id_for(db, user_id)
    await settings_service.update_settings(db, user_id=user_id, opportunity_alerts_enabled=True)
    return user_id


async def sync(db, fake: FakeIntelligence) -> dict[str, int]:  # type: ignore[no-untyped-def]
    return await opportunity_sync.sync(same_session(db), fake.client())


# --- the snapshot ---------------------------------------------------------------------


async def test_the_snapshot_holds_only_roles_skills_location_preference_domains_and_years(
    db_session,
):
    user_id = await opted_in_user(
        db_session,
        "snap@opps.test",
        resume={
            "skills": ["Python", "x" * 101, 7, "  Go "],
            "summary": "Private summary text",
            "work_history": [
                {"company": "Secret Corp", "start_date": "Jan 2020", "end_date": "Dec 2022"}
            ],
        },
    )
    db_session.add_all(
        [
            Company(user_id=user_id, domain="acme.com"),
            Company(user_id=user_id, domain="gone.com", stage="rejected"),
        ]
    )
    await db_session.flush()

    profile = await opportunity_sync.build_profile(
        db_session, user_id=user_id, goal_id=await goal_id_for(db_session, user_id)
    )

    assert profile.model_dump() == {
        "target_roles": ["Backend Engineer"],
        "skills": ["Python", "Go"],
        "location": "Berlin, Germany",
        "work_preference": ["remote"],
        "followed_domains": ["acme.com"],
        "years_experience": 3.0,  # the history stays here; only the years cross
        "excluded_countries": [],
    }


async def test_a_user_without_a_profile_still_gets_their_saved_companies(db_session):
    user_id = await make_user(db_session, "bare@opps.test")
    db_session.add(Company(user_id=user_id, domain="acme.com"))
    await db_session.flush()
    profile = await opportunity_sync.build_profile(
        db_session, user_id=user_id, goal_id=await goal_id_for(db_session, user_id)
    )
    assert (profile.target_roles, profile.followed_domains) == ([], ["acme.com"])
    assert profile.years_experience is None


async def test_years_typed_in_readiness_cross_when_no_dated_job_gives_them(db_session):
    user_id = await make_user(db_session, "typed-years@opps.test")
    db_session.add(
        Profile(user_id=user_id, first_name="A", last_name="B", email="a@b.test", stated_years=4.0)
    )
    await db_session.flush()
    profile = await opportunity_sync.build_profile(
        db_session, user_id=user_id, goal_id=await goal_id_for(db_session, user_id)
    )
    assert profile.years_experience == 4.0


# --- pushing snapshots ----------------------------------------------------------------


async def test_opted_in_users_are_pushed_once_until_their_profile_changes(db_session):
    fake = FakeIntelligence()
    user_id = await opted_in_user(db_session, "push@opps.test")
    await make_user(db_session, "never@opps.test")  # not opted in: nothing crosses

    first = await sync(db_session, fake)
    again = await sync(db_session, fake)
    db_session.add(Company(user_id=user_id, domain="new.com"))
    await db_session.flush()
    changed = await sync(db_session, fake)

    assert (first["pushed"], again["pushed"], changed["pushed"]) == (1, 0, 1)
    assert list(fake.profiles) == [str(user_id)]
    assert fake.profiles[str(user_id)]["followed_domains"] == ["new.com"]


async def test_a_user_whose_goal_cannot_be_made_does_not_stop_the_others(db_session, monkeypatch):
    fake = FakeIntelligence()
    stuck = await opted_in_user(db_session, "stuck@opps.test")
    fine = await opted_in_user(db_session, "fine@opps.test")
    original = opportunity_sync.job_seeker_service.current_default_goal

    async def default_goal(db, *, user_id):
        if user_id == stuck:
            raise AppError("goal_limit_reached", "full", status_code=409)
        return await original(db, user_id=user_id)

    monkeypatch.setattr(opportunity_sync.job_seeker_service, "current_default_goal", default_goal)

    out = await sync(db_session, fake)

    assert out["pushed"] == 1
    assert list(fake.profiles) == [str(fine)]


async def test_opting_out_deletes_the_copy_in_intelligence(db_session):
    fake = FakeIntelligence()
    user_id = await opted_in_user(db_session, "out@opps.test")
    await sync(db_session, fake)

    await settings_service.update_settings(
        db_session, user_id=user_id, opportunity_alerts_enabled=False
    )
    report = await sync(db_session, fake)

    assert report["removed"] == 1
    assert fake.profiles == {}
    assert await db_session.get(OpportunitySnapshot, user_id) is None


async def test_one_rejected_snapshot_does_not_hold_up_the_others(db_session):
    fake = FakeIntelligence()
    rejected = await opted_in_user(db_session, "bad@opps.test")
    accepted = await opted_in_user(db_session, "good@opps.test")
    fake.reject.add(str(rejected))

    report = await sync(db_session, fake)

    assert (report["pushed"], report["rejected"]) == (1, 1)
    assert list(fake.profiles) == [str(accepted)]
    assert await db_session.get(OpportunitySnapshot, rejected) is None  # retried next run


# --- pulling matches ------------------------------------------------------------------


async def test_matches_become_notifications_for_users_still_opted_in(db_session, monkeypatch):
    monkeypatch.setattr(opportunity_sync, "PAGE_SIZE", 2)
    fake = FakeIntelligence()
    user_id = await opted_in_user(db_session, "pull@opps.test")
    for _ in range(3):
        fake.add_match(user_id)
    fake.add_match(uuid.uuid4())  # someone who opted out since, or never existed here

    report = await sync(db_session, fake)
    fake.add_match(user_id)
    later = await sync(db_session, fake)

    assert (report["notified"], later["notified"]) == (3, 1)
    pulls = [r for r in fake.requests if r == "GET /v1/matches"]
    assert len(pulls) == 4  # two pages, then resumed from the stored cursor
    page = await notifications_service.list_notifications(
        db_session,
        user_id=user_id,
        cursor=None,
        limit=20,
        goal_id=await goal_id_for(db_session, user_id),
    )
    assert page.unread_count == 4
    first = page.items[0]
    assert first.reasons == ["You target Backend Engineer", "Remote"]
    assert first.event_start is not None and first.event_start.isoformat() == "2026-10-01"


async def test_a_match_keeps_its_companys_hiring_evidence(db_session):
    fake = FakeIntelligence()
    user_id = await opted_in_user(db_session, "evidence@opps.test")
    evidence = [
        {
            "signal_id": str(uuid.uuid4()),
            "signal_type": "funding",
            "title": "Acme raises a $12M Series A",
            "url": "https://acme.com/blog/series-a",
            "happened_on": "2026-11-10",
        }
    ]
    fake.add_match(user_id, intent=0.88, evidence=evidence)
    await sync(db_session, fake)

    page = await notifications_service.list_notifications(
        db_session,
        user_id=user_id,
        cursor=None,
        limit=20,
        goal_id=await goal_id_for(db_session, user_id),
    )
    (item,) = page.items
    assert item.intent == 0.88
    assert [(e.signal_type, e.title, e.happened_on.isoformat()) for e in item.evidence] == [
        ("funding", "Acme raises a $12M Series A", "2026-11-10")
    ]


async def test_a_match_from_before_evidence_reads_with_none(db_session):
    fake = FakeIntelligence()
    user_id = await opted_in_user(db_session, "old-match@opps.test")
    fake.add_match(user_id)
    await sync(db_session, fake)
    page = await notifications_service.list_notifications(
        db_session,
        user_id=user_id,
        cursor=None,
        limit=20,
        goal_id=await goal_id_for(db_session, user_id),
    )
    assert (page.items[0].intent, page.items[0].evidence) == (None, [])


async def test_rereading_a_match_never_duplicates_it(db_session):
    fake = FakeIntelligence()
    user_id = await opted_in_user(db_session, "dupe@opps.test")
    fake.add_match(user_id)
    await sync(db_session, fake)
    fake.matches.append(dict(fake.matches[0]))  # the same match served again
    await sync(db_session, fake)
    rows = await db_session.execute(select(Notification).where(Notification.user_id == user_id))
    assert len(rows.scalars().all()) == 1


# --- feedback -------------------------------------------------------------------------


async def test_every_action_reaches_intelligence_and_a_quiet_run_sends_nothing(db_session):
    fake = FakeIntelligence()
    user_id = await opted_in_user(db_session, "fb@opps.test")
    match_id = fake.add_match(user_id)
    await sync(db_session, fake)
    (item,) = (
        await notifications_service.list_notifications(
            db_session,
            user_id=user_id,
            cursor=None,
            limit=20,
            goal_id=await goal_id_for(db_session, user_id),
        )
    ).items

    await notifications_service.record_action(
        db_session,
        user_id=user_id,
        notification_id=item.id,
        action=NotificationAction.opened,
        goal_id=await goal_id_for(db_session, user_id),
    )
    opened = await sync(db_session, fake)
    quiet = await sync(db_session, fake)
    await notifications_service.record_action(
        db_session,
        user_id=user_id,
        notification_id=item.id,
        action=NotificationAction.dismissed,
        goal_id=await goal_id_for(db_session, user_id),
    )
    await sync(db_session, fake)

    assert (opened["feedback_forwarded"], quiet["feedback_forwarded"]) == (1, 0)
    assert set(fake.feedback) == {(match_id, "seen"), (match_id, "opened"), (match_id, "dismissed")}


async def test_feedback_for_a_match_intelligence_no_longer_has_is_settled(db_session):
    fake = FakeIntelligence()
    user_id = await opted_in_user(db_session, "gone@opps.test")
    match_id = fake.add_match(user_id)
    await sync(db_session, fake)
    await notifications_service.mark_all_seen(
        db_session, user_id=user_id, goal_id=await goal_id_for(db_session, user_id)
    )
    fake.missing.add(match_id)

    first = await sync(db_session, fake)
    second = await sync(db_session, fake)

    assert (first["feedback_forwarded"], second["feedback_forwarded"]) == (1, 0)


# --- the job --------------------------------------------------------------------------


async def test_the_job_is_a_no_op_until_intelligence_is_configured():
    assert await job.sync_opportunities({}) == {"configured": False}


@pytest.fixture
def configured(monkeypatch, db_session):
    key_id, private_key, _ = generate_keypair()
    monkeypatch.setattr(settings, "intelligence_base_url", BASE)
    monkeypatch.setattr(settings, "service_token_key_id", key_id)
    monkeypatch.setattr(settings, "service_token_private_key", SecretStr(private_key))
    monkeypatch.setattr(job, "_sessions", same_session(db_session))


def install(monkeypatch, fake: FakeIntelligence) -> None:
    fake.signed = True
    real = IntelligenceClient.from_settings

    def from_settings() -> IntelligenceClient:
        client = real()
        client._http = httpx.AsyncClient(transport=httpx.MockTransport(fake))
        return client

    monkeypatch.setattr(job.IntelligenceClient, "from_settings", from_settings)


async def test_the_job_signs_its_calls_and_reports_what_it_did(db_session, monkeypatch, configured):
    fake = FakeIntelligence()
    install(monkeypatch, fake)
    user_id = await opted_in_user(db_session, "job@opps.test")
    fake.add_match(user_id)

    report = await job.sync_opportunities({})

    assert report == {
        "configured": True,
        "pushed": 1,
        "removed": 0,
        "rejected": 0,
        "notified": 1,
        "feedback_forwarded": 0,
        "ratings_pushed": 0,
        "ratings_rejected": 0,
    }


async def test_an_intelligence_outage_is_reported_not_raised(db_session, monkeypatch, configured):
    fake = FakeIntelligence()
    fake.down = True
    install(monkeypatch, fake)
    await opted_in_user(db_session, "down@opps.test")

    report = await job.sync_opportunities({})

    assert report["configured"] is True and "unavailable" in report["error"]


def test_the_worker_syncs_every_ten_minutes_one_run_at_a_time():
    (cron,) = [
        c
        for c in WorkerSettings.cron_jobs
        if getattr(c.coroutine, "scheduled_original", c.coroutine) is job.sync_opportunities
    ]
    assert cron.minute == {0, 10, 20, 30, 40, 50}
    # No fixed id: a run its worker never finished would hold it. The lease excludes overlap.
    assert (cron.unique, cron.job_id) == (True, None)


# --- notifications as the user sees them ----------------------------------------------


async def stored(db, user_id: uuid.UUID, count: int) -> list[uuid.UUID]:  # type: ignore[no-untyped-def]
    fake = FakeIntelligence()
    for n in range(count):
        fake.add_match(user_id, title=f"Post {n}")
    await opportunity_sync.pull_matches(same_session(db), fake.client())
    rows = await db.execute(
        select(Notification.id)
        .where(Notification.user_id == user_id)
        .order_by(Notification.created_at.desc(), Notification.id.desc())
    )
    return list(rows.scalars())


async def test_notifications_page_newest_first_and_leave_out_dismissed(db_session):
    user_id = await opted_in_user(db_session, "page@opps.test")
    ids = await stored(db_session, user_id, 5)
    await notifications_service.record_action(
        db_session,
        user_id=user_id,
        notification_id=ids[1],
        action=NotificationAction.dismissed,
        goal_id=await goal_id_for(db_session, user_id),
    )

    first = await notifications_service.list_notifications(
        db_session,
        user_id=user_id,
        cursor=None,
        limit=2,
        goal_id=await goal_id_for(db_session, user_id),
    )
    second = await notifications_service.list_notifications(
        db_session,
        user_id=user_id,
        cursor=first.next_cursor,
        limit=2,
        goal_id=await goal_id_for(db_session, user_id),
    )
    third = await notifications_service.list_notifications(
        db_session,
        user_id=user_id,
        cursor=second.next_cursor,
        limit=2,
        goal_id=await goal_id_for(db_session, user_id),
    )

    assert [i.id for i in first.items + second.items] == [ids[0], ids[2], ids[3], ids[4]]
    assert third.items == [] and third.next_cursor is None
    assert first.unread_count == 4  # the dismissed one counts as seen


async def test_marking_all_seen_clears_the_unread_count(db_session):
    user_id = await opted_in_user(db_session, "seen@opps.test")
    await stored(db_session, user_id, 2)
    assert (
        await notifications_service.unread_count(
            db_session, user_id=user_id, goal_id=await goal_id_for(db_session, user_id)
        )
    ).unread_count == 2
    after = await notifications_service.mark_all_seen(
        db_session, user_id=user_id, goal_id=await goal_id_for(db_session, user_id)
    )
    assert after.unread_count == 0


async def test_another_users_notification_is_not_found(db_session):
    owner = await opted_in_user(db_session, "owner@opps.test")
    (notification_id,) = await stored(db_session, owner, 1)
    stranger = await make_user(db_session, "stranger@opps.test")
    with pytest.raises(AppError) as error:
        await notifications_service.record_action(
            db_session,
            user_id=stranger,
            notification_id=notification_id,
            action=NotificationAction.dismissed,
            goal_id=await goal_id_for(db_session, stranger),
        )
    assert error.value.code == "notification_not_found"
    page = await notifications_service.list_notifications(
        db_session,
        user_id=stranger,
        cursor=None,
        limit=20,
        goal_id=await goal_id_for(db_session, stranger),
    )
    assert page.items == []


@pytest.mark.parametrize("cursor", ["%%%", "bm90LWEtY3Vyc29y", "MjAyNi0xMC0wMVQwMDowMDowMHx4"])
async def test_a_cursor_this_api_did_not_issue_is_rejected(db_session, cursor):
    user_id = await make_user(db_session, "cursor@opps.test")
    with pytest.raises(AppError) as error:
        await notifications_service.list_notifications(
            db_session,
            user_id=user_id,
            cursor=cursor,
            limit=20,
            goal_id=await goal_id_for(db_session, user_id),
        )
    assert error.value.status_code == 422


# --- the setting ----------------------------------------------------------------------


async def test_alerts_are_off_by_default_and_toggle_without_touching_the_cadence(db_session):
    user_id = await make_user(db_session, "toggle@opps.test")
    assert (
        await settings_service.get_settings(db_session, user_id=user_id)
    ).opportunity_alerts_enabled is False

    on = await settings_service.update_settings(
        db_session, user_id=user_id, opportunity_alerts_enabled=True
    )
    assert on.opportunity_alerts_enabled is True
    assert on.follow_up_cadence.value == "standard"

    nothing = await settings_service.update_settings(db_session, user_id=user_id)
    assert nothing == on


async def test_places_left_out_cross_as_country_codes(db_session):
    user_id = await opted_in_user(db_session, "away@opps.test")
    profile = await db_session.get(
        Profile,
        (
            await db_session.execute(select(Profile.id).where(Profile.user_id == user_id))
        ).scalar_one(),
    )
    profile.excluded_places = ["IN", "north_america"]
    await db_session.flush()
    built = await opportunity_sync.build_profile(
        db_session, user_id=user_id, goal_id=await goal_id_for(db_session, user_id)
    )
    assert built.excluded_countries == ["CA", "IN", "US"]
