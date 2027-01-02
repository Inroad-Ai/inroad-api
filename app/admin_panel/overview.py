"""Overview statistics: one UTC window, the same filter for totals and series."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_panel import db as panel_db
from app.admin_panel.access import window
from app.admin_panel.schemas import (
    CountItem,
    DayPoint,
    FunnelStep,
    JourneyGoals,
    Metric,
    OverviewResponse,
    Window,
)
from app.journeys.registry import JOURNEYS

_OBSERVE = timedelta(days=7)


def _rate(numerator: int, denominator: int) -> float | None:
    return round(100 * numerator / denominator, 1) if denominator else None


async def read(db: AsyncSession, *, days: int, journey: str | None) -> OverviewResponse:
    start, end = window(days)
    journey = journey if journey in JOURNEYS else None
    q = f"&days={days}" + (f"&journey={journey}" if journey else "")

    statuses = dict(await panel_db.run_counts(db, start, end, journey))
    goals: dict[str, JourneyGoals] = {}
    for key, status, count in await panel_db.goal_counts(db):
        row = goals.setdefault(key, JourneyGoals(journey=key, active=0, paused=0, done=0))
        if status in {"active", "paused", "done"}:
            setattr(row, status, int(count))
    funnel = await panel_db.funnel(db, start, end, journey)
    totals = [
        CountItem(key="signups", label="New accounts", value=funnel.signed_up, href=f"/users?{q}"),
        CountItem(
            key="active_goals",
            label="Active goals",
            value=sum(g.active for k, g in goals.items() if not journey or k == journey),
        ),
        CountItem(
            key="runs_completed",
            label="Runs completed",
            value=int(statuses.get("completed", 0)),
            href=f"/runs?status=completed{q}",
        ),
        CountItem(
            key="runs_failed",
            label="Runs failed",
            value=int(statuses.get("failed", 0)),
            href=f"/runs?status=failed{q}",
        ),
        CountItem(
            key="runs_active",
            label="Runs waiting or running",
            value=int(statuses.get("pending", 0)) + int(statuses.get("running", 0)),
            href=f"/runs?status=running{q}",
        ),
    ]
    series = [
        DayPoint(day=row[0], signups=row[1], runs_completed=row[2], runs_failed=row[3], sent=row[4])
        for row in await panel_db.daily_series(db, start, end, journey)
    ]
    steps = [
        ("signed_up", "Signed up", funnel.signed_up),
        ("verified", "Verified email", funnel.verified),
        ("onboarded", "Finished onboarding", funnel.onboarded),
        ("goal", "Created a goal", funnel.goal),
        ("result", "Got a first result", funnel.result),
        ("sent", "Sent a first message", funnel.sent),
        ("replied", "Got a reply", funnel.replied),
    ]
    return OverviewResponse(
        window=Window(days=days, start=start, end=end),
        journey=journey,
        generated_at=datetime.now(UTC),
        totals=totals,
        goals_by_journey=sorted(goals.values(), key=lambda g: g.journey),
        timeseries=series,
        funnel=[FunnelStep(key=k, label=label, value=int(v)) for k, label, v in steps],
        metrics=await _metrics(db, start, end),
    )


async def _metrics(db: AsyncSession, start: datetime, end: datetime) -> list[Metric]:
    mature_end = end - _OBSERVE
    act = await panel_db.activation(db, start, mature_end) if mature_end > start else None
    zero = await panel_db.zero_match_runs(db, start, end)
    kinds = await panel_db.completion_by_kind(db, start, end)
    ok = sum(int(r[1]) for r in kinds)
    bad = sum(int(r[2]) for r in kinds)
    reply = await panel_db.reply_rate(db, start, mature_end) if mature_end > start else None
    delay = await panel_db.queue_delay(db, start, end)
    metrics = [
        Metric(
            key="activation",
            label="Activation",
            value=_rate(act.activated, act.cohort) if act else None,
            numerator=act.activated if act else None,
            denominator=act.cohort if act else None,
            definition=(
                "Accounts that finished onboarding and got a completed goal run within 7 days "
                "of signing up, out of accounts old enough to have had 7 days."
            ),
            note=None if act else "No account in this window is 7 days old yet.",
        ),
        Metric(
            key="zero_matches",
            label="Searches with no matches",
            value=_rate(zero.empty, zero.completed),
            numerator=zero.empty,
            denominator=zero.completed,
            definition=(
                "Completed company matching runs after which the goal had no company saved "
                "during the run, out of completed matching runs. Failed runs are not counted."
            ),
        ),
        Metric(
            key="run_completion",
            label="Run completion",
            value=_rate(ok, ok + bad),
            numerator=ok,
            denominator=ok + bad,
            definition="Completed runs out of finished (completed or failed) runs.",
        ),
        Metric(
            key="reply_rate",
            label="Reply rate",
            value=_rate(reply.replied, reply.sent) if reply else None,
            numerator=reply.replied if reply else None,
            denominator=reply.sent if reply else None,
            definition=(
                "First messages replied to within 7 days, out of first messages sent with 7 "
                "days to observe. Bounces are reported separately."
            ),
            note=f"{reply.bounced} bounced" if reply else "No message is 7 days old yet.",
        ),
        Metric(
            key="queue_delay_p50",
            label="Queue delay p50",
            value=round(delay.p50, 1) if delay.p50 is not None else None,
            denominator=delay.n,
            unit="seconds",
            definition="Time from queueing to start for runs that started in the window.",
        ),
        Metric(
            key="queue_delay_p95",
            label="Queue delay p95",
            value=round(delay.p95, 1) if delay.p95 is not None else None,
            denominator=delay.n,
            unit="seconds",
            definition="95th percentile of the same delay.",
        ),
    ]
    return metrics
