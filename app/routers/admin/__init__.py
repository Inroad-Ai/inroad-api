"""Router factory so admin endpoints are absent from the public API."""

from fastapi import APIRouter

from app.admin_agent_observability import router as agent_observability
from app.admin_panel import routes as admin_panel
from app.routers.admin import auth, me


def build_admin_router() -> APIRouter:
    router = APIRouter()
    router.include_router(auth.router)
    router.include_router(me.router)
    router.include_router(agent_observability.router)
    router.include_router(admin_panel.router)
    return router
