from __future__ import annotations

from app.core.errors import AppError


class MeetRunNotFound(AppError):
    def __init__(self) -> None:
        super().__init__(
            "meet_people_run_not_found", "We couldn't find that search.", status_code=404
        )


class PeopleSearchUnavailable(AppError):
    """Sourcing is not configured or did not answer."""

    def __init__(self) -> None:
        super().__init__(
            "people_search_unavailable",
            "The people search is not reachable right now. Try again in a few minutes.",
            status_code=424,
        )


class PeopleSearchFailed(AppError):
    """Sourcing ran the search and it failed; its message is public-facing."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(
            "people_search_failed",
            message or "The people search failed. Try again.",
            status_code=424,
            details={"sourcing_code": code},
        )


class PeopleSearchWebDown(AppError):
    """Every web search failed and nothing else found anyone: no result at
    all says nothing about the people, so the run fails instead of reporting
    that nobody was found."""

    def __init__(self) -> None:
        super().__init__(
            "people_search_web_down",
            "Our web search is not available right now, so nothing was searched. "
            "Try again in a few minutes.",
            status_code=424,
        )
