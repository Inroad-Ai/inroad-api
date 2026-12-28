"""Refuses a request body larger than any route accepts, before it is read.
A route's own size check comes too late: FastAPI reads the whole upload first,
even from a caller who is not signed in."""

from __future__ import annotations

import logging

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import error_body

logger = logging.getLogger(__name__)

_MB = 1024 * 1024
# The largest file we take is 20 MB; the rest is room for the form around it.
MAX_BODY_BYTES = 21 * _MB


class BodyLimitMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        declared = dict(scope["headers"]).get(b"content-length", b"")
        over = declared.isdigit() and int(declared) > MAX_BODY_BYTES
        seen = 0

        async def counted() -> Message:
            nonlocal seen, over
            message = await receive()
            seen += len(message.get("body", b""))
            if seen > MAX_BODY_BYTES:
                over = True
                return {"type": "http.disconnect"}
            return message

        async def unless_over(message: Message) -> None:
            if not over:
                await send(message)

        if not over:
            try:
                await self.app(scope, counted, unless_over)
            except Exception:
                if not over:
                    raise
        if over:
            logger.warning(
                "request too large", extra={"extra_fields": {"path": scope.get("path", "")}}
            )
            await JSONResponse(
                status_code=413,
                content=error_body(
                    "request_too_large",
                    "That upload is too large. The most we accept is 20 MB.",
                ),
            )(scope, receive, send)
