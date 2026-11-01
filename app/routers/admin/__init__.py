"""Router factory so admin endpoints are absent from the public API."""

from fastapi import APIRouter

from app.routers.admin import (
    audit,
    auth,
    companies,
    health,
    intelligence,
    me,
    runs,
    sourcing,
    stats,
    users,
)


def build_admin_router() -> APIRouter:
    router = APIRouter()
    router.include_router(auth.router)
    router.include_router(me.router)
    router.include_router(users.router)
    router.include_router(runs.router)
    router.include_router(audit.router)
    router.include_router(stats.router)
    router.include_router(health.router)
    router.include_router(companies.router)
    router.include_router(sourcing.router)
    router.include_router(intelligence.router)
    return router
