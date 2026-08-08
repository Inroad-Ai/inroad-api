"""The application's error response shape: {"error": {"code", "message", "details"}}.

Services raise AppError for business-level failures (a resource that can't be
found, a precondition that isn't met); main.py's exception handlers turn it,
along with FastAPI's own HTTPException/validation errors and anything
unhandled, into this same shape.
"""

from __future__ import annotations

from typing import Any, Optional


class AppError(Exception):
    """Raise from a service to produce a structured, typed error response."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 400,
        details: Optional[dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details or {}


def error_body(code: str, message: str, details: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "details": details or {}}}
