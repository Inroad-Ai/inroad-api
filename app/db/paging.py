"""Helpers for reading one page of a list."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any


def total_from_page(rows: Sequence[Any], *, offset: int, limit: int) -> int | None:
    """How many rows there are in all when this page already shows it, so most lists need
    no second read to count them. None when only a count can tell: the page is full, or
    it starts past the end."""
    if len(rows) >= limit or (not rows and offset > 0):
        return None
    return offset + len(rows)
