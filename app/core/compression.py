"""Gzip for JSON replies. A page of companies is 170 KB as text and about 11 KB compressed."""

from __future__ import annotations

from starlette.middleware.gzip import GZipMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

# Replies here carry tokens. Compressing a secret next to text a stranger can choose lets its
# length give it away (BREACH), and these replies are too small to gain from it.
_NEVER = ("/api/auth/",)
# Below this the saving is less than one packet.
_MINIMUM_BYTES = 1024
# Level 9, the default, takes several times longer for a few percent.
_LEVEL = 5


class CompressionMiddleware:
    """Event streams are left alone by GZipMiddleware itself: each event must leave at once."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.compressed = GZipMiddleware(app, minimum_size=_MINIMUM_BYTES, compresslevel=_LEVEL)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        plain = scope["type"] != "http" or scope["path"].startswith(_NEVER)
        await (self.app if plain else self.compressed)(scope, receive, send)
