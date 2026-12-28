from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, File, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.arq_pool import get_arq_pool
from app.core.auth import require_user_id
from app.core.career_arc_limits import MAX_DOCUMENT_BYTES
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import CAREER_ARC_PARSE_PER_USER
from app.db.session import get_db
from app.schemas.career_arc import CareerArcDocument, CareerArcParseRun, CareerArcParseStart
from app.services import career_arc as career_arc_service
from app.services import career_arc_runs

router = APIRouter(prefix="/api/career-arc", tags=["career-arc"])


def get_redis() -> Any:
    return get_arq_pool()


@router.post(
    "/parse",
    status_code=202,
    response_model=CareerArcParseStart,
    dependencies=[Depends(limit_by_user(CAREER_ARC_PARSE_PER_USER))],
)
async def start_parse(
    file: UploadFile = File(...),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
    redis: Any = Depends(get_redis),
) -> CareerArcParseStart:
    run = await career_arc_runs.start_parse(
        db,
        redis,
        user_id=user_id,
        data=await file.read(MAX_DOCUMENT_BYTES + 1),
        content_type=file.content_type or "",
        filename=file.filename,
    )
    return CareerArcParseStart(run_id=run.id)


@router.get("/parse/{run_id}", response_model=CareerArcParseRun)
async def get_parse_run(
    run_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
    redis: Any = Depends(get_redis),
) -> CareerArcParseRun:
    return await career_arc_runs.get_run(db, redis, user_id=user_id, run_id=run_id)


@router.get("", response_model=CareerArcDocument | None)
async def get_career_arc(
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> CareerArcDocument | None:
    return await career_arc_service.get_career_arc(db, user_id=user_id)


@router.put("", response_model=CareerArcDocument)
async def put_career_arc(
    body: CareerArcDocument,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> CareerArcDocument:
    return await career_arc_service.save_career_arc(db, user_id=user_id, document=body)
