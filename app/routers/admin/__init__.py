"""Router factory so admin endpoints are absent from the public API."""

from fastapi import APIRouter

from app.routers.admin import audit, auth, me, runs, stats, users


def build_admin_router() -> APIRouter:
    router = APIRouter()
    router.include_router(auth.router)
    router.include_router(me.router)
    router.include_router(users.router)
    router.include_router(runs.router)
    router.include_router(audit.router)
    router.include_router(stats.router)
    return router
