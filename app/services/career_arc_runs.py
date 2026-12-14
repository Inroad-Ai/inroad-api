from __future__ import annotations

import asyncio
import json
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.career_arc_errors import CareerArcParseBusy, CareerArcRunNotFound, CareerArcTooLong
from app.core.career_arc_limits import MAX_DOCUMENT_BYTES, MAX_DOCUMENT_CHARS
from app.db import pipeline_run as pipeline_run_db
from app.models.pipeline_run import PipelineRun
from app.schemas.career_arc import CareerArcParseResult, CareerArcParseRun
from app.services import pipeline_runs as pipeline_runs_service
from app.utils.resume_text import DOCUMENT_FORMATS, extract_text

KIND = "career_arc_parse"
JOB_NAME = "parse_career_arc_job"

# Longer than the job may run, so the text is still there when a queued job
# starts and the result is still there when the page asks.
_TTL_SECONDS = 7200
_PREFIX = "inroad:career-arc"


def _text_key(user_id: UUID) -> str:
    return f"{_PREFIX}:{user_id}:text"


def _progress_key(run_id: UUID) -> str:
    return f"{_PREFIX}:run:{run_id}:progress"


def _result_key(run_id: UUID) -> str:
    return f"{_PREFIX}:run:{run_id}:result"


def _decode(value: Any) -> str | None:
    return value.decode() if isinstance(value, bytes) else value


async def start_parse(
    db: AsyncSession,
    redis: Any,
    *,
    user_id: UUID,
    data: bytes,
    content_type: str,
    filename: str | None,
) -> PipelineRun:
    """Reads the file's text now, so a file we cannot read is refused in the
    request, then queues the slow part. The text waits in Redis for the job;
    it is never written to the database and is deleted when the job ends."""
    text = await asyncio.to_thread(
        extract_text, data, content_type, DOCUMENT_FORMATS, filename, MAX_DOCUMENT_BYTES
    )
    if len(text) > MAX_DOCUMENT_CHARS:
        raise CareerArcTooLong(length=len(text), limit=MAX_DOCUMENT_CHARS)
    if (
        await pipeline_run_db.find_active_run(db, user_id=user_id, goal_id=None, kind=KIND)
        is not None
    ):
        raise CareerArcParseBusy()

    await redis.set(_text_key(user_id), text, ex=_TTL_SECONDS)
    try:
        return await pipeline_runs_service.start_run(
            db, user_id=user_id, kind=KIND, job_name=JOB_NAME, job_args=(str(user_id),)
        )
    except Exception:
        await redis.delete(_text_key(user_id))
        raise


async def read_text(redis: Any, user_id: UUID) -> str | None:
    return _decode(await redis.get(_text_key(user_id)))


async def clear_text(redis: Any, user_id: UUID) -> None:
    await redis.delete(_text_key(user_id))


async def set_progress(redis: Any, run_id: UUID, stage: str, done: int, total: int) -> None:
    key = _progress_key(run_id)
    await redis.hset(key, mapping={"stage": stage, "done": done, "total": total})
    await redis.expire(key, _TTL_SECONDS)


async def store_result(redis: Any, run_id: UUID, result: CareerArcParseResult) -> None:
    await redis.set(_result_key(run_id), result.model_dump_json(), ex=_TTL_SECONDS)


async def get_run(
    db: AsyncSession, redis: Any, *, user_id: UUID, run_id: UUID
) -> CareerArcParseRun:
    run = await pipeline_run_db.get_pipeline_run(db, user_id=user_id, run_id=run_id)
    if run is None or run.kind != KIND:
        raise CareerArcRunNotFound()

    view = CareerArcParseRun.model_validate(run)
    progress = {
        _decode(key): _decode(value)
        for key, value in (await redis.hgetall(_progress_key(run_id))).items()
    }
    view.stage = progress.get("stage")
    view.done = int(progress.get("done") or 0)
    view.total = int(progress.get("total") or 0)
    if run.status == "completed":
        stored = _decode(await redis.get(_result_key(run_id)))
        if stored is None:
            return view.model_copy(
                update={
                    "status": "failed",
                    "error": "That result expired. Upload the file again.",
                    "error_code": "career_arc_result_expired",
                }
            )
        view.result = CareerArcParseResult.model_validate(json.loads(stored))
    return view
