"""Router factory so admin endpoints are absent from the public API."""

from fastapi import APIRouter

from app.routers.admin import (
    admins,
    audit,
    auth,
    companies,
    deletions,
    exports,
    health,
    intelligence,
    llm,
    me,
    runs,
    sourcing,
    stats,
    user_actions,
    users,
)


def build_admin_router() -> APIRouter:
    router = APIRouter()
    router.include_router(auth.router)
    router.include_router(me.router)
    router.include_router(users.router)
    router.include_router(user_actions.router)
    router.include_router(runs.router)
    router.include_router(audit.router)
    router.include_router(stats.router)
    router.include_router(health.router)
    router.include_router(companies.router)
    router.include_router(sourcing.router)
    router.include_router(intelligence.router)
    router.include_router(llm.router)
    router.include_router(exports.router)
    router.include_router(deletions.router)
    router.include_router(admins.router)
    return router
