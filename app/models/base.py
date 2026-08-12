"""Declarative base for the new Postgres/SQLAlchemy stack. Alembic
autogenerate targets this base's metadata."""

from __future__ import annotations

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass
