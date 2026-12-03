"""Canonical, allow-listed user data export.

Admin exports call this same function so a future self-service endpoint cannot
silently drift to a different contract. Authentication material and encrypted
provider credentials are deliberately absent.
"""

from __future__ import annotations

from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.admin_audit_event import AdminAuditEvent
from app.models.company import Company
from app.models.connection import Connection
from app.models.llm_assignment import LLMAssignment
from app.models.llm_usage_event import LLMUsageEvent
from app.models.notification import Notification
from app.models.outreach_draft import OutreachDraft
from app.models.person import Person
from app.models.pipeline_run import PipelineRun
from app.models.pipeline_step import PipelineStep
from app.models.profile import Profile
from app.models.research_run import ResearchRun
from app.models.user import User
from app.models.user_settings import UserSettings


def _row(row: Any, *, exclude: frozenset[str] = frozenset()) -> dict[str, Any]:
    return {
        column.name: getattr(row, column.name)
        for column in row.__table__.columns
        if column.name not in exclude
    }


async def build_user_data_export(db: AsyncSession, *, user: User) -> dict[str, Any]:
    """Return every user-owned record without secrets or auth material."""
    user_id = user.id
    payload: dict[str, Any] = {
        "user": _row(user, exclude=frozenset({"hashed_password", "google_sub"}))
    }

    for key, model in (("profile", Profile), ("settings", UserSettings)):
        item = await db.scalar(select(model).where(model.user_id == user_id))
        payload[key] = _row(item) if item is not None else None

    collections = (
        ("companies", Company, frozenset()),
        ("people", Person, frozenset()),
        ("outreach", OutreachDraft, frozenset()),
        (
            "connections",
            Connection,
            frozenset({"encrypted_api_key", "encrypted_access_token", "encrypted_refresh_token"}),
        ),
        ("notifications", Notification, frozenset()),
        ("llm_assignments", LLMAssignment, frozenset()),
        ("research_runs", ResearchRun, frozenset()),
        ("pipeline_runs", PipelineRun, frozenset()),
    )
    for key, model, excluded in collections:
        items = (
            await db.scalars(
                select(model).where(model.user_id == user_id).order_by(model.created_at.asc())
            )
        ).all()
        payload[key] = [_row(item, exclude=excluded) for item in items]

    usage_events = (
        await db.scalars(
            select(LLMUsageEvent)
            .where(LLMUsageEvent.user_id == user_id)
            .order_by(LLMUsageEvent.created_at.asc(), LLMUsageEvent.id.asc())
        )
    ).all()
    payload["llm_usage"] = [_row(item) for item in usage_events]

    audit_events = (
        await db.scalars(
            select(AdminAuditEvent)
            .where(AdminAuditEvent.target_user_id == user_id)
            .order_by(AdminAuditEvent.created_at.asc(), AdminAuditEvent.id.asc())
        )
    ).all()
    payload["audit_history"] = [_row(item) for item in audit_events]

    run_ids = [item["id"] for item in payload["pipeline_runs"]]
    if run_ids:
        steps = (
            await db.scalars(select(PipelineStep).where(PipelineStep.pipeline_run_id.in_(run_ids)))
        ).all()
        payload["pipeline_steps"] = [_row(item) for item in steps]
    else:
        payload["pipeline_steps"] = []
    # Persisted as JSONB by the admin worker; UUIDs and timestamps must use
    # the same JSON representation returned by FastAPI endpoints.
    return jsonable_encoder(payload)
