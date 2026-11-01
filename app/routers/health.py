"""Health check and the bundled static SPA's index route."""

from __future__ import annotations

from pathlib import Path

from arq.constants import health_check_key_suffix
from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse

from app.core.arq_pool import get_arq_pool
from app.core.config import settings
from app.core.settings import settings as api_settings
from app.db.session import engine
from app.schemas.health import HealthResponse

router = APIRouter(tags=["meta"])

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


@router.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@router.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(
        status="ok",
        service_timeout=settings.service_timeout,
        total_timeout=settings.total_timeout,
    )


@router.get("/ready")
async def ready() -> JSONResponse:
    """Readiness is deliberately stricter than process liveness."""
    postgres = redis = worker = False
    worker_details: str | None = None
    try:
        async with engine.connect() as connection:
            from sqlalchemy import text

            await connection.execute(text("SELECT 1"))
        postgres = True
    except Exception:  # pragma: no cover - operational dependency failure
        pass
    try:
        redis_pool = get_arq_pool()
        redis = bool(await redis_pool.ping())
        key = f"{api_settings.arq_queue_name}{health_check_key_suffix}"
        worker_details = await redis_pool.get(key)
        worker = worker_details is not None
    except Exception:  # pragma: no cover - operational dependency failure
        pass
    body = {
        "status": "ok" if postgres and redis and worker else "unavailable",
        "dependencies": {"postgres": postgres, "redis": redis, "worker": worker},
    }
    return JSONResponse(status_code=200 if body["status"] == "ok" else 503, content=body)
