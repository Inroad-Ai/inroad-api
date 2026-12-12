import asyncio
import uuid
from pathlib import Path

import sqlalchemy as sa
from alembic.config import Config
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import command

_ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"
_BEFORE_GOALS = "d3e6a9c14f52"


async def _run_sql(url: str, statements: list[tuple[str, dict]]) -> list:
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            rows = []
            for sql, params in statements:
                result = await conn.execute(sa.text(sql), params)
                rows = result.fetchall() if result.returns_rows else rows
            return rows
    finally:
        await engine.dispose()


async def test_backfill_gives_each_profile_one_job_seeker_goal(test_database_url):
    config = Config(str(_ALEMBIC_INI))
    config.attributes["configure_url"] = test_database_url
    user_id, run_id, other_run_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    p = {"u": user_id, "r": run_id, "o": other_run_id}

    await asyncio.to_thread(command.downgrade, config, _BEFORE_GOALS)
    try:
        await _run_sql(
            test_database_url,
            [
                ("INSERT INTO users (id, email) VALUES (:u, :e)", {**p, "e": f"{user_id}@t.dev"}),
                (
                    "INSERT INTO profiles (user_id, first_name, last_name, email, target_roles,"
                    " work_preference, regions, resume_parsed_json)"
                    " VALUES (:u, 'A', 'B', 'a@b.dev', ARRAY['Backend Engineer'],"
                    " ARRAY['remote']::work_preference_option[], ARRAY['uk'],"
                    ' CAST(\'{"skills": ["python"]}\' AS jsonb))',
                    p,
                ),
                (
                    "INSERT INTO pipeline_runs (id, user_id, kind, status)"
                    " VALUES (:r, :u, 'company_match', 'completed'),"
                    " (:o, :u, 'career_arc_parse', 'completed')",
                    p,
                ),
            ],
        )
        await asyncio.to_thread(command.upgrade, config, "head")

        goals = await _run_sql(
            test_database_url,
            [("SELECT id, journey, status, intent FROM goals WHERE user_id = :u", p)],
        )
        assert len(goals) == 1
        goal_id, journey, status, intent = goals[0]
        assert (journey, status) == ("job_seeker", "active")
        assert intent["target_roles"] == ["Backend Engineer"]
        assert intent["work_preference"] == ["remote"]
        assert intent["skills"] == ["python"]

        runs = dict(
            await _run_sql(
                test_database_url,
                [("SELECT kind, goal_id FROM pipeline_runs WHERE user_id = :u", p)],
            )
        )
        assert runs["company_match"] == goal_id
        assert runs["career_arc_parse"] is None
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")
        await _run_sql(test_database_url, [("DELETE FROM users WHERE id = :u", p)])


async def test_goal_columns_and_run_goal_id_exist_at_head(test_database_url):
    def columns(table):
        def check(conn):
            return {c["name"]: c["nullable"] for c in sa.inspect(conn).get_columns(table)}

        return check

    engine = create_async_engine(test_database_url)
    try:
        async with engine.connect() as conn:
            goals = await conn.run_sync(columns("goals"))
            runs = await conn.run_sync(columns("pipeline_runs"))
    finally:
        await engine.dispose()
    assert goals["user_id"] is False and goals["intent"] is False and goals["status"] is False
    assert "text" not in goals
    assert runs["goal_id"] is True


_BEFORE_GOAL_SCOPE = "f6a9d2c47e85"


async def test_goal_scope_backfills_existing_rows_and_reverses(test_database_url):
    config = Config(str(_ALEMBIC_INI))
    config.attributes["configure_url"] = test_database_url
    user_id = uuid.uuid4()
    p = {"u": user_id}

    await asyncio.to_thread(command.downgrade, config, _BEFORE_GOAL_SCOPE)
    try:
        await _run_sql(
            test_database_url,
            [
                ("INSERT INTO users (id, email) VALUES (:u, :e)", {**p, "e": f"{user_id}@t.dev"}),
                ("INSERT INTO companies (user_id, domain) VALUES (:u, 'acme.com')", p),
            ],
        )
        await asyncio.to_thread(command.upgrade, config, "head")

        rows = await _run_sql(
            test_database_url,
            [
                (
                    "SELECT c.goal_id = g.id, g.journey FROM companies c"
                    " JOIN goals g ON g.user_id = c.user_id WHERE c.user_id = :u",
                    p,
                )
            ],
        )
        assert rows == [(True, "job_seeker")]

        await asyncio.to_thread(command.downgrade, config, _BEFORE_GOAL_SCOPE)
        left = await _run_sql(
            test_database_url, [("SELECT count(*) FROM companies WHERE user_id = :u", p)]
        )
        assert left == [(1,)]
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")
        await _run_sql(test_database_url, [("DELETE FROM users WHERE id = :u", p)])
