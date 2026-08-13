"""Tests for the profile service and its db layer, against the real Postgres
test database (see conftest.py's db_session fixture), each test in its own
rolled-back transaction. Same reasoning as test_auth.py: this stack talks to
Postgres directly through SQLAlchemy, so there's no HTTP boundary to mock.
"""

from __future__ import annotations

import uuid

import pytest

from app.core.errors import AppError
from app.db import profiles as profiles_db
from app.schemas.profile import ProfileUpsert, WorkPreferenceOption
from app.services import auth as auth_service
from app.services import profile as profile_service
from app.core.security import decode_access_token


async def _make_user(db_session, email: str) -> uuid.UUID:
    tokens = await auth_service.signup(db_session, email=email, password="correcthorsebattery")
    return uuid.UUID(decode_access_token(tokens.access_token)["sub"])


def _submission(**overrides) -> ProfileUpsert:
    fields = {
        "first_name": "Ada",
        "last_name": "Lovelace",
        "email": "ada@example.com",
        "phone": "+1 555 0100",
        "work_preference": [WorkPreferenceOption.remote, WorkPreferenceOption.hybrid],
        "target_roles": ["Backend Engineer", "Platform Engineer"],
    }
    fields.update(overrides)
    return ProfileUpsert(**fields)


async def test_get_profile_before_one_exists(db_session):
    user_id = await _make_user(db_session, "noprofile@example.com")

    with pytest.raises(AppError) as exc_info:
        await profile_service.get_profile(db_session, user_id=user_id)

    assert exc_info.value.status_code == 404
    assert exc_info.value.code == "profile_not_found"


async def test_save_then_get_profile(db_session):
    user_id = await _make_user(db_session, "saver@example.com")

    saved = await profile_service.save_profile(db_session, user_id=user_id, data=_submission())
    assert saved.user_id == user_id
    assert saved.work_preference == ["remote", "hybrid"]
    assert saved.target_roles == ["Backend Engineer", "Platform Engineer"]
    # Storage is still Supabase-backed and unreachable from a native session,
    # so a profile has to be savable without a resume.
    assert saved.resume_storage_path is None

    fetched = await profile_service.get_profile(db_session, user_id=user_id)
    assert fetched.id == saved.id
    assert fetched.first_name == "Ada"


async def test_save_profile_twice_updates_in_place(db_session):
    user_id = await _make_user(db_session, "editor@example.com")

    first = await profile_service.save_profile(db_session, user_id=user_id, data=_submission())
    second = await profile_service.save_profile(
        db_session,
        user_id=user_id,
        data=_submission(first_name="Grace", target_roles=["Compiler Engineer"]),
    )

    assert second.id == first.id
    assert second.first_name == "Grace"
    assert second.target_roles == ["Compiler Engineer"]


async def test_profile_reads_are_scoped_to_the_owner(db_session):
    owner = await _make_user(db_session, "owner@example.com")
    other = await _make_user(db_session, "other@example.com")

    await profile_service.save_profile(db_session, user_id=owner, data=_submission())

    assert await profiles_db.get_profile_by_user_id(db_session, user_id=other) is None


async def test_profile_writes_cannot_cross_users(db_session):
    owner = await _make_user(db_session, "owner2@example.com")
    other = await _make_user(db_session, "other2@example.com")

    await profile_service.save_profile(db_session, user_id=owner, data=_submission())
    await profile_service.save_profile(
        db_session, user_id=other, data=_submission(first_name="Someone")
    )

    owner_profile = await profile_service.get_profile(db_session, user_id=owner)
    assert owner_profile.first_name == "Ada"


async def test_get_user_returns_id_and_email(db_session):
    user_id = await _make_user(db_session, "me@example.com")

    user = await auth_service.get_user(db_session, user_id=user_id)

    assert user.id == user_id
    assert user.email == "me@example.com"


async def test_get_user_rejects_an_unknown_id(db_session):
    with pytest.raises(AppError) as exc_info:
        await auth_service.get_user(db_session, user_id=uuid.uuid4())

    assert exc_info.value.status_code == 401
