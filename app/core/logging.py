"""Structured JSON logging.

stdlib `logging`, configured to emit one JSON object per line instead of the
default text format, plus an ASGI middleware that logs one line per request
with method, path, status code, duration and (when available) user_id.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from app.core.config import settings


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        extra_fields = getattr(record, "extra_fields", None)
        if extra_fields:
            payload.update(extra_fields)
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload)


def configure_logging() -> None:
    """Point the root logger at a single JSON-lines stream handler.

    Called once, at import time of main.py. Replaces any handlers already on
    the root logger so every module's `logging.getLogger(__name__)` calls
    inherit the JSON format instead of print-style text.
    """
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(getattr(logging, settings.log_level.upper(), logging.INFO))


access_logger = logging.getLogger("app.access")


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    """Logs one JSON line per request: method, path, status_code, duration_ms, user_id."""

    async def dispatch(self, request: Request, call_next) -> Response:
        started = time.perf_counter()
        response = await call_next(request)
        duration_ms = (time.perf_counter() - started) * 1000

        fields: dict[str, Any] = {
            "method": request.method,
            "path": request.url.path,
            "status_code": response.status_code,
            "duration_ms": round(duration_ms, 2),
        }
        # Populated by an auth dependency (see core.auth) once one runs on a
        # route; absent entirely until then, rather than logged as null.
        user_id = getattr(request.state, "user_id", None)
        if user_id is not None:
            fields["user_id"] = user_id

        access_logger.info("request", extra={"extra_fields": fields})
        return response
