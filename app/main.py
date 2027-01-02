"""FastAPI app wiring. Routers and middleware only - no route logic here."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.analytics import shutdown_analytics, startup_analytics
from app.core.arq_pool import shutdown_arq_pool, startup_arq_pool
from app.core.body_limit import BodyLimitMiddleware
from app.core.compression import CompressionMiddleware
from app.core.config import settings
from app.core.errors import AppError, error_body
from app.core.inbound_auth.service_auth import install_service_auth
from app.core.inbound_auth.service_auth_keys import build_binding
from app.core.logging import RequestLoggingMiddleware, configure_logging
from app.core.settings import settings as api_settings
from app.goals import routes as goals_routes
from app.journeys import loader as journey_loader
from app.outreach_auto import routes as outreach_auto_routes
from app.outreach_evidence import routes as outreach_evidence_routes
from app.routers import (
    ask,
    auth,
    career_arc,
    companies,
    companies_match,
    connections,
    discover_queries,
    do_not_contact,
    founder_brief,
    health,
    industries,
    internal_agents,
    internal_workspace,
    journey_recommendation,
    messages,
    notifications,
    onboarding,
    outreach,
    outreach_batch,
    people,
    profile,
    profile_found,
    profile_name_search,
    projects,
    research,
    resume,
    review,
    saved,
    sender_domain,
    tailor,
    today,
)
from app.routers import settings as settings_router
from app.routers.admin import build_admin_router
from app.routers.companies import RESUMABLE_HEADER
from app.services import company_funding
from app.utils.http_client import shutdown_http_client, startup_http_client

configure_logging()
logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    await startup_http_client()
    await startup_arq_pool()
    startup_analytics()
    install_service_auth(build_binding(api_settings.agents_trusted_issuers))
    yield
    install_service_auth(None)
    await shutdown_analytics()
    await company_funding.shutdown()
    await shutdown_arq_pool()
    await shutdown_http_client()


def validation_message(errors: list[Any]) -> str:
    """The first problem in words a person can act on: clients show this as is."""
    if not errors:
        return "Check what you entered and try again."
    first = errors[0]
    reason = str(first.get("msg") or "not accepted").removeprefix("Value error, ")
    reason = reason.removeprefix("value is not a valid email address: ")
    names = [p for p in first.get("loc", ()) if isinstance(p, str)]
    field = names[-1] if names else ""
    if field in ("", "body", "query", "path", "header"):
        return reason
    return f"{field.replace('_', ' ').capitalize()}: {reason}"


def create_app() -> FastAPI:
    app = FastAPI(
        title="Introlee API",
        description="Concurrent, timeout-safe company research. One domain in, one dossier out.",
        version="1.0.0",
        lifespan=lifespan,
    )

    # For the separately-hosted frontend; the bundled UI is same-origin.
    # Added first, so it sits inside CORS and the request log.
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(CompressionMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.allowed_origins),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
        allow_headers=["*"],
        expose_headers=[RESUMABLE_HEADER],
        # The web app is on another origin, so each new address costs an extra round trip to
        # ask first. Browsers remember the answer this long (Chrome stops at two hours).
        max_age=7200,
    )
    app.add_middleware(RequestLoggingMiddleware)

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    def _include_goal_scoped(router: APIRouter) -> None:
        app.include_router(router, prefix="/api")
        app.include_router(router, prefix="/api/goals/{goal_id}/job-seeker")

    app.include_router(health.router)
    app.include_router(research.router)
    app.include_router(companies_match.router)
    _include_goal_scoped(companies.router)
    _include_goal_scoped(people.router)
    _include_goal_scoped(outreach.router)
    _include_goal_scoped(outreach_batch.router)
    _include_goal_scoped(outreach_auto_routes.router)
    _include_goal_scoped(outreach_evidence_routes.router)
    app.include_router(auth.router)
    app.include_router(onboarding.router)
    app.include_router(profile.router)
    app.include_router(profile_found.router)
    app.include_router(profile_name_search.router)
    app.include_router(resume.router)
    app.include_router(career_arc.router)
    app.include_router(connections.router)
    app.include_router(settings_router.router)
    _include_goal_scoped(notifications.router)
    app.include_router(discover_queries.router)
    _include_goal_scoped(today.router)
    _include_goal_scoped(review.router)
    _include_goal_scoped(messages.router)
    app.include_router(do_not_contact.router)
    app.include_router(sender_domain.router)
    app.include_router(goals_routes.router)
    app.include_router(ask.router)
    app.include_router(projects.router)
    app.include_router(tailor.router)
    app.include_router(founder_brief.router)
    app.include_router(industries.router)
    # Admin routes exist only in the admin deployment (INROAD_ADMIN_ENABLED=true).
    if api_settings.admin_enabled:
        app.include_router(build_admin_router())
    app.include_router(saved.router)
    app.include_router(journey_recommendation.router)
    app.include_router(internal_agents.router)
    app.include_router(internal_workspace.router)
    for journey_router in journey_loader.routers():
        app.include_router(journey_router)

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        # Code and path only: a message or a body can hold what the person sent.
        fields = {"code": exc.code, "status_code": exc.status_code, "path": request.url.path}
        if user_id := getattr(request.state, "user_id", None):
            fields["user_id"] = user_id
        logger.log(
            logging.WARNING if exc.status_code >= 500 else logging.INFO,
            "request refused",
            extra={"extra_fields": fields},
        )
        return JSONResponse(
            status_code=exc.status_code,
            content=error_body(exc.code, exc.message, exc.details),
            headers=exc.headers or None,
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
        return JSONResponse(status_code=exc.status_code, content=error_body("http_error", detail))

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # "input" is dropped: it echoes back what was submitted, which can be a
        # pasted API key or a password.
        # "ctx" can hold the ValueError a custom validator raised, which is not
        # JSON: it is turned into text so the answer stays a 422, not a 500.
        errors = [
            {
                key: {k: str(v) for k, v in value.items()} if key == "ctx" else value
                for key, value in error.items()
                if key != "input"
            }
            for error in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content=error_body("validation_error", validation_message(errors), {"errors": errors}),
        )

    @app.exception_handler(Exception)
    async def handle_unhandled_exception(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled exception")
        return JSONResponse(
            status_code=500,
            content=error_body("internal_error", "An unexpected error occurred"),
        )

    return app


app = create_app()
