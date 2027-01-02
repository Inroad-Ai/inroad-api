"""No RLS backstop on this database, so every query here filters by user_id
explicitly. That filter is the authorization boundary, not a convenience."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import and_, case, cast, func, or_, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.pipeline_run import PipelineRun
from app.models.pipeline_step import PipelineStep
from app.models.user import User

_ACTIVE_STATUSES = ("pending", "running")


class _AnyGoal:
    """Marks a lookup by run id that does not care which goal owns the run."""


ANY_GOAL = _AnyGoal()
GoalScope = UUID | None | _AnyGoal

# The error_code of a run the person ended.
STOPPED = "stopped"


def _in_scope(statement, goal_id: GoalScope):
    """A goal id selects that goal's runs; None selects user-level runs."""
    if isinstance(goal_id, _AnyGoal):
        return statement
    if goal_id is None:
        return statement.where(PipelineRun.goal_id.is_(None))
    return statement.where(PipelineRun.goal_id == goal_id)


async def list_active_runs(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID | None,
    kind: str,
    params: dict[str, Any] | None = None,
    subject: str | None = None,
) -> list[PipelineRun]:
    """Pending or running runs for this user, goal and kind, newest first. `params`
    narrows by containment, so {"person_id": ...} matches every sequence
    position for that person."""
    statement = select(PipelineRun).where(
        PipelineRun.user_id == user_id,
        PipelineRun.kind == kind,
        PipelineRun.status.in_(_ACTIVE_STATUSES),
    )
    statement = _in_scope(statement, goal_id)
    if params is not None:
        statement = statement.where(PipelineRun.params.contains(params))
    if subject is not None:
        statement = statement.where(PipelineRun.subject == subject)
    result = await db.execute(statement.order_by(PipelineRun.created_at.desc()))
    return list(result.scalars().all())


async def find_active_run(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID | None,
    kind: str,
    params: dict[str, Any] | None = None,
    subject: str | None = None,
) -> PipelineRun | None:
    """Checked before enqueueing, so a second click gets the run already in
    flight instead of a second one."""
    runs = await list_active_runs(
        db, user_id=user_id, goal_id=goal_id, kind=kind, params=params, subject=subject
    )
    return runs[0] if runs else None


async def create_pipeline_run(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID | None,
    kind: str,
    params: dict[str, Any] | None = None,
    subject: str = "",
    run_id: UUID | None = None,
) -> PipelineRun:
    run = PipelineRun(
        id=run_id or uuid4(),
        user_id=user_id,
        goal_id=goal_id,
        kind=kind,
        params=params,
        subject=subject,
    )
    db.add(run)
    await db.commit()
    await db.refresh(run)
    return run


async def create_handed_off_run(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    kind: str,
    to: str,
    params: dict[str, Any] | None = None,
    subject: str = "",
    run_id: UUID | None = None,
) -> PipelineRun:
    """A run already running and handed off, in one commit, so a slot check
    made under lock_user_runs still holds when it is written."""
    run = PipelineRun(
        id=run_id or uuid4(),
        user_id=user_id,
        goal_id=goal_id,
        kind=kind,
        params=params,
        subject=subject,
        status="running",
        started_at=datetime.now(UTC),
        handed_off_to=to,
    )
    db.add(run)
    await db.commit()
    await db.refresh(run)
    return run


async def get_pipeline_run(
    db: AsyncSession, *, user_id: UUID, run_id: UUID, goal_id: GoalScope = ANY_GOAL
) -> PipelineRun | None:
    """None whether the row is missing or someone else's: a guessed id must
    not confirm another user's run exists."""
    statement = select(PipelineRun).where(PipelineRun.id == run_id, PipelineRun.user_id == user_id)
    result = await db.execute(_in_scope(statement, goal_id))
    return result.scalar_one_or_none()


async def get_latest_run(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID | None, kind: str, subject: str | None = None
) -> PipelineRun | None:
    statement = select(PipelineRun).where(PipelineRun.user_id == user_id, PipelineRun.kind == kind)
    if subject is not None:
        statement = statement.where(PipelineRun.subject == subject)
    result = await db.execute(
        _in_scope(statement, goal_id).order_by(PipelineRun.created_at.desc()).limit(1)
    )
    return result.scalar_one_or_none()


async def list_finished_runs(
    db: AsyncSession,
    *,
    user_id: UUID,
    kind: str,
    subject: str,
    until: datetime,
    limit: int,
) -> list[PipelineRun]:
    """Completed runs of one subject that finished no later than `until`,
    the last finished first."""
    statement = (
        select(PipelineRun)
        .where(
            PipelineRun.user_id == user_id,
            PipelineRun.kind == kind,
            PipelineRun.subject == subject,
            PipelineRun.status == "completed",
            PipelineRun.finished_at <= until,
        )
        .order_by(PipelineRun.finished_at.desc())
        .limit(limit)
    )
    result = await db.execute(statement)
    return list(result.scalars().all())


async def list_runs(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID | None, kind: str, limit: int
) -> list[PipelineRun]:
    """The goal's runs of this kind, newest first."""
    statement = select(PipelineRun).where(PipelineRun.user_id == user_id, PipelineRun.kind == kind)
    result = await db.execute(
        _in_scope(statement, goal_id).order_by(PipelineRun.created_at.desc()).limit(limit)
    )
    return list(result.scalars().all())


async def latest_run_id_with_matches(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID | None, kind: str, excluding: UUID
) -> UUID | None:
    """The newest run of this kind, other than `excluding`, whose save_matches
    step saved at least one company."""
    statement = (
        select(PipelineRun.id)
        .join(PipelineStep, PipelineStep.pipeline_run_id == PipelineRun.id)
        .where(
            PipelineRun.user_id == user_id,
            PipelineRun.kind == kind,
            PipelineRun.id != excluding,
            PipelineStep.step_name == "save_matches",
            PipelineStep.status == "succeeded",
            func.jsonb_array_length(PipelineStep.output["saved_company_ids"]) > 0,
        )
    )
    result = await db.execute(
        _in_scope(statement, goal_id).order_by(PipelineRun.created_at.desc()).limit(1)
    )
    return result.scalar_one_or_none()


async def claim_run(db: AsyncSession, *, run_id: UUID) -> bool:
    """Atomically pending -> running. Returns False if the row was not
    pending - that's the arq-retry-idempotency guarantee itself, not just a
    comment about one: a retried job sees its own earlier attempt already
    claimed the run and no-ops instead of running the graph twice."""
    result = await db.execute(
        update(PipelineRun)
        .where(PipelineRun.id == run_id, PipelineRun.status == "pending")
        .values(status="running", started_at=datetime.now(UTC))
    )
    await db.commit()
    return result.rowcount > 0


async def merge_params(
    db: AsyncSession, *, user_id: UUID, run_id: UUID, values: dict[str, Any]
) -> bool:
    """Adds to a pending or running run's params. False once it has ended."""
    # A run started without params holds JSON null, and null || object is an array.
    current = case(
        (func.jsonb_typeof(PipelineRun.params) == "object", PipelineRun.params),
        else_=cast({}, JSONB),
    )
    result = await db.execute(
        update(PipelineRun)
        .where(
            PipelineRun.id == run_id,
            PipelineRun.user_id == user_id,
            PipelineRun.status.in_(("pending", "running")),
        )
        .values(params=current.concat(cast(values, JSONB)))
        .execution_options(synchronize_session=False)
    )
    await db.commit()
    return result.rowcount > 0


async def get_param(db: AsyncSession, *, user_id: UUID, run_id: UUID, key: str) -> str | None:
    return await db.scalar(
        select(PipelineRun.params[key].astext).where(
            PipelineRun.id == run_id, PipelineRun.user_id == user_id
        )
    )


async def complete_pending(db: AsyncSession, *, user_id: UUID, run_id: UUID) -> None:
    """Ends a run no worker has claimed yet; claim_run then finds nothing."""
    await db.execute(
        update(PipelineRun)
        .where(
            PipelineRun.id == run_id,
            PipelineRun.user_id == user_id,
            PipelineRun.status == "pending",
        )
        .values(status="completed", finished_at=datetime.now(UTC))
        .execution_options(synchronize_session=False)
    )
    await db.commit()


async def mark_finished(
    db: AsyncSession,
    *,
    run_id: UUID,
    status: str,
    error: str | None = None,
    error_code: str | None = None,
) -> None:
    await db.execute(
        update(PipelineRun)
        .where(PipelineRun.id == run_id)
        .values(status=status, error=error, error_code=error_code, finished_at=datetime.now(UTC))
    )
    await db.commit()


async def mark_stopped(db: AsyncSession, *, user_id: UUID, run_id: UUID) -> bool:
    """Ends a pending or running run as stopped by the person. False when it
    had already ended."""
    result = await db.execute(
        update(PipelineRun)
        .where(
            PipelineRun.id == run_id,
            PipelineRun.user_id == user_id,
            PipelineRun.status.in_(("pending", "running")),
        )
        .values(status="completed", error_code=STOPPED, finished_at=datetime.now(UTC))
        .execution_options(synchronize_session=False)
    )
    await db.commit()
    return bool(result.rowcount)


async def is_stopped(db: AsyncSession, *, run_id: UUID) -> bool:
    """The job's check on its own run, which it already holds."""
    code = await db.scalar(select(PipelineRun.error_code).where(PipelineRun.id == run_id))
    return code == STOPPED


async def fail_stale_runs(
    db: AsyncSession, *, kind: str, older_than: datetime, error: str, error_code: str
) -> int:
    """Fails every pending or running run of this kind last touched before
    `older_than`. Deliberately across all users: a maintenance sweep that only
    ever moves a run to failed, never reads one back."""
    result = await db.execute(
        update(PipelineRun)
        .where(
            PipelineRun.kind == kind,
            PipelineRun.status.in_(_ACTIVE_STATUSES),
            func.coalesce(PipelineRun.started_at, PipelineRun.created_at) < older_than,
        )
        .values(status="failed", error=error, error_code=error_code, finished_at=datetime.now(UTC))
    )
    await db.commit()
    return result.rowcount


async def fail_unseen_runs(
    db: AsyncSession,
    *,
    to: str,
    seen_key: str,
    kinds: tuple[str, ...],
    older_than: datetime,
    error: str,
    error_code: str,
) -> int:
    """Fails running runs handed off before `older_than` that the other
    service never acted on. Across all users, like fail_stale_runs."""
    result = await db.execute(
        update(PipelineRun)
        .where(
            PipelineRun.kind.in_(kinds),
            PipelineRun.status == "running",
            PipelineRun.handed_off_to == to,
            PipelineRun.started_at < older_than,
            PipelineRun.params[seen_key].astext.is_(None),
        )
        .values(status="failed", error=error, error_code=error_code, finished_at=datetime.now(UTC))
        .execution_options(synchronize_session=False)
    )
    await db.commit()
    return result.rowcount


async def lock_user_runs(db: AsyncSession, *, user_id: UUID) -> None:
    """Serialises slot decisions for one user until the transaction ends, so
    two dispatchers cannot both take the last slot."""
    await db.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"runs:{user_id}", 0)))
    )


async def count_in_flight(db: AsyncSession, *, user_id: UUID) -> int:
    """Goal runs that hold a slot: running, or pending with a job queued."""
    result = await db.execute(
        select(func.count())
        .select_from(PipelineRun)
        .where(
            PipelineRun.user_id == user_id,
            PipelineRun.goal_id.is_not(None),
            or_(
                PipelineRun.status == "running",
                and_(PipelineRun.status == "pending", PipelineRun.enqueued_at.is_not(None)),
            ),
        )
    )
    return int(result.scalar_one())


async def mark_enqueued(db: AsyncSession, *, user_id: UUID, run_id: UUID) -> None:
    await db.execute(
        update(PipelineRun)
        .where(PipelineRun.id == run_id, PipelineRun.user_id == user_id)
        .values(enqueued_at=func.now())
    )
    await db.commit()


async def list_waiting_runs(db: AsyncSession, *, limit: int) -> list[PipelineRun]:
    """Oldest first, across all users: the dispatcher is a maintenance sweep
    that only ever starts runs the user already asked for."""
    result = await db.execute(
        select(PipelineRun)
        .where(
            PipelineRun.status == "pending",
            PipelineRun.enqueued_at.is_(None),
            PipelineRun.goal_id.is_not(None),
            # Held runs must not fill the batch and keep everyone else waiting.
            PipelineRun.user_id.not_in(select(User.id).where(User.disabled_at.is_not(None))),
        )
        .order_by(PipelineRun.created_at.asc())
        .limit(limit)
    )
    return list(result.scalars().all())


async def take_back(db: AsyncSession, *, user_id: UUID, run_id: UUID, pending: bool) -> None:
    """The run is this service's again: still running, or pending for another job."""
    values: dict[str, Any] = {"handed_off_to": None}
    if pending:
        values |= {"status": "pending", "started_at": None, "enqueued_at": None}
    await db.execute(
        update(PipelineRun)
        .where(PipelineRun.user_id == user_id, PipelineRun.id == run_id)
        .values(**values)
    )
    await db.commit()


async def mark_handed_off(db: AsyncSession, *, user_id: UUID, run_id: UUID, to: str) -> None:
    await db.execute(
        update(PipelineRun)
        .where(PipelineRun.user_id == user_id, PipelineRun.id == run_id)
        .values(handed_off_to=to)
    )
    await db.commit()
