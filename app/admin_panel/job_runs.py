"""Worker hooks that keep one row per job try in job_runs, so the admin panel
can show every cron and job run, its last success and its failures.

The hooks never raise: a broken recorder must not stop real work. Crons and
keep_result=0 jobs leave no result in Redis, so the outcome comes from the
line arq's worker logs for every job ("failed", "retrying" or done); a job
with neither a result nor such a line ends as "unknown", never a guess.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from arq.jobs import Job
from sqlalchemy import delete, update
from sqlalchemy.dialects.postgresql import insert

from app.admin_panel.models import JobRun
from app.core.settings import settings
from app.db.session import async_session_factory

logger = logging.getLogger(__name__)

_SERVICE = "inroad-api"
_KEY = "admin_job_run"
_ROW = "admin_job_run_id"
_MAX_ERROR = 500
# The panel looks back 90 days at most.
_KEEP = timedelta(days=90)
_PRUNE_AFTER = "cron:expire_stale_runs"
_OUTCOMES: dict[str, str] = {}


def _error(kind: object, message: object) -> str:
    """First line only: a database error goes on to print the row's values."""
    lines = str(message).splitlines()
    return f"{kind}: {lines[0] if lines else ''}"[:_MAX_ERROR]


def _take_outcome(job_id: str, function: str | None) -> str | None:
    by_job = _OUTCOMES.pop(f"{job_id}:{function}", None)
    return by_job or _OUTCOMES.pop(str(function), None)


class _OutcomeHandler(logging.Handler):
    """Notes failed and retried jobs from arq's own worker log lines, by the name arq
    gives them there: "job id:function", or the function alone for a cron."""

    def emit(self, record: logging.LogRecord) -> None:
        msg = str(record.msg)
        if not isinstance(record.args, tuple) or len(record.args) < 2:
            return
        ref = str(record.args[1])
        if " failed, " in msg and len(record.args) >= 4:
            _OUTCOMES[ref] = _error(record.args[2], record.args[3])
        elif "retrying" in msg or "will be run again" in msg:
            _OUTCOMES[ref] = "retrying"


_handler = _OutcomeHandler(level=logging.INFO)


def _listen() -> None:
    worker_log = logging.getLogger("arq.worker")
    if _handler not in worker_log.handlers:
        worker_log.addHandler(_handler)


def _summary(value: Any) -> dict[str, Any] | None:
    """Small, safe summary of a job's return value: counts and flags only."""
    if isinstance(value, dict):
        kept = {
            key: item
            for key, item in list(value.items())[:20]
            if isinstance(item, (int, float, bool))
        }
        return kept or None
    if isinstance(value, (int, float, bool)):
        return {"value": value}
    return None


async def on_job_start(ctx: dict[str, Any]) -> None:
    try:
        for marker in (
            "scheduled_lock_skipped",
            "scheduled_outcome",
            "scheduled_error_code",
            "scheduled_counts",
        ):
            ctx.pop(marker, None)
        _listen()
        job_id = str(ctx["job_id"])
        queue = settings.arq_queue_name
        info = await Job(job_id, ctx["redis"], _queue_name=queue).info()
        if info is not None:
            function = info.function
        elif job_id.startswith("cron:"):
            function = job_id.split(":")[1]
        else:
            function = "unknown"
        ctx[_KEY] = function
        _take_outcome(job_id, function)
        async with async_session_factory() as db:
            row_id = await db.scalar(
                insert(JobRun)
                .values(
                    service=_SERVICE,
                    function=function,
                    job_id=job_id,
                    job_try=int(ctx.get("job_try") or 1),
                    is_cron=job_id.startswith("cron:") or function.startswith("cron:"),
                    status="running",
                    enqueued_at=ctx.get("enqueue_time"),
                    started_at=datetime.now(UTC),
                )
                .returning(JobRun.id)
            )
            await db.commit()
        ctx[_ROW] = row_id
    except Exception:  # noqa: BLE001 - recording must never stop the job
        logger.warning("admin.job_run_start_not_recorded", exc_info=True)


async def after_job_end(ctx: dict[str, Any]) -> None:
    try:
        job_id = str(ctx["job_id"])
        queue = settings.arq_queue_name
        result = await Job(job_id, ctx["redis"], _queue_name=queue).result_info()
        values: dict[str, Any] = {"finished_at": datetime.now(UTC)}
        logged = _take_outcome(job_id, ctx.get(_KEY))
        if result is None and logged == "retrying":
            values["status"], values["error"] = "failed", "stopped early; arq will run it again"
        elif result is None and logged:
            values["status"], values["error"] = "failed", logged
        elif result is None:
            values["status"] = "succeeded" if ctx.get(_KEY) else "unknown"
        elif result.success:
            values["status"] = "succeeded"
            values["summary"] = _summary(result.result)
        else:
            values["status"] = "failed"
            values["error"] = _error(type(result.result).__name__, result.result)
        if ctx.get("scheduled_counts"):
            values["summary"] = _summary(ctx["scheduled_counts"])
        if ctx.get("scheduled_outcome") in {"skipped", "interrupted"}:
            values["summary"] = {
                **(values.get("summary") or {}),
                "scheduled_outcome": ctx["scheduled_outcome"],
            }
        if ctx.get("scheduled_outcome") in {"failed", "interrupted"}:
            values["status"] = "failed"
            values["error"] = ctx.get("scheduled_error_code") or "job_failed"
        if ctx.get("scheduled_lock_skipped"):
            values["summary"] = {"scheduled_skipped": True}
        row_id = ctx.get(_ROW)
        if row_id is None:
            return
        async with async_session_factory() as db:
            await db.execute(update(JobRun).where(JobRun.id == row_id).values(**values))
            if ctx.get(_KEY) == _PRUNE_AFTER:
                # Every cron run adds a row, so the cleanup cron's own record removes old ones.
                await db.execute(
                    delete(JobRun).where(JobRun.started_at < values["finished_at"] - _KEEP)
                )
            await db.commit()
    except Exception:  # noqa: BLE001 - recording must never stop the job
        logger.warning("admin.job_run_end_not_recorded", exc_info=True)
