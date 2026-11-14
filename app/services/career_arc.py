from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import profiles as profiles_db
from app.schemas.career_arc import CareerArcDocument
from app.services import profile as profile_service


async def get_career_arc(db: AsyncSession, *, user_id: UUID) -> CareerArcDocument | None:
    profile = await profile_service.get_profile(db, user_id=user_id)
    stored = profile.career_arc_parsed_json
    return CareerArcDocument.model_validate(stored) if stored else None


async def save_career_arc(
    db: AsyncSession, *, user_id: UUID, document: CareerArcDocument
) -> CareerArcDocument:
    await profile_service.get_profile(db, user_id=user_id)
    profile = await profiles_db.update_career_arc(
        db, user_id=user_id, document=document.model_dump(mode="json")
    )
    return CareerArcDocument.model_validate(profile.career_arc_parsed_json)
