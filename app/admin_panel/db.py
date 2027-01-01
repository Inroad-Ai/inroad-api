"""SQL for the admin panel. The only file in this folder that runs queries.

These are staff reads: aggregates read across accounts on purpose, and every
per-account read takes the user id (and goal id) it is scoped to, so a nested
id from another account matches nothing. Every list is bounded.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Row, and_, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_panel.models import AdminExport, AdminOperation, JobRun, OutreachPause
from app.models.admin_session import AdminSession
from app.models.admin_user import AdminUser
from app.models.company import Company
from app.models.connection import Connection
from app.models.do_not_contact import DoNotContact
from app.models.goal import Goal
from app.models.llm_assignment import LLMAssignment
from app.models.match_rating import MatchRating, RatingSync
from app.models.notification import Notification
from app.models.onboarding_draft import OnboardingDraft
from app.models.outreach_draft import OutreachDraft
from app.models.outreach_send_log import OutreachSendLog
from app.models.person import Person
from app.models.pipeline_run import PipelineRun
from app.models.pipeline_step import PipelineStep
from app.models.profile import Profile
from app.models.refresh_token import RefreshToken
from app.models.research_run import ResearchRun
from app.models.today_item_state import TodayItemState
from app.models.user import User
from app.models.user_settings import UserSettings
from app.pipelines.founder_customers.models.founder_result import FounderResult
from app.pipelines.meet_people.models.meet_people import MeetPeopleResult

# ---------- overview ----------


async def goal_counts(db: AsyncSession) -> list[Row[Any]]:
    rows = await db.execute(
        select(Goal.journey, Goal.status, func.count()).group_by(Goal.journey, Goal.status)
    )
    return list(rows.all())


async def run_counts(
    db: AsyncSession, start: datetime, end: datetime, journey: str | None
) -> list[Row[Any]]:
    statement = select(PipelineRun.status, func.count()).where(
        PipelineRun.created_at >= start, PipelineRun.created_at < end
    )
    if journey:
        statement = statement.join(Goal, Goal.id == PipelineRun.goal_id).where(
            Goal.journey == journey
        )
    rows = await db.execute(statement.group_by(PipelineRun.status))
    return list(rows.all())


async def daily_series(
    db: AsyncSession, start: datetime, end: datetime, journey: str | None
) -> list[Row[Any]]:
    """One row per UTC day with signups, finished runs and sends."""
    journey_join = "JOIN goals g ON g.id = r.goal_id AND g.journey = :journey" if journey else ""
    draft_join = "JOIN goals g ON g.id = d.goal_id AND g.journey = :journey" if journey else ""
    sql = text(
        f"""
        WITH days AS (
          SELECT generate_series(date_trunc('day', :start AT TIME ZONE 'UTC'),
                                 date_trunc('day', :end AT TIME ZONE 'UTC'),
                                 interval '1 day')::date AS day
        ),
        s AS (SELECT (created_at AT TIME ZONE 'UTC')::date AS day, count(*) AS n
              FROM users WHERE created_at >= :start AND created_at < :end GROUP BY 1),
        r AS (SELECT (r.finished_at AT TIME ZONE 'UTC')::date AS day,
                     count(*) FILTER (WHERE r.status = 'completed') AS ok,
                     count(*) FILTER (WHERE r.status = 'failed') AS bad
              FROM pipeline_runs r {journey_join}
              WHERE r.finished_at >= :start AND r.finished_at < :end GROUP BY 1),
        m AS (SELECT (d.sent_at AT TIME ZONE 'UTC')::date AS day, count(*) AS n
              FROM outreach_drafts d {draft_join}
              WHERE d.sent_at >= :start AND d.sent_at < :end GROUP BY 1)
        SELECT days.day, coalesce(s.n, 0), coalesce(r.ok, 0), coalesce(r.bad, 0), coalesce(m.n, 0)
        FROM days LEFT JOIN s USING (day) LEFT JOIN r USING (day) LEFT JOIN m USING (day)
        ORDER BY days.day
        """
    )
    params: dict[str, Any] = {"start": start, "end": end}
    if journey:
        params["journey"] = journey
    return list((await db.execute(sql, params)).all())


async def funnel(db: AsyncSession, start: datetime, end: datetime, journey: str | None) -> Row[Any]:
    """Accounts created in the window, and how far each got."""
    goal_filter = "AND g.journey = :journey" if journey else ""
    sql = text(
        f"""
        SELECT
          count(*) AS signed_up,
          count(*) FILTER (WHERE u.email_verified_at IS NOT NULL) AS verified,
          count(*) FILTER (WHERE EXISTS (SELECT 1 FROM profiles p WHERE p.user_id = u.id))
            AS onboarded,
          count(*) FILTER (WHERE EXISTS (
            SELECT 1 FROM goals g WHERE g.user_id = u.id {goal_filter}))
            AS goal,
          count(*) FILTER (WHERE EXISTS (
            SELECT 1 FROM pipeline_runs r JOIN goals g ON g.id = r.goal_id
            WHERE r.user_id = u.id AND r.status = 'completed' {goal_filter})) AS result,
          count(*) FILTER (WHERE EXISTS (
            SELECT 1 FROM outreach_drafts d JOIN goals g ON g.id = d.goal_id
            WHERE d.user_id = u.id AND d.sent_at IS NOT NULL {goal_filter})) AS sent,
          count(*) FILTER (WHERE EXISTS (
            SELECT 1 FROM people p JOIN goals g ON g.id = p.goal_id
            WHERE p.user_id = u.id AND p.replied_at IS NOT NULL {goal_filter})) AS replied
        FROM users u WHERE u.created_at >= :start AND u.created_at < :end
        """
    )
    params: dict[str, Any] = {"start": start, "end": end}
    if journey:
        params["journey"] = journey
    return (await db.execute(sql, params)).one()


async def activation(db: AsyncSession, cohort_start: datetime, cohort_end: datetime) -> Row[Any]:
    """Of accounts created in the mature cohort, those with a profile and a
    completed goal run within seven days of signing up."""
    sql = text(
        """
        SELECT count(*) AS cohort,
          count(*) FILTER (WHERE EXISTS (SELECT 1 FROM profiles p WHERE p.user_id = u.id)
            AND EXISTS (SELECT 1 FROM pipeline_runs r WHERE r.user_id = u.id
              AND r.goal_id IS NOT NULL AND r.status = 'completed'
              AND r.finished_at < u.created_at + interval '7 days')) AS activated
        FROM users u WHERE u.created_at >= :start AND u.created_at < :end
        """
    )
    return (await db.execute(sql, {"start": cohort_start, "end": cohort_end})).one()


async def zero_match_runs(db: AsyncSession, start: datetime, end: datetime) -> Row[Any]:
    """Completed company_match runs, and those after which the goal still had
    no company created during the run."""
    sql = text(
        """
        SELECT count(*) AS completed,
          count(*) FILTER (WHERE NOT EXISTS (
            SELECT 1 FROM companies c WHERE c.user_id = r.user_id AND c.goal_id = r.goal_id
              AND c.updated_at >= r.created_at
              AND c.updated_at <= r.finished_at + interval '1 minute')) AS empty
        FROM pipeline_runs r
        WHERE r.kind = 'company_match' AND r.status = 'completed'
          AND r.finished_at >= :start AND r.finished_at < :end
        """
    )
    return (await db.execute(sql, {"start": start, "end": end})).one()


async def completion_by_kind(db: AsyncSession, start: datetime, end: datetime) -> list[Row[Any]]:
    rows = await db.execute(
        select(
            PipelineRun.kind,
            func.count().filter(PipelineRun.status == "completed"),
            func.count().filter(PipelineRun.status == "failed"),
        )
        .where(PipelineRun.finished_at >= start, PipelineRun.finished_at < end)
        .group_by(PipelineRun.kind)
    )
    return list(rows.all())


async def reply_rate(db: AsyncSession, sent_start: datetime, sent_end: datetime) -> Row[Any]:
    """First messages sent with seven days to observe, those replied to within
    seven days, and those that bounced."""
    sql = text(
        """
        SELECT count(DISTINCT d.id) AS sent,
          count(DISTINCT d.id) FILTER (WHERE p.replied_at IS NOT NULL
            AND p.replied_at <= d.sent_at + interval '7 days') AS replied,
          count(DISTINCT d.id) FILTER (WHERE p.outcome = 'bounced') AS bounced
        FROM outreach_drafts d JOIN people p ON p.id = d.person_id AND p.user_id = d.user_id
        WHERE d.sequence_index = 0 AND d.sent_at >= :start AND d.sent_at < :end
        """
    )
    return (await db.execute(sql, {"start": sent_start, "end": sent_end})).one()


async def queue_delay(db: AsyncSession, start: datetime, end: datetime) -> Row[Any]:
    sql = text(
        """
        SELECT
          percentile_cont(0.5) WITHIN GROUP (
            ORDER BY extract(epoch FROM started_at - coalesce(enqueued_at, created_at))) AS p50,
          percentile_cont(0.95) WITHIN GROUP (
            ORDER BY extract(epoch FROM started_at - coalesce(enqueued_at, created_at))) AS p95,
          count(*) AS n
        FROM pipeline_runs WHERE started_at >= :start AND started_at < :end
        """
    )
    return (await db.execute(sql, {"start": start, "end": end})).one()


async def oldest_waiting_run(db: AsyncSession) -> tuple[int, datetime | None]:
    row = (
        await db.execute(
            select(func.count(), func.min(PipelineRun.created_at)).where(
                PipelineRun.status == "pending"
            )
        )
    ).one()
    return int(row[0] or 0), row[1]


# ---------- users ----------


async def search_users(
    db: AsyncSession,
    *,
    user_id: UUID | None,
    email_prefix: str | None,
    before: tuple[datetime, UUID] | None,
    limit: int,
) -> list[User]:
    statement = select(User)
    if user_id is not None:
        statement = statement.where(User.id == user_id)
    if email_prefix:
        statement = statement.where(User.email.istartswith(email_prefix, autoescape=True))
    if before:
        statement = statement.where(
            or_(
                User.created_at < before[0], and_(User.created_at == before[0], User.id < before[1])
            )
        )
    statement = statement.order_by(User.created_at.desc(), User.id.desc()).limit(limit + 1)
    return list((await db.scalars(statement)).all())


async def active_goal_counts(db: AsyncSession, user_ids: list[UUID]) -> dict[UUID, int]:
    if not user_ids:
        return {}
    rows = await db.execute(
        select(Goal.user_id, func.count())
        .where(Goal.user_id.in_(user_ids), Goal.status == "active")
        .group_by(Goal.user_id)
    )
    return {row[0]: int(row[1]) for row in rows.all()}


async def last_run_at(db: AsyncSession, user_ids: list[UUID]) -> dict[UUID, datetime]:
    if not user_ids:
        return {}
    rows = await db.execute(
        select(PipelineRun.user_id, func.max(PipelineRun.created_at))
        .where(PipelineRun.user_id.in_(user_ids))
        .group_by(PipelineRun.user_id)
    )
    return {row[0]: row[1] for row in rows.all()}


async def get_user(db: AsyncSession, user_id: UUID) -> User | None:
    return await db.scalar(select(User).where(User.id == user_id))


async def get_profile(db: AsyncSession, user_id: UUID) -> Profile | None:
    return await db.scalar(select(Profile).where(Profile.user_id == user_id))


async def get_onboarding_draft(db: AsyncSession, user_id: UUID) -> OnboardingDraft | None:
    return await db.scalar(select(OnboardingDraft).where(OnboardingDraft.user_id == user_id))


async def get_settings(db: AsyncSession, user_id: UUID) -> UserSettings | None:
    return await db.scalar(select(UserSettings).where(UserSettings.user_id == user_id))


async def list_goals(db: AsyncSession, user_id: UUID) -> list[Goal]:
    return list(
        (
            await db.scalars(
                select(Goal)
                .where(Goal.user_id == user_id)
                .order_by(Goal.priority, Goal.created_at)
                .limit(50)
            )
        ).all()
    )


async def get_goal(db: AsyncSession, user_id: UUID, goal_id: UUID) -> Goal | None:
    return await db.scalar(select(Goal).where(Goal.id == goal_id, Goal.user_id == user_id))


async def latest_success(db: AsyncSession, user_id: UUID) -> PipelineRun | None:
    return await db.scalar(
        select(PipelineRun)
        .where(PipelineRun.user_id == user_id, PipelineRun.status == "completed")
        .order_by(PipelineRun.finished_at.desc().nulls_last())
        .limit(1)
    )


async def latest_failure(db: AsyncSession, user_id: UUID) -> PipelineRun | None:
    return await db.scalar(
        select(PipelineRun)
        .where(PipelineRun.user_id == user_id, PipelineRun.status == "failed")
        .order_by(PipelineRun.finished_at.desc().nulls_last())
        .limit(1)
    )


async def runs_for_goal(
    db: AsyncSession, user_id: UUID, goal_id: UUID, limit: int = 20
) -> list[PipelineRun]:
    return list(
        (
            await db.scalars(
                select(PipelineRun)
                .where(PipelineRun.user_id == user_id, PipelineRun.goal_id == goal_id)
                .order_by(PipelineRun.created_at.desc())
                .limit(limit)
            )
        ).all()
    )


async def latest_goal_runs(db: AsyncSession, user_id: UUID) -> dict[UUID, PipelineRun]:
    runs = (
        await db.scalars(
            select(PipelineRun)
            .where(PipelineRun.user_id == user_id, PipelineRun.goal_id.is_not(None))
            .order_by(PipelineRun.created_at.desc())
            .limit(200)
        )
    ).all()
    latest: dict[UUID, PipelineRun] = {}
    for run in runs:
        if run.goal_id is not None:
            latest.setdefault(run.goal_id, run)
    return latest


async def lookup_runs(db: AsyncSession, user_id: UUID) -> list[PipelineRun]:
    return list(
        (
            await db.scalars(
                select(PipelineRun)
                .where(
                    PipelineRun.user_id == user_id,
                    PipelineRun.goal_id.is_(None),
                )
                .order_by(PipelineRun.created_at.desc())
                .limit(10)
            )
        ).all()
    )


async def stage_counts(
    db: AsyncSession, model: Any, user_id: UUID, goal_id: UUID
) -> list[Row[Any]]:
    rows = await db.execute(
        select(model.stage, func.count())
        .where(model.user_id == user_id, model.goal_id == goal_id)
        .group_by(model.stage)
    )
    return list(rows.all())


async def companies_page(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID | None,
    before: tuple[datetime, UUID] | None,
    limit: int,
) -> list[Company]:
    statement = select(Company).where(Company.user_id == user_id)
    if goal_id:
        statement = statement.where(Company.goal_id == goal_id)
    if before:
        statement = statement.where(
            or_(
                Company.updated_at < before[0],
                and_(Company.updated_at == before[0], Company.id < before[1]),
            )
        )
    statement = statement.order_by(Company.updated_at.desc(), Company.id.desc()).limit(limit + 1)
    return list((await db.scalars(statement)).all())


async def researched_company_ids(db: AsyncSession, user_id: UUID, ids: list[UUID]) -> set[UUID]:
    if not ids:
        return set()
    rows = await db.scalars(
        select(ResearchRun.company_id)
        .where(ResearchRun.user_id == user_id, ResearchRun.company_id.in_(ids))
        .distinct()
    )
    return set(rows.all())


async def people_page(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID | None,
    before: tuple[datetime, UUID] | None,
    limit: int,
) -> list[Row[Any]]:
    statement = (
        select(Person, Company.domain)
        .outerjoin(Company, and_(Company.id == Person.company_id, Company.user_id == user_id))
        .where(Person.user_id == user_id)
    )
    if goal_id:
        statement = statement.where(Person.goal_id == goal_id)
    if before:
        statement = statement.where(
            or_(
                Person.updated_at < before[0],
                and_(Person.updated_at == before[0], Person.id < before[1]),
            )
        )
    statement = statement.order_by(Person.updated_at.desc(), Person.id.desc()).limit(limit + 1)
    return list((await db.execute(statement)).all())


async def today_counts(db: AsyncSession, user_id: UUID) -> Row[Any]:
    now = datetime.now(UTC)
    return (
        await db.execute(
            select(
                func.count().filter(
                    TodayItemState.done_at.is_(None),
                    or_(
                        TodayItemState.snoozed_until.is_(None),
                        TodayItemState.snoozed_until <= now,
                    ),
                ),
                func.count().filter(TodayItemState.snoozed_until > now),
                func.count().filter(TodayItemState.done_at.is_not(None)),
            ).where(TodayItemState.user_id == user_id)
        )
    ).one()


async def review_waiting(db: AsyncSession, user_id: UUID) -> int:
    """Drafts not sent and not scheduled: what waits for the person's approval."""
    return int(
        await db.scalar(
            select(func.count()).where(
                OutreachDraft.user_id == user_id,
                OutreachDraft.sent_at.is_(None),
                OutreachDraft.scheduled_for.is_(None),
            )
        )
        or 0
    )


async def drafts_page(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID | None,
    before: tuple[datetime, UUID] | None,
    limit: int,
) -> list[Row[Any]]:
    statement = (
        select(OutreachDraft, Person.replied_at)
        .join(Person, and_(Person.id == OutreachDraft.person_id, Person.user_id == user_id))
        .where(OutreachDraft.user_id == user_id)
    )
    if goal_id:
        statement = statement.where(OutreachDraft.goal_id == goal_id)
    if before:
        statement = statement.where(
            or_(
                OutreachDraft.updated_at < before[0],
                and_(OutreachDraft.updated_at == before[0], OutreachDraft.id < before[1]),
            )
        )
    statement = statement.order_by(OutreachDraft.updated_at.desc(), OutreachDraft.id.desc()).limit(
        limit + 1
    )
    return list((await db.execute(statement)).all())


async def get_draft(db: AsyncSession, user_id: UUID, draft_id: UUID) -> OutreachDraft | None:
    return await db.scalar(
        select(OutreachDraft).where(OutreachDraft.id == draft_id, OutreachDraft.user_id == user_id)
    )


async def get_person(db: AsyncSession, user_id: UUID, person_id: UUID) -> Person | None:
    return await db.scalar(select(Person).where(Person.id == person_id, Person.user_id == user_id))


async def send_log(
    db: AsyncSession, user_id: UUID, goal_id: UUID, person_id: UUID
) -> list[OutreachSendLog]:
    return list(
        (
            await db.scalars(
                select(OutreachSendLog)
                .where(
                    OutreachSendLog.user_id == user_id,
                    OutreachSendLog.goal_id == goal_id,
                    OutreachSendLog.person_id == person_id,
                )
                .order_by(OutreachSendLog.created_at)
                .limit(200)
            )
        ).all()
    )


async def suppression(db: AsyncSession, user_id: UUID, email: str | None) -> DoNotContact | None:
    """The account-wide block list entry covering an address or its domain."""
    if not email or "@" not in email:
        return None
    domain = email.rsplit("@", 1)[1].lower()
    return await db.scalar(
        select(DoNotContact)
        .where(
            DoNotContact.user_id == user_id,
            or_(
                and_(DoNotContact.kind == "email", func.lower(DoNotContact.value) == email.lower()),
                and_(DoNotContact.kind == "domain", func.lower(DoNotContact.value) == domain),
            ),
        )
        .limit(1)
    )


async def connections(db: AsyncSession, user_id: UUID) -> list[Connection]:
    return list(
        (await db.scalars(select(Connection).where(Connection.user_id == user_id).limit(20))).all()
    )


async def assignments(db: AsyncSession, user_id: UUID) -> list[LLMAssignment]:
    return list(
        (
            await db.scalars(
                select(LLMAssignment).where(LLMAssignment.user_id == user_id).limit(50)
            )
        ).all()
    )


async def ratings_summary(
    db: AsyncSession, user_id: UUID, goal_id: UUID | None = None
) -> tuple[list[Row[Any]], datetime | None, datetime | None]:
    statement = select(MatchRating.verdict, func.count(), func.max(MatchRating.updated_at)).where(
        MatchRating.user_id == user_id
    )
    if goal_id:
        statement = statement.where(MatchRating.goal_id == goal_id)
    rows = list((await db.execute(statement.group_by(MatchRating.verdict))).all())
    synced = await db.scalar(select(RatingSync.synced_at).where(RatingSync.user_id == user_id))
    last = max((row[2] for row in rows if row[2]), default=None)
    return rows, last, synced


async def notification_feedback_pending(db: AsyncSession, user_id: UUID) -> int:
    return int(
        await db.scalar(
            select(func.count()).where(
                Notification.user_id == user_id,
                Notification.feedback_version > Notification.feedback_synced_version,
            )
        )
        or 0
    )


async def notifications_page(
    db: AsyncSession, *, user_id: UUID, before: tuple[datetime, UUID] | None, limit: int
) -> list[Notification]:
    statement = select(Notification).where(Notification.user_id == user_id)
    if before:
        statement = statement.where(
            or_(
                Notification.created_at < before[0],
                and_(Notification.created_at == before[0], Notification.id < before[1]),
            )
        )
    statement = statement.order_by(Notification.created_at.desc(), Notification.id.desc()).limit(
        limit + 1
    )
    return list((await db.scalars(statement)).all())


async def goal_table_counts(db: AsyncSession, user_id: UUID, goal_id: UUID) -> dict[str, int]:
    """Counts the journey traces need, from each journey's own goal tables."""
    sql = text(
        """
        SELECT
          (SELECT count(*) FROM founder_products WHERE user_id = :u AND goal_id = :g) AS products,
          (SELECT count(*) FROM founder_contacts WHERE user_id = :u AND goal_id = :g) AS prospects,
          (SELECT count(*) FROM meet_people_results WHERE user_id = :u AND goal_id = :g)
            AS meet_runs,
          (SELECT count(*) FROM meetings WHERE user_id = :u AND goal_id = :g) AS meetings,
          (SELECT count(*) FROM companies WHERE user_id = :u AND goal_id = :g) AS companies,
          (SELECT count(*) FROM people WHERE user_id = :u AND goal_id = :g) AS people,
          (SELECT count(*) FROM people WHERE user_id = :u AND goal_id = :g
             AND email IS NOT NULL) AS with_address,
          (SELECT count(*) FROM outreach_drafts WHERE user_id = :u AND goal_id = :g) AS drafts,
          (SELECT count(*) FROM outreach_drafts WHERE user_id = :u AND goal_id = :g
             AND sent_at IS NOT NULL) AS sent,
          (SELECT count(*) FROM people WHERE user_id = :u AND goal_id = :g
             AND replied_at IS NOT NULL) AS replied,
          (SELECT count(*) FROM research_runs WHERE user_id = :u AND goal_id = :g) AS researched
        """
    )
    row = (await db.execute(sql, {"u": user_id, "g": goal_id})).mappings().one()
    return {key: int(value or 0) for key, value in row.items()}


async def founder_product_updated(
    db: AsyncSession, user_id: UUID, goal_id: UUID
) -> datetime | None:
    return await db.scalar(
        text("SELECT max(updated_at) FROM founder_products WHERE user_id = :u AND goal_id = :g"),
        {"u": user_id, "g": goal_id},
    )


# ---------- runs ----------


async def runs_page(
    db: AsyncSession,
    *,
    user_id: UUID | None,
    goal_id: UUID | None,
    kind: str | None,
    status: str | None,
    error_code: str | None,
    start: datetime | None,
    end: datetime | None,
    before: tuple[datetime, UUID] | None,
    limit: int,
) -> list[PipelineRun]:
    statement = select(PipelineRun)
    if user_id:
        statement = statement.where(PipelineRun.user_id == user_id)
    if goal_id:
        statement = statement.where(PipelineRun.goal_id == goal_id)
    if kind:
        statement = statement.where(PipelineRun.kind == kind)
    if status:
        statement = statement.where(PipelineRun.status == status)
    if error_code:
        statement = statement.where(PipelineRun.error_code == error_code)
    if start:
        statement = statement.where(PipelineRun.created_at >= start)
    if end:
        statement = statement.where(PipelineRun.created_at < end)
    if before:
        statement = statement.where(
            or_(
                PipelineRun.created_at < before[0],
                and_(PipelineRun.created_at == before[0], PipelineRun.id < before[1]),
            )
        )
    statement = statement.order_by(PipelineRun.created_at.desc(), PipelineRun.id.desc()).limit(
        limit + 1
    )
    return list((await db.scalars(statement)).all())


async def get_run(db: AsyncSession, run_id: UUID) -> PipelineRun | None:
    return await db.scalar(select(PipelineRun).where(PipelineRun.id == run_id))


async def steps(db: AsyncSession, run_id: UUID) -> list[PipelineStep]:
    return list(
        (
            await db.scalars(
                select(PipelineStep)
                .where(PipelineStep.pipeline_run_id == run_id)
                .order_by(PipelineStep.started_at)
                .limit(200)
            )
        ).all()
    )


async def steps_for_runs(db: AsyncSession, run_ids: list[UUID]) -> dict[UUID, list[PipelineStep]]:
    """What steps() returns for each run, read in one query."""
    if not run_ids:
        return {}
    ranked = (
        select(
            PipelineStep.id,
            func.row_number()
            .over(partition_by=PipelineStep.pipeline_run_id, order_by=PipelineStep.started_at)
            .label("position"),
        )
        .where(PipelineStep.pipeline_run_id.in_(run_ids))
        .subquery()
    )
    rows = await db.scalars(
        select(PipelineStep)
        .join(ranked, ranked.c.id == PipelineStep.id)
        .where(ranked.c.position <= 200)
        .order_by(PipelineStep.pipeline_run_id, ranked.c.position)
    )
    found: dict[UUID, list[PipelineStep]] = {}
    for step in rows.all():
        found.setdefault(step.pipeline_run_id, []).append(step)
    return found


async def founder_result(db: AsyncSession, run_id: UUID) -> dict[str, Any] | None:
    return await db.scalar(
        select(FounderResult.result).where(FounderResult.pipeline_run_id == run_id)
    )


async def meet_result(db: AsyncSession, run_id: UUID) -> MeetPeopleResult | None:
    return await db.scalar(select(MeetPeopleResult).where(MeetPeopleResult.run_id == run_id))


async def people_of_run(db: AsyncSession, user_id: UUID, run_id: UUID) -> list[Person]:
    rows = await db.scalars(
        select(Person)
        .where(Person.user_id == user_id, Person.run_id == run_id)
        .order_by(Person.rank_score.desc().nulls_last(), Person.fit_score.desc().nulls_last())
        .limit(500)
    )
    return list(rows.all())


async def people_of_company(db: AsyncSession, user_id: UUID, company_id: UUID) -> list[Person]:
    rows = await db.scalars(
        select(Person)
        .where(Person.user_id == user_id, Person.company_id == company_id)
        .order_by(Person.contact_rank.asc().nulls_last(), Person.created_at)
        .limit(500)
    )
    return list(rows.all())


async def companies_by_id(db: AsyncSession, user_id: UUID, ids: list[UUID]) -> list[Company]:
    if not ids:
        return []
    rows = await db.scalars(select(Company).where(Company.user_id == user_id, Company.id.in_(ids)))
    return list(rows.all())


async def drafts_of_run(
    db: AsyncSession, run: PipelineRun, person_id: UUID, sequence_index: int
) -> list[OutreachDraft]:
    """The drafts this run wrote: a run has no id on its drafts, so they are
    the ones for its person and position touched since it was asked for."""
    rows = await db.scalars(
        select(OutreachDraft)
        .where(
            OutreachDraft.user_id == run.user_id,
            OutreachDraft.goal_id == run.goal_id,
            OutreachDraft.person_id == person_id,
            OutreachDraft.sequence_index == sequence_index,
            OutreachDraft.updated_at >= run.created_at,
        )
        .order_by(OutreachDraft.channel)
        .limit(20)
    )
    return list(rows.all())


async def neighbour_runs(db: AsyncSession, run: PipelineRun) -> list[PipelineRun]:
    if run.goal_id is None:
        return []
    return list(
        (
            await db.scalars(
                select(PipelineRun)
                .where(
                    PipelineRun.user_id == run.user_id,
                    PipelineRun.goal_id == run.goal_id,
                    PipelineRun.id != run.id,
                )
                .order_by(func.abs(func.extract("epoch", PipelineRun.created_at - run.created_at)))
                .limit(8)
            )
        ).all()
    )


async def failure_groups(db: AsyncSession, start: datetime, end: datetime) -> list[Row[Any]]:
    rows = await db.execute(
        select(
            PipelineRun.kind,
            PipelineRun.error_code,
            func.count(),
            func.count(func.distinct(PipelineRun.user_id)),
            func.min(PipelineRun.finished_at),
            func.max(PipelineRun.finished_at),
            func.array_agg(PipelineRun.id),
        )
        .where(
            PipelineRun.status == "failed",
            PipelineRun.finished_at >= start,
            PipelineRun.finished_at < end,
        )
        .group_by(PipelineRun.kind, PipelineRun.error_code)
        .order_by(func.count().desc())
        .limit(100)
    )
    return list(rows.all())


async def users_disabled(db: AsyncSession, user_id: UUID) -> bool:
    return bool(
        await db.scalar(
            select(func.count()).where(User.id == user_id, User.disabled_at.is_not(None))
        )
    )


# ---------- job runs ----------


async def job_summaries(
    db: AsyncSession, start: datetime, is_cron: bool | None = None
) -> list[Row[Any]]:
    sql = text(
        """
        SELECT service, function, bool_or(is_cron), count(*),
          count(*) FILTER (WHERE status = 'failed'),
          max(started_at),
          (array_agg(status ORDER BY started_at DESC))[1],
          max(finished_at) FILTER (WHERE status = 'succeeded'),
          (array_agg(error ORDER BY started_at DESC) FILTER (WHERE error IS NOT NULL))[1]
        FROM job_runs WHERE started_at >= :start
          AND (CAST(:is_cron AS boolean) IS NULL OR is_cron = :is_cron)
        GROUP BY service, function ORDER BY function LIMIT 200
        """
    )
    return list((await db.execute(sql, {"start": start, "is_cron": is_cron})).all())


async def last_success_ever(db: AsyncSession) -> dict[str, datetime]:
    rows = await db.execute(
        select(JobRun.function, func.max(JobRun.finished_at))
        .where(JobRun.status == "succeeded")
        .group_by(JobRun.function)
    )
    return {row[0]: row[1] for row in rows.all()}


async def job_runs_page(
    db: AsyncSession,
    *,
    function: str | None,
    status: str | None,
    before: tuple[datetime, UUID] | None,
    limit: int,
    is_cron: bool | None = None,
) -> list[JobRun]:
    statement = select(JobRun)
    if is_cron is not None:
        statement = statement.where(JobRun.is_cron == is_cron)
    if function:
        statement = statement.where(JobRun.function == function)
    if status:
        statement = statement.where(JobRun.status == status)
    if before:
        statement = statement.where(
            or_(
                JobRun.started_at < before[0],
                and_(JobRun.started_at == before[0], JobRun.id < before[1]),
            )
        )
    statement = statement.order_by(JobRun.started_at.desc(), JobRun.id.desc()).limit(limit + 1)
    return list((await db.scalars(statement)).all())


async def job_runs_between(
    db: AsyncSession, start: datetime, end: datetime, functions: list[str]
) -> list[JobRun]:
    return list(
        (
            await db.scalars(
                select(JobRun)
                .where(
                    JobRun.started_at >= start,
                    JobRun.started_at <= end,
                    JobRun.function.in_(functions),
                )
                .order_by(JobRun.started_at)
                .limit(20)
            )
        ).all()
    )


async def job_failure_groups(db: AsyncSession, start: datetime) -> list[Row[Any]]:
    sql = text(
        """
        SELECT function, count(*), max(started_at),
          (array_agg(error ORDER BY started_at DESC))[1]
        FROM job_runs WHERE status = 'failed' AND started_at >= :start
        GROUP BY function ORDER BY count(*) DESC LIMIT 50
        """
    )
    return list((await db.execute(sql, {"start": start})).all())


# ---------- outreach ----------


async def outreach_totals(db: AsyncSession, start: datetime, end: datetime) -> Row[Any]:
    sql = text(
        """
        SELECT
          count(*) FILTER (WHERE created_at >= :start AND created_at < :end) AS drafts,
          count(*) FILTER (WHERE sent_at IS NULL AND scheduled_for IS NOT NULL
                             AND send_error IS NULL) AS scheduled,
          count(*) FILTER (WHERE sent_at >= :start AND sent_at < :end) AS sent,
          count(*) FILTER (WHERE sent_at IS NULL AND send_error IS NOT NULL
                             AND updated_at >= :start) AS failed,
          count(*) FILTER (WHERE sent_at IS NULL AND send_claimed_at IS NOT NULL
                             AND send_claimed_at < now() - interval '10 minutes') AS unknown
        FROM outreach_drafts
        """
    )
    return (await db.execute(sql, {"start": start, "end": end})).one()


async def replies_and_bounces(db: AsyncSession, start: datetime, end: datetime) -> Row[Any]:
    return (
        await db.execute(
            select(
                func.count().filter(Person.replied_at >= start, Person.replied_at < end),
                func.count().filter(
                    Person.outcome == "bounced", Person.outcome_at >= start, Person.outcome_at < end
                ),
            )
        )
    ).one()


async def send_log_actions(db: AsyncSession, start: datetime, end: datetime) -> list[Row[Any]]:
    rows = await db.execute(
        select(OutreachSendLog.action, func.count())
        .where(OutreachSendLog.created_at >= start, OutreachSendLog.created_at < end)
        .group_by(OutreachSendLog.action)
        .order_by(func.count().desc())
        .limit(30)
    )
    return list(rows.all())


async def pauses(db: AsyncSession, *, user_id: UUID | None = None) -> list[OutreachPause]:
    statement = select(OutreachPause)
    if user_id is not None:
        statement = statement.where(
            or_(OutreachPause.user_id == user_id, OutreachPause.user_id.is_(None))
        )
    return list(
        (await db.scalars(statement.order_by(OutreachPause.created_at.desc()).limit(50))).all()
    )


async def active_pause(db: AsyncSession, user_id: UUID) -> OutreachPause | None:
    now = datetime.now(UTC)
    return await db.scalar(
        select(OutreachPause)
        .where(
            or_(OutreachPause.user_id == user_id, OutreachPause.user_id.is_(None)),
            OutreachPause.lifted_at.is_(None),
            OutreachPause.expires_at > now,
        )
        .limit(1)
    )


async def add_pause(db: AsyncSession, **values: Any) -> OutreachPause:
    row = OutreachPause(**values)
    db.add(row)
    await db.flush()
    return row


async def lift_pause(db: AsyncSession, pause_id: UUID, admin_user_id: UUID) -> OutreachPause | None:
    row = await db.scalar(select(OutreachPause).where(OutreachPause.id == pause_id))
    if row is None or row.lifted_at is not None:
        return row
    row.lifted_at = datetime.now(UTC)
    row.lifted_by = admin_user_id
    await db.flush()
    return row


# ---------- companies ----------


async def domain_usage(db: AsyncSession, domains: list[str]) -> dict[str, tuple[int, int]]:
    """Per shared domain: how many goals and accounts hold it. Counts only."""
    if not domains:
        return {}
    rows = await db.execute(
        select(
            Company.domain,
            func.count(func.distinct(Company.goal_id)),
            func.count(func.distinct(Company.user_id)),
        )
        .where(Company.domain.in_(domains))
        .group_by(Company.domain)
    )
    return {row[0]: (int(row[1]), int(row[2])) for row in rows.all()}


async def domain_stages(db: AsyncSession, domain: str) -> list[Row[Any]]:
    rows = await db.execute(
        select(Company.stage, func.count(func.distinct(Company.goal_id)))
        .where(Company.domain == domain)
        .group_by(Company.stage)
    )
    return list(rows.all())


async def domain_research(db: AsyncSession, domain: str) -> tuple[int, datetime | None]:
    row = (
        await db.execute(
            select(func.count(ResearchRun.id), func.max(ResearchRun.created_at))
            .join(Company, Company.id == ResearchRun.company_id)
            .where(Company.domain == domain)
        )
    ).one()
    return int(row[0] or 0), row[1]


async def top_domains(db: AsyncSession, limit: int) -> list[str]:
    rows = await db.scalars(
        select(Company.domain).group_by(Company.domain).order_by(func.count().desc()).limit(limit)
    )
    return list(rows.all())


# ---------- AI ----------


async def assignment_counts(db: AsyncSession) -> list[Row[Any]]:
    rows = await db.execute(
        select(LLMAssignment.purpose, LLMAssignment.provider, LLMAssignment.model, func.count())
        .group_by(LLMAssignment.purpose, LLMAssignment.provider, LLMAssignment.model)
        .order_by(func.count().desc())
        .limit(100)
    )
    return list(rows.all())


async def key_accounts(db: AsyncSession) -> int:
    return int(
        await db.scalar(
            select(func.count(func.distinct(Connection.user_id))).where(
                Connection.encrypted_api_key.is_not(None), Connection.status == "connected"
            )
        )
        or 0
    )


async def total_users(db: AsyncSession) -> int:
    return int(await db.scalar(select(func.count()).select_from(User)) or 0)


# ---------- lifecycle ----------


async def revoke_refresh_tokens(db: AsyncSession, user_id: UUID) -> int:
    result = await db.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )
    return int(result.rowcount or 0)


async def set_disabled(db: AsyncSession, user_id: UUID, disabled: bool) -> None:
    await db.execute(
        update(User)
        .where(User.id == user_id)
        .values(disabled_at=datetime.now(UTC) if disabled else None)
    )


async def set_verified(db: AsyncSession, user_id: UUID) -> None:
    await db.execute(
        update(User)
        .where(User.id == user_id, User.email_verified_at.is_(None))
        .values(email_verified_at=datetime.now(UTC))
    )


async def add_export(db: AsyncSession, **values: Any) -> AdminExport:
    row = AdminExport(**values)
    db.add(row)
    await db.flush()
    return row


async def claim_export(db: AsyncSession, token_hash: str) -> AdminExport | None:
    """Marks a live export redeemed and returns it; a second claim gets None."""
    now = datetime.now(UTC)
    row = await db.scalar(
        update(AdminExport)
        .where(
            AdminExport.token_hash == token_hash,
            AdminExport.redeemed_at.is_(None),
            AdminExport.expires_at > now,
        )
        .values(redeemed_at=now)
        .returning(AdminExport)
    )
    return row


async def export_rows(db: AsyncSession, user_id: UUID) -> dict[str, list[Row[Any]]]:
    """The allow-listed columns an account export carries. No keys, tokens,
    password hashes, message bodies or parsed resume text."""
    queries = {
        "goals": select(Goal.id, Goal.journey, Goal.title, Goal.status, Goal.created_at).where(
            Goal.user_id == user_id
        ),
        "companies": select(
            Company.goal_id, Company.domain, Company.stage, Company.fit_score, Company.created_at
        ).where(Company.user_id == user_id),
        "people": select(
            Person.goal_id,
            Person.name,
            Person.title,
            Person.org_domain,
            Person.stage,
            Person.outcome,
            Person.created_at,
        ).where(Person.user_id == user_id),
        "messages": select(
            OutreachDraft.goal_id,
            OutreachDraft.channel,
            OutreachDraft.sequence_index,
            OutreachDraft.subject,
            OutreachDraft.sent_at,
            OutreachDraft.scheduled_for,
        ).where(OutreachDraft.user_id == user_id),
        "do_not_contact": select(
            DoNotContact.kind, DoNotContact.value, DoNotContact.created_at
        ).where(DoNotContact.user_id == user_id),
    }
    return {
        name: list((await db.execute(statement.limit(5000))).all())
        for name, statement in queries.items()
    }


# ---------- staff ----------


async def staff(db: AsyncSession) -> list[Row[Any]]:
    now = datetime.now(UTC)
    sessions = (
        select(AdminSession.admin_user_id, func.count().label("n"))
        .where(AdminSession.revoked_at.is_(None), AdminSession.expires_at > now)
        .group_by(AdminSession.admin_user_id)
        .subquery()
    )
    rows = await db.execute(
        select(AdminUser, func.coalesce(sessions.c.n, 0))
        .outerjoin(sessions, sessions.c.admin_user_id == AdminUser.id)
        .order_by(AdminUser.created_at)
        .limit(200)
    )
    return list(rows.all())


# ---------- operations ----------


async def find_operation(db: AsyncSession, admin_user_id: UUID, key: str) -> AdminOperation | None:
    return await db.scalar(
        select(AdminOperation).where(
            AdminOperation.admin_user_id == admin_user_id, AdminOperation.idempotency_key == key
        )
    )


async def add_operation(db: AsyncSession, **values: Any) -> AdminOperation:
    row = AdminOperation(**values)
    db.add(row)
    await db.flush()
    return row


async def get_operation(db: AsyncSession, operation_id: UUID) -> AdminOperation | None:
    return await db.scalar(select(AdminOperation).where(AdminOperation.id == operation_id))


async def explore_industries(
    db: AsyncSession, *, q: str | None, cursor: str | None, limit: int
) -> list[Row[Any]]:
    from app.pipelines.industry_explore.models.industry import Industry, IndustryCompany

    # The composite primary key starts with industry_slug: count only the
    # industries in this bounded page rather than grouping the whole catalog.
    companies = (
        select(func.count())
        .select_from(IndustryCompany)
        .where(IndustryCompany.industry_slug == Industry.slug)
        .correlate(Industry)
        .scalar_subquery()
    )
    statement = select(
        Industry.slug,
        Industry.name,
        Industry.version,
        companies.label("companies"),
        Industry.published_at,
        Industry.copied_at,
    ).order_by(Industry.slug)
    if q:
        statement = statement.where(Industry.name.icontains(q, autoescape=True))
    if cursor:
        statement = statement.where(Industry.slug > cursor)
    return list((await db.execute(statement.limit(limit + 1))).all())


async def explore_requests(db: AsyncSession, *, limit: int) -> list[Row[Any]]:
    from app.pipelines.industry_explore.models.industry_request import IndustryRequest

    return list(
        (
            await db.execute(
                select(
                    IndustryRequest.slug,
                    func.count(func.distinct(IndustryRequest.user_id)).label("people"),
                    func.max(IndustryRequest.last_asked_at).label("last_asked_at"),
                )
                .where(IndustryRequest.hidden_at.is_(None))
                .group_by(IndustryRequest.slug)
                .order_by(
                    func.count(func.distinct(IndustryRequest.user_id)).desc(), IndustryRequest.slug
                )
                .limit(limit)
            )
        ).all()
    )


async def scheduled_job_history(
    db: AsyncSession, timeouts: dict[str, float], now: datetime
) -> tuple[list[Row[Any]], list[Row[Any]], list[tuple[JobRun, str]]]:
    """Bounded cross-account worker metadata, grouped once for the whole catalog."""
    from datetime import timedelta

    from sqlalchemy import case
    from sqlalchemy.orm import aliased

    states = ("succeeded", "failed", "interrupted", "skipped", "running")
    stale = or_(
        *(
            and_(
                JobRun.function == name,
                JobRun.started_at <= now - timedelta(seconds=timeout + 30),
            )
            for name, timeout in timeouts.items()
        )
    )
    status = case(
        (JobRun.summary["scheduled_outcome"].as_string() == "skipped", "skipped"),
        (JobRun.summary["scheduled_outcome"].as_string() == "interrupted", "interrupted"),
        (and_(JobRun.status == "running", stale), "interrupted"),
        (JobRun.status.in_(("running", "succeeded", "failed")), JobRun.status),
        else_="interrupted",
    )
    filters = (
        JobRun.service == "inroad-api",
        JobRun.function.in_(timeouts),
        func.coalesce(JobRun.summary["scheduled_skipped"].as_boolean(), False).is_(False),
        JobRun.started_at >= now - timedelta(days=90),
        JobRun.started_at <= now,
    )
    totals = list(
        (
            await db.execute(
                select(
                    JobRun.function,
                    func.min(JobRun.started_at).label("history_started_at"),
                    func.max(JobRun.finished_at)
                    .filter(status == "succeeded")
                    .label("last_success_at"),
                    *(
                        func.count()
                        .filter(status == state, JobRun.started_at >= now - timedelta(days=1))
                        .label(state)
                        for state in states
                    ),
                )
                .where(*filters)
                .group_by(JobRun.function)
            )
        ).all()
    )
    # AT TIME ZONE prevents a database session timezone from moving day boundaries.
    day = func.date(func.timezone("UTC", JobRun.started_at))
    daily = list(
        (
            await db.execute(
                select(
                    JobRun.function,
                    day.label("day"),
                    *(func.count().filter(status == state).label(state) for state in states),
                )
                .where(*filters, JobRun.started_at >= now - timedelta(days=30))
                .group_by(JobRun.function, day)
                .order_by(day)
            )
        ).all()
    )
    recent = (
        select(
            JobRun,
            status.label("projected_status"),
            func.row_number()
            .over(
                partition_by=JobRun.function, order_by=(JobRun.started_at.desc(), JobRun.id.desc())
            )
            .label("position"),
        )
        .where(*filters)
        .subquery()
    )
    model = aliased(JobRun, recent)
    rows = await db.execute(
        select(model, recent.c.projected_status)
        .where(recent.c.position <= 50)
        .order_by(model.started_at.desc(), model.id.desc())
    )
    return totals, daily, [(row[0], row[1]) for row in rows]
