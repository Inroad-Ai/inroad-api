"""The nightly routine: due at the person's own hour, once a night, limited to
their daily number, and only for people who opted in and are still active."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError
from sqlalchemy import update

from app.core.settings import settings
from app.db import users as users_db
from app.models.person import Person
from app.pipelines.meet_people.db import meet_people as meet_db
from app.routines import service
from app.routines.schedule import MIN_GAP, is_due
from app.schemas.settings import RoutineUpdate
from app.services import outreach as outreach_service
from app.services import settings as settings_service
from tests.goal_helpers import goal_id_for
from tests.helpers import give_credits
from tests.meet_people.test_outreach import _meet_person
from tests.test_agent_sending import _contact
from tests.test_contacts import _owner

# 21:00 in Karachi (UTC+5) is 16:00 UTC.
NIGHT = datetime(2026, 12, 21, 16, 5, tzinfo=UTC)


def test_due_at_the_local_hour_not_the_utc_hour():
    assert is_due(now=NIGHT, timezone="Asia/Karachi", hour=21, last_run_at=None)
    assert not is_due(now=NIGHT, timezone="UTC", hour=21, last_run_at=None)
    assert not is_due(now=NIGHT, timezone="Asia/Karachi", hour=20, last_run_at=None)


def test_not_due_twice_in_one_night():
    ran = NIGHT - timedelta(minutes=15)
    assert not is_due(now=NIGHT, timezone="Asia/Karachi", hour=21, last_run_at=ran)
    yesterday = NIGHT - MIN_GAP - timedelta(minutes=1)
    assert is_due(now=NIGHT, timezone="Asia/Karachi", hour=21, last_run_at=yesterday)


def test_an_unknown_zone_is_never_due():
    assert not is_due(now=NIGHT, timezone="Mars/Base", hour=16, last_run_at=None)


def test_the_setting_rejects_an_unknown_zone_and_bad_numbers():
    assert RoutineUpdate(timezone="Europe/London").timezone == "Europe/London"
    for bad in ({"timezone": "Nowhere/Land"}, {"hour": 24}, {"daily_limit": 0}):
        with pytest.raises(ValidationError):
            RoutineUpdate(**bad)


@pytest.fixture
def started(monkeypatch) -> list[str]:
    calls: list[str] = []

    async def start(db, *, user_id, goal_id, person_id, sequence_index=0):
        calls.append(str(person_id))

    monkeypatch.setattr(outreach_service, "start_outreach_draft_run", start)
    return calls


async def _opt_in(db, owner, *, monkeypatch, limit=10, active=True, **routine):
    await settings_service.update_settings(
        db,
        user_id=owner,
        routine=RoutineUpdate(
            enabled=True, hour=21, timezone="Asia/Karachi", daily_limit=limit, **routine
        ),
    )

    async def signed_in(db_, *, since):
        return {owner} if active else set()

    monkeypatch.setattr(users_db, "users_signed_in_since", signed_in)


async def test_the_routine_drafts_for_the_best_contacts_up_to_the_limit(
    db_session, started, monkeypatch
):
    owner = await _owner(db_session, "routine@night.test")
    for domain in ("a.com", "b.com", "c.com"):
        await _contact(db_session, owner, domain)
    await _opt_in(db_session, owner, monkeypatch=monkeypatch, limit=2)

    total = await service.run_due(db_session, now=NIGHT)

    assert total == 2 and len(started) == 2


async def test_it_does_not_run_twice_in_one_night(db_session, started, monkeypatch):
    owner = await _owner(db_session, "twice@night.test")
    await _contact(db_session, owner, "once.com")
    await _opt_in(db_session, owner, monkeypatch=monkeypatch)

    first = await service.run_due(db_session, now=NIGHT)
    second = await service.run_due(db_session, now=NIGHT + timedelta(minutes=15))

    assert (first, second) == (1, 0)


async def test_nothing_runs_when_it_is_off_or_not_their_hour(db_session, started, monkeypatch):
    owner = await _owner(db_session, "off@night.test")
    await _contact(db_session, owner, "off.com")
    assert await service.run_due(db_session, now=NIGHT) == 0  # never opted in

    await _opt_in(db_session, owner, monkeypatch=monkeypatch)
    assert await service.run_due(db_session, now=NIGHT - timedelta(hours=3)) == 0
    assert started == []


async def test_someone_who_stopped_using_inroad_gets_nothing(db_session, started, monkeypatch):
    owner = await _owner(db_session, "gone@night.test")
    await _contact(db_session, owner, "gone.com")
    await _opt_in(db_session, owner, monkeypatch=monkeypatch, active=False)

    assert await service.run_due(db_session, now=NIGHT) == 0


async def test_it_only_looks_at_the_users_own_contacts(db_session, started, monkeypatch):
    owner = await _owner(db_session, "mine@night.test")
    other = await _owner(db_session, "theirs@night.test")
    await _contact(db_session, other, "theirs.com")
    await goal_id_for(db_session, owner)
    await _opt_in(db_session, owner, monkeypatch=monkeypatch)

    assert await service.run_due(db_session, now=NIGHT) == 0
    assert started == []


async def _reachable(db, login: str):
    owner, goal, person = await _meet_person(db, login)
    await db.execute(
        update(Person)
        .where(Person.id == person.id)
        .values(email="a@gallant.dev", email_status="published")
    )
    return owner, goal, person


async def test_it_drafts_for_meet_people_who_have_no_company(db_session, started, monkeypatch):
    owner, _, person = await _reachable(db_session, "meet@night.test")
    await _opt_in(db_session, owner, monkeypatch=monkeypatch)

    assert await service.run_due(db_session, now=NIGHT) == 1
    assert started == [str(person.id)]


@pytest.mark.parametrize(
    "changes",
    [
        {"email": None},
        {"stage": "contacted"},
        {"outcome": "wrong_person"},
        {"fit_score": None},
    ],
)
async def test_a_meet_person_not_ready_to_be_written_to_is_left(db_session, changes):
    owner, goal, person = await _reachable(db_session, "left@night.test")
    ask = {"user_id": owner, "goal_id": goal.id, "limit": 5}
    assert await meet_db.draft_candidates(db_session, **ask) == [person.id]

    await db_session.execute(update(Person).where(Person.id == person.id).values(**changes))

    assert await meet_db.draft_candidates(db_session, **ask) == []


async def test_with_billing_on_free_people_get_no_drafts(db_session, started, monkeypatch):
    monkeypatch.setattr(settings, "billing_enabled", True)
    owner = await _owner(db_session, "free@night.test")
    await _contact(db_session, owner, "free.com")
    await _opt_in(db_session, owner, monkeypatch=monkeypatch)
    assert await service.run_due(db_session, now=NIGHT) == 0

    await give_credits(db_session, owner)
    assert await service.run_due(db_session, now=NIGHT) == 1
