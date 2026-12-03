"""FastAPI app wiring. Routers and middleware only - no route logic here."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.arq_pool import shutdown_arq_pool, startup_arq_pool
from app.core.config import settings
from app.core.errors import AppError, error_body
from app.core.logging import RequestLoggingMiddleware, configure_logging
from app.core.settings import settings as api_settings
from app.core.telemetry import capture_exception, init_observability
from app.routers import (
    auth,
    career_arc,
    companies,
    connections,
    discover_queries,
    health,
    notifications,
    outreach,
    people,
    profile,
    research,
    resume,
)
from app.routers import settings as settings_router
from app.routers.admin import build_admin_router
from app.routers.companies import RESUMABLE_HEADER
from app.utils.http_client import shutdown_http_client, startup_http_client

configure_logging()
logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    await startup_http_client()
    await startup_arq_pool()
    yield
    await shutdown_arq_pool()
    await shutdown_http_client()


def create_app() -> FastAPI:
    init_observability()
    # The admin deployment must accept requests only from its independently
    # configured frontend. ``admin_app_url`` is required and validated when
    # the admin router is enabled, unlike the public API's generic CORS value.
    allowed_origin = (
        api_settings.admin_app_url if api_settings.admin_enabled else settings.allowed_origin
    )
    app = FastAPI(
        title="Inroad API",
        description="Concurrent, timeout-safe company research. One domain in, one dossier out.",
        version="1.0.0",
        lifespan=lifespan,
    )

    # For the separately-hosted frontend; the bundled UI is same-origin.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[allowed_origin],
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
        allow_headers=["*"],
        expose_headers=[RESUMABLE_HEADER],
    )
    app.add_middleware(RequestLoggingMiddleware)

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    app.include_router(health.router)
    app.include_router(research.router)
    app.include_router(companies.router)
    app.include_router(people.router)
    app.include_router(outreach.router)
    app.include_router(auth.router)
    app.include_router(profile.router)
    app.include_router(resume.router)
    app.include_router(career_arc.router)
    app.include_router(connections.router)
    app.include_router(settings_router.router)
    app.include_router(notifications.router)
    app.include_router(discover_queries.router)
    # The public image starts with this disabled. Admin routes only exist in
    # the separate admin deployment, so they cannot leak through the public
    # hostname or its OpenAPI document.
    logger.info("admin_router_enabled=%s", api_settings.admin_enabled)
    if api_settings.admin_enabled:
        app.include_router(build_admin_router())

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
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
        errors = [
            {key: value for key, value in error.items() if key != "input"} for error in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content=error_body("validation_error", "Request validation failed", {"errors": errors}),
        )

    @app.exception_handler(Exception)
    async def handle_unhandled_exception(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled exception")
        capture_exception(exc)
        return JSONResponse(
            status_code=500,
            content=error_body("internal_error", "An unexpected error occurred"),
        )

    return app


app = create_app()
