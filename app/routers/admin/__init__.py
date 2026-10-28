"""Router factory so admin endpoints are absent from the public API."""

from fastapi import APIRouter

from app.routers.admin import auth, me


def build_admin_router() -> APIRouter:
    router = APIRouter()
    router.include_router(auth.router)
    router.include_router(me.router)
    return router
