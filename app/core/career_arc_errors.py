from __future__ import annotations

from app.core.errors import AppError


class CareerArcTooLong(AppError):
    def __init__(self, *, length: int, limit: int) -> None:
        super().__init__(
            "career_arc_too_long",
            f"This document has {length:,} characters; the limit is {limit:,}. "
            "Upload your most important experiences, or build the rest with us.",
            status_code=422,
            details={"length": length, "limit": limit},
        )


class CareerArcNotFound(AppError):
    def __init__(self) -> None:
        super().__init__(
            "career_arc_not_found",
            "We couldn't find any experiences in that file. A career arc describes "
            "each job or project: what happened, what you did, why, and the result. "
            "Try another file, or build one with us.",
            status_code=422,
        )


class CareerArcAiUnavailable(AppError):
    def __init__(self) -> None:
        super().__init__(
            "career_arc_ai_unavailable",
            "We couldn't process that document right now. Nothing was saved. "
            "Please try again in a minute.",
            status_code=502,
        )


class CareerArcParseBusy(AppError):
    def __init__(self) -> None:
        super().__init__(
            "career_arc_parse_in_progress",
            "Your last document is still being read. Wait for it to finish, then upload again.",
            status_code=409,
        )


class CareerArcRunNotFound(AppError):
    def __init__(self) -> None:
        super().__init__(
            "career_arc_run_not_found", "No such upload for this account", status_code=404
        )


class CareerArcInputExpired(AppError):
    def __init__(self) -> None:
        super().__init__(
            "career_arc_input_expired",
            "That upload expired before it could be read. Upload the file again.",
            status_code=422,
        )
