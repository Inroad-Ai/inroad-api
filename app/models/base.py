"""Declarative base for the new Postgres/SQLAlchemy stack. Alembic
autogenerate targets this base's metadata."""

from __future__ import annotations

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


def in_list(column: str, values: tuple[str, ...]) -> str:
    """Renders a CHECK constraint's `column IN (...)` clause. Shared once a
    third model needed the same one-liner (company, pipeline_run,
    pipeline_step) - see code-standards §0 on when to extract."""
    joined = ", ".join(f"'{value}'" for value in values)
    return f"{column} in ({joined})"
