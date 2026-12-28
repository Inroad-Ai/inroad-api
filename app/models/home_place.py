"""A place column that never holds or hands out a street address."""

from __future__ import annotations

from typing import Any

from sqlalchemy import Text
from sqlalchemy.types import TypeDecorator

from app.utils.places import home_place


class HomePlace(TypeDecorator[str]):
    """Text cut to city, region and country when written, and when read for rows
    saved before this. Every reader (the page, prompts, other services) gets the
    short form, so no caller has to remember to shorten it."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: str | None, dialect: Any) -> str | None:
        return home_place(value)

    def process_result_value(self, value: str | None, dialect: Any) -> str | None:
        return home_place(value)
