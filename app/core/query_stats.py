"""How many database reads a request makes and how long they take, for the request log, and a
line for any single slow one. Statements are logged with their placeholders, never the values."""

from __future__ import annotations

import logging
import time
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Engine, event

logger = logging.getLogger("app.db")

SLOW_QUERY_MS = 500.0
_SHOWN = 300


@dataclass
class QueryStats:
    queries: int = 0
    ms: float = 0.0


_current: ContextVar[QueryStats | None] = ContextVar("query_stats", default=None)


def start() -> QueryStats:
    """Counts for the current request. The handler runs in a copy of this context, which
    holds the same object."""
    stats = QueryStats()
    _current.set(stats)
    return stats


def install(engine: Engine) -> None:
    @event.listens_for(engine, "before_cursor_execute")
    def before(_conn: Any, _cursor: Any, _sql: str, _params: Any, context: Any, _many: bool):
        context.query_started = time.perf_counter()

    @event.listens_for(engine, "after_cursor_execute")
    def after(_conn: Any, _cursor: Any, sql: str, _params: Any, context: Any, _many: bool):
        ms = (time.perf_counter() - context.query_started) * 1000
        stats = _current.get()
        if stats is not None:
            stats.queries += 1
            stats.ms += ms
        if ms >= SLOW_QUERY_MS:
            logger.warning(
                "slow query",
                extra={
                    "extra_fields": {
                        "duration_ms": round(ms, 2),
                        "statement": " ".join(sql.split())[:_SHOWN],
                    }
                },
            )
