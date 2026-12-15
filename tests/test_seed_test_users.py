"""The seed script, run against the test database through the service layer."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.core.security import verify_password
from app.core.settings import settings
from app.db import onboarding_drafts as drafts_db
from app.models.goal import Goal
from app.models.pipeline_run import PipelineRun
from app.models.profile import Profile
from app.models.user import User
from app.services.onboarding import drafts
from scripts import seed_test_users as seeder

pytestmark = pytest.mark.asyncio

BASE = "me@example.com"
PASSWORD = "seed-password-for-tests"


async def _count(db, model) -> int:
    return (await db.execute(select(func.count()).select_from(model))).scalar_one()


async def _user(db, email: str) -> User:
    return (await db.execute(select(User).where(User.email == email))).scalar_one()


async def _goals(db, user_id) -> list[Goal]:
    return list((await db.execute(select(Goal).where(Goal.user_id == user_id))).scalars())


async def test_each_journey_has_five_onboarded_users(db_session):
    await seeder.seed(db_session, email_base=BASE, password=PASSWORD)
    for journey, tag in seeder.JOURNEY_TAGS.items():
        for number in range(1, 6):
            user = await _user(db_session, seeder.alias(BASE, tag, number))
            goals = await _goals(db_session, user.id)
            assert [g.journey for g in goals] == [journey]
            assert user.email_verified_at is not None
            assert await drafts_db.get_draft(db_session, user_id=user.id) is None
    assert await _count(db_session, Goal) == 20


async def test_intent_and_job_titles(db_session):
    await seeder.seed(db_session, email_base=BASE, password=PASSWORD)
    explore = await _user(db_session, "me+ex1@example.com")
    assert (await _goals(db_session, explore.id))[0].intent["industry"] == "Climate tech"
    meet = await _user(db_session, "me+mp1@example.com")
    assert (await _goals(db_session, meet.id))[0].intent["who"] == "Climate founders"
    seeker = await _user(db_session, "me+js1@example.com")
    profile = (
        await db_session.execute(select(Profile).where(Profile.user_id == seeker.id))
    ).scalar_one()
    assert profile.target_roles == ["Backend Engineer"]


async def test_no_search_is_started_by_default(db_session):
    await seeder.seed(db_session, email_base=BASE, password=PASSWORD)
    assert await _count(db_session, PipelineRun) == 0


async def test_stages_land_at_the_right_step(db_session):
    await seeder.seed(db_session, email_base=BASE, password=PASSWORD)
    one, two, three, four, five = [
        await _user(db_session, seeder.alias(BASE, seeder.STAGE_TAG, n)) for n in range(1, 6)
    ]
    assert await drafts_db.get_draft(db_session, user_id=one.id) is None

    draft = await drafts.get_draft(db_session, user_id=two.id)
    assert (draft.step, draft.name, draft.about) == (2, "Jonas Berg", "")

    draft = await drafts.get_draft(db_session, user_id=three.id)
    assert draft.step == 2 and draft.about and draft.goal

    draft = await drafts.get_draft(db_session, user_id=four.id)
    assert draft.step == 4 and draft.confirmed is not None

    assert await drafts_db.get_draft(db_session, user_id=five.id) is None
    profile = (
        await db_session.execute(select(Profile).where(Profile.user_id == five.id))
    ).scalar_one()
    assert profile.first_name == "Tessa"
    for user in (one, two, three, four, five):
        assert await _goals(db_session, user.id) == []


async def test_password_is_set_and_not_returned(db_session):
    rows = await seeder.seed(db_session, email_base=BASE, password=PASSWORD)
    user = await _user(db_session, "me+fo1@example.com")
    assert verify_password(PASSWORD, user.hashed_password)
    assert PASSWORD not in seeder.render(rows)


async def test_second_run_creates_nothing(db_session):
    await seeder.seed(db_session, email_base=BASE, password=PASSWORD)
    users = await _count(db_session, User)
    goals = await _count(db_session, Goal)
    profiles = await _count(db_session, Profile)
    rows = await seeder.seed(db_session, email_base=BASE, password=PASSWORD)
    assert all(r.result == "skipped, exists" for r in rows)
    assert (await _count(db_session, User), await _count(db_session, Goal)) == (users, goals)
    assert await _count(db_session, Profile) == profiles


async def test_reset_removes_only_seed_users(db_session):
    from tests.helpers import make_user

    other = await make_user(db_session, "me+friend@example.com")
    await seeder.seed(db_session, email_base=BASE, password=PASSWORD)
    first = await _user(db_session, "me+js1@example.com")

    rows = await seeder.seed(db_session, email_base=BASE, password=PASSWORD, reset=True)

    assert sum(r.result == "deleted" for r in rows) == 25
    assert (await _user(db_session, "me+js1@example.com")).id != first.id
    assert await db_session.get(User, other) is not None
    assert await _count(db_session, Goal) == 20


async def test_extra_users_are_not_onboarded_and_start_the_lookup(db_session, monkeypatch):
    started: list[tuple] = []

    async def fake_start(db, *, user_id, google_name=None):
        started.append((user_id, google_name))

    monkeypatch.setattr(drafts, "start_lookup", fake_start)
    extra = [("real@example.org", "Real", "Person")]
    rows = await seeder.seed(db_session, email_base=BASE, password=PASSWORD, extra=extra)

    user = await _user(db_session, "real@example.org")
    assert started == [(user.id, "Real Person")]
    assert await _goals(db_session, user.id) == []
    assert user.email_verified_at is not None
    assert rows[-1].kind == "extra"

    await seeder.seed(db_session, email_base=BASE, password=PASSWORD, extra=extra, reset=True)
    assert len(started) == 2


async def test_read_extra_needs_the_columns(tmp_path: Path):
    good = tmp_path / "ok.csv"
    good.write_text("email,first_name,last_name\nA@Example.org,Ann,Lee\n", encoding="utf-8")
    assert seeder.read_extra(good) == [("a@example.org", "Ann", "Lee")]
    bad = tmp_path / "bad.csv"
    bad.write_text("email\nx@example.org\n", encoding="utf-8")
    with pytest.raises(seeder.SeedError):
        seeder.read_extra(bad)


async def test_refuses_in_production(monkeypatch, capsys):
    monkeypatch.setattr(settings, "env", "production")
    monkeypatch.setenv(seeder.PASSWORD_ENV, PASSWORD)
    assert seeder.main(["--email-base", BASE, "--yes"]) == 1
    assert "production" in capsys.readouterr().out


async def test_refuses_without_yes_or_password(monkeypatch, capsys):
    monkeypatch.setattr(settings, "env", "development")
    monkeypatch.setenv(seeder.PASSWORD_ENV, PASSWORD)
    assert seeder.main(["--email-base", BASE]) == 1
    monkeypatch.delenv(seeder.PASSWORD_ENV)
    assert seeder.main(["--email-base", BASE, "--yes"]) == 1
    out = capsys.readouterr().out
    assert "--yes" in out and seeder.PASSWORD_ENV in out
