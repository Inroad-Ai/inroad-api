from __future__ import annotations

from app.core.errors import AppError


class FounderRunNotFound(AppError):
    def __init__(self) -> None:
        super().__init__("founder_run_not_found", "We couldn't find that search.", status_code=404)


class FounderProductNotFound(AppError):
    def __init__(self) -> None:
        super().__init__("founder_product_not_found", "Product not found", status_code=404)


class FounderSearchRunning(AppError):
    def __init__(self) -> None:
        super().__init__(
            "search_running",
            "A search is already running. Try again when it ends, or stop it first.",
            status_code=409,
        )


class NothingToSearch(AppError):
    """There is nothing a search for one thing could work on."""

    def __init__(self, message: str) -> None:
        super().__init__("founder_nothing_to_search", message, status_code=409)


class FounderProductLimit(AppError):
    def __init__(self, limit: int) -> None:
        super().__init__(
            "founder_product_limit",
            f"You can have {limit} products. Remove one to add another.",
            status_code=409,
        )


class FounderProductIncomplete(AppError):
    def __init__(self, missing: list[str]) -> None:
        super().__init__(
            "founder_product_incomplete",
            "Add your product, who it is for and where you sell, then search again.",
            status_code=422,
            details={"missing": missing},
        )


class FounderSearchUnavailable(AppError):
    def __init__(self) -> None:
        super().__init__(
            "founder_search_unavailable",
            "The customer search service is not configured.",
            status_code=503,
        )


class FounderSearchFailed(AppError):
    """Sourcing ran the search and it failed; its message is public-facing."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(
            "founder_search_failed",
            message or "The customer search failed.",
            status_code=424,
            details={"sourcing_code": code},
        )
