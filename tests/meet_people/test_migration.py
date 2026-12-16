"""The meet people migration on a database that already has people: down
removes only the rows it cannot hold, up restores the columns and tables.
Rows are written on their own committed connection: the test session's open
transaction would hold locks the downgrade waits on."""

from __future__ import annotations

import asyncio
from pathlib import Path
from uuid import uuid4

import sqlalchemy as sa
from alembic.config import Config
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import command

_ALEMBIC_INI = Path(__file__).resolve().parents[2] / "alembic.ini"
_PREVIOUS = "64610980ff6a"


async def _run(url: str, statements: list[tuple[str, dict]]):
    engine = create_async_engine(url)
    try:
        async with engine.begin() as connection:
            result = None
            for sql, params in statements:
                result = await connection.execute(sa.text(sql), params)
            return result.all() if result is not None and result.returns_rows else None
    finally:
        await engine.dispose()


async def _inspect(url: str, check):
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            return await connection.run_sync(lambda conn: check(sa.inspect(conn)))
    finally:
        await engine.dispose()


def _shape(inspector):
    columns = {c["name"]: c["nullable"] for c in inspector.get_columns("people")}
    return (
        columns["company_id"],
        "org_name" in columns,
        inspector.has_table("person_sources"),
        inspector.has_table("meet_people_results"),
    )


async def test_down_and_up_with_people_rows(test_database_url):
    user, job, meet, company = uuid4(), uuid4(), uuid4(), uuid4()
    ids = {"u": user, "j": job, "m": meet, "c": company}
    await _run(
        test_database_url,
        [
            (
                "INSERT INTO users (id, email, hashed_password) VALUES (:u, :email, 'x')",
                {"u": user, "email": f"migrate-{user.hex[:8]}@example.com"},
            ),
            (
                "INSERT INTO goals (id, user_id, journey, title, intent) VALUES "
                "(:j, :u, 'job_seeker', 'Jobs', '{}'), "
                "(:m, :u, 'meet_people', 'Meet', '{\"who\": \"PMs\"}')",
                ids,
            ),
            (
                "INSERT INTO companies (id, user_id, goal_id, domain) "
                "VALUES (:c, :u, :j, 'acme.io')",
                ids,
            ),
            (
                "INSERT INTO people (user_id, goal_id, company_id, name, role_category, dedup_key)"
                " VALUES (:u, :j, :c, 'Kept Person', 'founder', 'k1'),"
                " (:u, :m, NULL, 'Meet Person', 'other', 'm1')",
                ids,
            ),
        ],
    )
    config = Config(str(_ALEMBIC_INI))
    config.attributes["configure_url"] = test_database_url
    names = ("SELECT name FROM people WHERE user_id = :u ORDER BY name", {"u": user})
    try:
        await asyncio.to_thread(command.downgrade, config, _PREVIOUS)
        assert await _inspect(test_database_url, _shape) == (False, False, False, False)
        assert await _run(test_database_url, [names]) == [("Kept Person",)]
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")
        await _run(test_database_url, [("DELETE FROM users WHERE id = :u", {"u": user})])
    assert await _inspect(test_database_url, _shape) == (True, True, True, True)
