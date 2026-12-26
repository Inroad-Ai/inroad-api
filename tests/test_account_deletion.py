"""Deleting an account: what confirms it, what goes with it, and that a
failure in inroad-agents leaves everything in place."""

from __future__ import annotations

import pytest

from app.core.errors import AppError
from app.core.settings import settings
from app.db import users as users_db
from app.schemas.send_guard import DoNotContactIn
from app.services import account_deletion, agents_client, send_guard
from tests.helpers import TEST_PASSWORD, make_user


@pytest.fixture
def erased(monkeypatch):
    calls = []

    async def erase(user_id):
        calls.append(user_id)

    monkeypatch.setattr(settings, "agents_enabled", True)
    monkeypatch.setattr(agents_client, "delete_user", erase)
    return calls


async def test_it_removes_the_account_its_data_and_the_agents_copy(db_session, erased):
    user_id = await make_user(db_session, "leaving@example.com")
    await send_guard.add_blocked(
        db_session, user_id=user_id, body=DoNotContactIn(kind="domain", value="acme.com")
    )

    await account_deletion.delete_account(
        db_session, user_id=user_id, email=" Leaving@Example.com ", password=TEST_PASSWORD
    )

    assert erased == [user_id]
    assert await users_db.get_user_by_email(db_session, email="leaving@example.com") is None
    assert await send_guard.list_blocked(db_session, user_id=user_id) == []


@pytest.mark.parametrize(
    ("email", "password", "code"),
    [
        ("someone@example.com", TEST_PASSWORD, "account_email_mismatch"),
        ("staying@example.com", "not-the-password", "invalid_current_password"),
        ("staying@example.com", None, "invalid_current_password"),
    ],
)
async def test_nothing_is_deleted_without_the_right_confirmation(
    db_session, erased, email, password, code
):
    user_id = await make_user(db_session, "staying@example.com")

    with pytest.raises(AppError) as error:
        await account_deletion.delete_account(
            db_session, user_id=user_id, email=email, password=password
        )

    assert error.value.code == code
    assert erased == []
    assert await users_db.get_user_by_email(db_session, email="staying@example.com")


async def test_the_account_stays_when_agents_cannot_erase(db_session, monkeypatch):
    async def fail(user_id):
        raise agents_client.AGENTS_UNAVAILABLE

    monkeypatch.setattr(settings, "agents_enabled", True)
    monkeypatch.setattr(agents_client, "delete_user", fail)
    user_id = await make_user(db_session, "kept@example.com")

    with pytest.raises(AppError) as error:
        await account_deletion.delete_account(
            db_session, user_id=user_id, email="kept@example.com", password=TEST_PASSWORD
        )

    assert error.value.code == "account_deletion_unavailable"
    assert await users_db.get_user_by_email(db_session, email="kept@example.com")
