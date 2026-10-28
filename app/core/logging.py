"""One JSON object per log line, plus a middleware that logs one line per request."""

from __future__ import annotations

import json
import logging
import time
from typing import Any
from uuid import uuid4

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
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(getattr(logging, settings.log_level.upper(), logging.INFO))
    # httpx logs every request URL at INFO, query string included, and
    # Hunter takes its API key as a query parameter.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


access_logger = logging.getLogger("app.access")


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        started = time.perf_counter()
        # Generated server-side rather than accepting a caller-controlled
        # correlation value. Audit rows can safely reference this ID.
        request.state.request_id = uuid4().hex
        response = await call_next(request)
        duration_ms = (time.perf_counter() - started) * 1000

        fields: dict[str, Any] = {
            "request_id": request.state.request_id,
            "method": request.method,
            "path": request.url.path,
            "status_code": response.status_code,
            "duration_ms": round(duration_ms, 2),
        }
        # Set by an auth dependency; omitted entirely rather than logged null.
        user_id = getattr(request.state, "user_id", None)
        if user_id is not None:
            fields["user_id"] = user_id

        access_logger.info("request", extra={"extra_fields": fields})
        response.headers["X-Request-Id"] = request.state.request_id
        return response
