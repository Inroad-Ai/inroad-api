"""Opportunity alerts end to end inside this service: the snapshot that
crosses to inroad-intelligence, the sync job (services/opportunity_sync.py,
jobs/sync_opportunities.py) against a scripted intelligence, and the
notification routes' service layer. Real Postgres; no real request."""

from __future__ import annotations

import json
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from inspect import unwrap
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
from tests.helpers import make_user

BASE = "http://intelligence.test"
SCOPES = {
    "/v1/profiles": "profiles:write",
    "/v1/matches": "matches:read",
    "/v1/feedback": "feedback:write",
}


class FakeIntelligence:
    """Answers like inroad-intelligence and records what it was sent."""

    def __init__(self) -> None:
        self.profiles: dict[str, dict[str, Any]] = {}
        self.matches: list[dict[str, Any]] = []
        self.feedback: list[tuple[str, str]] = []
        self.requests: list[str] = []
        self.reject: set[str] = set()
        self.missing: set[str] = set()
        self.down = False
        self.signed = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.requests.append(f"{request.method} {path}")
        token = request.headers["authorization"]
        if self.signed:
            assert token.startswith("Bearer ey")
        else:
            (scope,) = (s for prefix, s in SCOPES.items() if path.startswith(prefix))
            assert token == f"Bearer token-for-{scope}"
        if self.down:
            return httpx.Response(503, json={"error": {"code": "unavailable"}})
        if path.startswith("/v1/profiles/"):
            user_id = path.rsplit("/", 1)[1]
            if request.method == "DELETE":
                self.profiles.pop(user_id, None)
            elif user_id in self.reject:
                return httpx.Response(422, json={"error": {"code": "validation_error"}})
            else:
                self.profiles[user_id] = json.loads(request.content)
            return httpx.Response(204)
        if path == "/v1/matches":
            cursor = request.url.params.get("cursor")
            start = int(cursor) if cursor else 0
            items = self.matches[start : start + int(request.url.params["limit"])]
            next_cursor = str(start + len(items)) if items else cursor
            return httpx.Response(200, json={"items": items, "next_cursor": next_cursor})
        body = json.loads(request.content)
        if body["match_id"] in self.missing:
            return httpx.Response(404, json={"error": {"code": "match_not_found"}})
        self.feedback.append((body["match_id"], body["action"]))
        return httpx.Response(204)

    def client(self) -> IntelligenceClient:
        async def tokens(*, audience: str, scope: str) -> str:
            assert audience == "inroad-intelligence"
            return f"token-for-{scope}"

        return IntelligenceClient(
            BASE, tokens, http=httpx.AsyncClient(transport=httpx.MockTransport(self))
        )

    def add_match(self, user_id: uuid.UUID, **overrides: Any) -> str:
        match = {
            "match_id": str(uuid.uuid4()),
            "user_id": str(user_id),
            "signal_id": str(uuid.uuid4()),
            "domain": "acme.com",
            "kind": "hiring_fit",
            "signal_type": "hiring_announcement",
            "provider": "hn_hiring",
            "title": "Acme | Backend Engineer | Remote",
            "url": "https://news.ycombinator.com/item?id=1",
            "excerpt": "Acme | Backend Engineer | Remote",
            "event_start": "2026-10-01",
            "score": 0.82,
            "reasons": ["You target Backend Engineer", "Remote"],
            "created_at": datetime.now(UTC).isoformat(),
            **overrides,
        }
        self.matches.append(match)
        return str(match["match_id"])


def same_session(db):  # type: ignore[no-untyped-def]
    """The sync opens sessions itself; in a test they are the test's own
    session, whose commits are savepoints rolled back at the end."""

    @asynccontextmanager
    async def sessions():  # type: ignore[no-untyped-def]
        yield db

    return sessions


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
    await settings_service.update_settings(db, user_id=user_id, opportunity_alerts_enabled=True)
    return user_id


async def sync(db, fake: FakeIntelligence) -> dict[str, int]:  # type: ignore[no-untyped-def]
    return await opportunity_sync.sync(same_session(db), fake.client())


# --- the snapshot ---------------------------------------------------------------------


async def test_the_snapshot_holds_only_roles_skills_location_preference_and_saved_domains(
    db_session,
):
    user_id = await opted_in_user(
        db_session,
        "snap@opps.test",
        resume={
            "skills": ["Python", "x" * 101, 7, "  Go "],
            "summary": "Private summary text",
            "work_history": [{"company": "Secret Corp"}],
        },
    )
    db_session.add_all(
        [
            Company(user_id=user_id, domain="acme.com"),
            Company(user_id=user_id, domain="gone.com", stage="rejected"),
        ]
    )
    await db_session.flush()

    profile = await opportunity_sync.build_profile(db_session, user_id=user_id)

    assert profile.model_dump() == {
        "target_roles": ["Backend Engineer"],
        "skills": ["Python", "Go"],
        "location": "Berlin, Germany",
        "work_preference": ["remote"],
        "followed_domains": ["acme.com"],
    }


async def test_a_user_without_a_profile_still_gets_their_saved_companies(db_session):
    user_id = await make_user(db_session, "bare@opps.test")
    db_session.add(Company(user_id=user_id, domain="acme.com"))
    await db_session.flush()
    profile = await opportunity_sync.build_profile(db_session, user_id=user_id)
    assert (profile.target_roles, profile.followed_domains) == ([], ["acme.com"])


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
        db_session, user_id=user_id, cursor=None, limit=20
    )
    assert page.unread_count == 4
    first = page.items[0]
    assert first.reasons == ["You target Backend Engineer", "Remote"]
    assert first.event_start is not None and first.event_start.isoformat() == "2026-10-01"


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
            db_session, user_id=user_id, cursor=None, limit=20
        )
    ).items

    await notifications_service.record_action(
        db_session, user_id=user_id, notification_id=item.id, action=NotificationAction.opened
    )
    opened = await sync(db_session, fake)
    quiet = await sync(db_session, fake)
    await notifications_service.record_action(
        db_session, user_id=user_id, notification_id=item.id, action=NotificationAction.dismissed
    )
    await sync(db_session, fake)

    assert (opened["feedback_forwarded"], quiet["feedback_forwarded"]) == (1, 0)
    assert set(fake.feedback) == {(match_id, "seen"), (match_id, "opened"), (match_id, "dismissed")}


async def test_feedback_for_a_match_intelligence_no_longer_has_is_settled(db_session):
    fake = FakeIntelligence()
    user_id = await opted_in_user(db_session, "gone@opps.test")
    match_id = fake.add_match(user_id)
    await sync(db_session, fake)
    await notifications_service.mark_all_seen(db_session, user_id=user_id)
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
    }


async def test_an_intelligence_outage_is_reported_not_raised(db_session, monkeypatch, configured):
    fake = FakeIntelligence()
    fake.down = True
    install(monkeypatch, fake)
    await opted_in_user(db_session, "down@opps.test")

    report = await job.sync_opportunities({})

    assert report["configured"] is True and "unavailable" in report["error"]


def test_the_worker_syncs_every_ten_minutes_one_run_at_a_time():
    (cron,) = [c for c in WorkerSettings.cron_jobs if unwrap(c.coroutine) is job.sync_opportunities]
    assert cron.minute == {0, 10, 20, 30, 40, 50}
    assert (cron.unique, cron.job_id) == (True, job.JOB_ID)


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
        db_session, user_id=user_id, notification_id=ids[1], action=NotificationAction.dismissed
    )

    first = await notifications_service.list_notifications(
        db_session, user_id=user_id, cursor=None, limit=2
    )
    second = await notifications_service.list_notifications(
        db_session, user_id=user_id, cursor=first.next_cursor, limit=2
    )
    third = await notifications_service.list_notifications(
        db_session, user_id=user_id, cursor=second.next_cursor, limit=2
    )

    assert [i.id for i in first.items + second.items] == [ids[0], ids[2], ids[3], ids[4]]
    assert third.items == [] and third.next_cursor is None
    assert first.unread_count == 4  # the dismissed one counts as seen


async def test_marking_all_seen_clears_the_unread_count(db_session):
    user_id = await opted_in_user(db_session, "seen@opps.test")
    await stored(db_session, user_id, 2)
    assert (await notifications_service.unread_count(db_session, user_id=user_id)).unread_count == 2
    after = await notifications_service.mark_all_seen(db_session, user_id=user_id)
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
        )
    assert error.value.code == "notification_not_found"
    page = await notifications_service.list_notifications(
        db_session, user_id=stranger, cursor=None, limit=20
    )
    assert page.items == []


@pytest.mark.parametrize("cursor", ["%%%", "bm90LWEtY3Vyc29y", "MjAyNi0xMC0wMVQwMDowMDowMHx4"])
async def test_a_cursor_this_api_did_not_issue_is_rejected(db_session, cursor):
    user_id = await make_user(db_session, "cursor@opps.test")
    with pytest.raises(AppError) as error:
        await notifications_service.list_notifications(
            db_session, user_id=user_id, cursor=cursor, limit=20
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
