"""Meet people report service: totals, weekly rollup, reasons that drive
answers, response times, who is left out, and the action cards. Builds
Person rows directly so the test stays inside the service it exercises."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from app.models.person import Person
from app.models.person_outcome import PersonOutcome
from app.models.user_settings import UserSettings
from app.services import meet_report
from tests.helpers import make_user
from tests.meet_people.fakes import meet_goal

pytestmark = pytest.mark.asyncio


def _person(
    user_id: uuid.UUID,
    goal_id: uuid.UUID,
    *,
    name: str,
    contacted_at: datetime | None = None,
    replied_at: datetime | None = None,
    common_ground: list[dict] | None = None,
    stage: str = "found",
    outcome: str | None = None,
    created_at: datetime | None = None,
) -> Person:
    return Person(
        user_id=user_id,
        goal_id=goal_id,
        name=name,
        role_category="other",
        stage=stage,
        dedup_key=uuid.uuid4().hex[:16],
        contacted_at=contacted_at,
        replied_at=replied_at,
        common_ground=common_ground,
        outcome=outcome,
        created_at=created_at or datetime.now(UTC),
    )


async def test_empty_goal_reads_as_zero_but_has_a_weekly_frame_and_a_headline(db_session):
    user_id = await make_user(db_session, "report-empty@example.com")
    goal = await meet_goal(db_session, user_id)
    goal_id = goal.id

    result = await meet_report.report(db_session, user_id=user_id, goal_id=goal_id)

    assert result.totals.sent == 0 and result.totals.answered == 0
    assert "Nobody has been written to yet" in result.totals.sub
    # The chart still shows 12 weeks so the axis never jumps.
    assert len(result.weekly) == 12
    assert all(week.sent == 0 and week.answered == 0 for week in result.weekly)
    assert result.reasons_working == []
    assert result.response_times == []
    assert result.left_out == []
    assert result.actions == []


async def test_totals_count_sent_and_answered_in_the_window(db_session):
    user_id = await make_user(db_session, "report-totals@example.com")
    goal = await meet_goal(db_session, user_id)
    goal_id = goal.id
    now = datetime.now(UTC)
    db_session.add_all([
        _person(user_id, goal_id, name="Alice", contacted_at=now - timedelta(days=10),
                replied_at=now - timedelta(days=8)),
        _person(user_id, goal_id, name="Bob", contacted_at=now - timedelta(days=5)),
        _person(user_id, goal_id, name="Cara"),  # found but never written to
    ])  # fmt: skip
    await db_session.flush()

    result = await meet_report.report(db_session, user_id=user_id, goal_id=goal_id)

    assert result.totals.sent == 2 and result.totals.answered == 1


async def test_a_common_ground_kind_scores_sent_and_answered(db_session):
    user_id = await make_user(db_session, "report-reasons@example.com")
    goal = await meet_goal(db_session, user_id)
    goal_id = goal.id
    now = datetime.now(UTC)
    help_ground = [{"kind": "you_can_help", "yours": "x", "theirs": "y", "text": "t"}]
    place_ground = [{"kind": "same_place", "yours": "Berlin", "theirs": "Berlin", "text": "t"}]
    db_session.add_all([
        _person(user_id, goal_id, name="A", contacted_at=now - timedelta(days=10),
                replied_at=now - timedelta(days=9), common_ground=help_ground),
        _person(user_id, goal_id, name="B", contacted_at=now - timedelta(days=8),
                common_ground=help_ground),
        _person(user_id, goal_id, name="C", contacted_at=now - timedelta(days=6),
                common_ground=place_ground),
    ])  # fmt: skip
    await db_session.flush()

    result = await meet_report.report(db_session, user_id=user_id, goal_id=goal_id)

    by_kind = {r.kind: r for r in result.reasons_working}
    assert by_kind["you_can_help"].sent == 2 and by_kind["you_can_help"].answered == 1
    assert by_kind["same_place"].sent == 1 and by_kind["same_place"].answered == 0
    assert by_kind["you_can_help"].label == "You can help them"


async def test_response_times_are_days_rounded_shortest_first(db_session):
    user_id = await make_user(db_session, "report-rt@example.com")
    goal = await meet_goal(db_session, user_id)
    goal_id = goal.id
    now = datetime.now(UTC)
    db_session.add_all([
        _person(user_id, goal_id, name="Slow",
                contacted_at=now - timedelta(days=12), replied_at=now - timedelta(days=4)),
        _person(user_id, goal_id, name="Fast",
                contacted_at=now - timedelta(days=5), replied_at=now - timedelta(days=4)),
    ])  # fmt: skip
    await db_session.flush()

    result = await meet_report.report(db_session, user_id=user_id, goal_id=goal_id)

    assert [r.person_name for r in result.response_times] == ["Fast", "Slow"]
    assert result.response_times[0].days == 1 and result.response_times[1].days == 8


async def test_left_out_counts_dismissed_people_and_each_outcome(db_session):
    user_id = await make_user(db_session, "report-left@example.com")
    goal = await meet_goal(db_session, user_id)
    goal_id = goal.id
    now = datetime.now(UTC)
    d1 = _person(user_id, goal_id, name="D1", stage="closed")
    d2 = _person(user_id, goal_id, name="D2", stage="closed")
    live = _person(user_id, goal_id, name="Live", contacted_at=now - timedelta(days=3))
    db_session.add_all([d1, d2, live])
    await db_session.flush()
    db_session.add_all([
        PersonOutcome(person_id=live.id, user_id=user_id, goal_id=goal_id,
                      outcome="bounced", created_at=now - timedelta(days=2)),
        PersonOutcome(person_id=live.id, user_id=user_id, goal_id=goal_id,
                      outcome="no_reply", created_at=now - timedelta(days=1)),
    ])  # fmt: skip
    await db_session.flush()

    result = await meet_report.report(db_session, user_id=user_id, goal_id=goal_id)

    by_reason = {r.reason: r for r in result.left_out}
    assert by_reason["dismissed"].count == 2
    assert by_reason["bounced"].count == 1 and by_reason["no_reply"].count == 1
    # Biggest comes first.
    assert result.left_out[0].reason == "dismissed"


HELP = [{"kind": "you_can_help", "yours": "x", "theirs": "y", "text": "t"}]
PLACE = [{"kind": "same_place", "yours": "Berlin", "theirs": "Berlin", "text": "t"}]


def _last(weekday: int, *, hour: int = 12) -> datetime:
    """That weekday at least a week ago, in UTC."""
    day = datetime.now(UTC).replace(hour=hour, minute=30, second=0, microsecond=0)
    return day - timedelta(days=(day.weekday() - weekday) % 7 + 7)


def _wrote(user_id, goal_id, when: datetime, *, sent: int, answered: int, ground=None):
    return [
        _person(user_id, goal_id, name=f"P{i}", contacted_at=when, common_ground=ground,
                replied_at=when + timedelta(days=1) if i < answered else None)
        for i in range(sent)
    ]  # fmt: skip


async def _actions(db_session, user_id, goal_id) -> dict:
    await db_session.flush()
    result = await meet_report.report(db_session, user_id=user_id, goal_id=goal_id)
    return {a.kind: a for a in result.actions}


async def test_a_day_that_gets_more_answers_is_named_with_its_counts(db_session):
    user_id = await make_user(db_session, "report-day@example.com")
    goal_id = (await meet_goal(db_session, user_id)).id
    db_session.add_all(_wrote(user_id, goal_id, _last(3), sent=4, answered=3))
    db_session.add_all(_wrote(user_id, goal_id, _last(0), sent=5, answered=1))

    action = (await _actions(db_session, user_id, goal_id))["send_day"]

    assert action.day == "thursday" and action.button_text == "Send on Thursdays"
    assert action.detail == (
        "3 of 4 people you wrote to on a Thursday answered. On other days it was 1 of 5."
    )


@pytest.mark.parametrize(
    ("tuesday", "monday"),
    [
        ((3, 3), (0, 0)),  # every message went out on one day, so nothing to compare
        ((3, 3), (2, 0)),  # too few on other days
        ((2, 2), (5, 0)),  # too few on the day
        ((4, 1), (4, 0)),  # one answer is not a pattern
        ((4, 2), (4, 2)),  # no day does better
    ],
)
async def test_no_day_is_named_when_the_answers_do_not_show_one(db_session, tuesday, monday):
    user_id = await make_user(db_session, "report-no-day@example.com")
    goal_id = (await meet_goal(db_session, user_id)).id
    for weekday, (sent, answered) in ((1, tuesday), (0, monday)):
        db_session.add_all(_wrote(user_id, goal_id, _last(weekday), sent=sent, answered=answered))

    assert "send_day" not in await _actions(db_session, user_id, goal_id)


async def test_the_day_is_the_one_it_was_for_the_user(db_session, monkeypatch):
    # Not every machine has a time zone list, so the test brings its own.
    zones = {"Asia/Tokyo": timezone(timedelta(hours=9))}
    monkeypatch.setattr(meet_report, "ZoneInfo", zones.__getitem__)
    user_id = await make_user(db_session, "report-zone@example.com")
    goal_id = (await meet_goal(db_session, user_id)).id
    db_session.add(UserSettings(user_id=user_id, timezone="Asia/Tokyo"))
    # Monday 20:30 in UTC is already Tuesday in Tokyo.
    db_session.add_all(_wrote(user_id, goal_id, _last(0, hour=20), sent=3, answered=3))
    db_session.add_all(_wrote(user_id, goal_id, _last(3), sent=3, answered=0))

    assert (await _actions(db_session, user_id, goal_id))["send_day"].day == "tuesday"


async def test_offer_help_shows_only_when_help_gets_the_most_answers(db_session):
    user_id = await make_user(db_session, "report-help@example.com")
    goal_id = (await meet_goal(db_session, user_id)).id
    when = _last(2)
    db_session.add_all(_wrote(user_id, goal_id, when, sent=4, answered=3, ground=HELP))
    db_session.add_all(_wrote(user_id, goal_id, when, sent=5, answered=1, ground=PLACE))
    # Two out of two is too few to call it the best reason.
    school = [{"kind": "same_school", "yours": "x", "theirs": "x", "text": "t"}]
    db_session.add_all(_wrote(user_id, goal_id, when, sent=2, answered=2, ground=school))

    action = (await _actions(db_session, user_id, goal_id))["offer_help"]
    assert action.detail == "3 of 4 people you can help answered."

    db_session.add_all(_wrote(user_id, goal_id, when, sent=20, answered=20, ground=PLACE))
    assert "offer_help" not in await _actions(db_session, user_id, goal_id)
    result = await meet_report.report(db_session, user_id=user_id, goal_id=goal_id)
    assert result.totals.sub == "People answer most when you live in the same city."


async def test_people_brought_back_are_no_longer_counted_as_left_out(db_session):
    user_id = await make_user(db_session, "report-back@example.com")
    goal_id = (await meet_goal(db_session, user_id)).id
    people = [_person(user_id, goal_id, name=f"Out {i}", outcome="wrong_person") for i in range(5)]
    db_session.add_all(people)
    await db_session.flush()
    # Leaving someone out also writes to the log, which must not count them twice.
    db_session.add_all([
        PersonOutcome(person_id=p.id, user_id=user_id, goal_id=goal_id, outcome="wrong_person")
        for p in people
    ])  # fmt: skip

    action = (await _actions(db_session, user_id, goal_id))["review_dismissed"]
    assert action.detail.startswith("You left out 5 people")
    result = await meet_report.report(db_session, user_id=user_id, goal_id=goal_id)
    assert [(r.reason, r.count) for r in result.left_out] == [("dismissed", 5)]

    people[0].outcome = None
    assert "review_dismissed" not in await _actions(db_session, user_id, goal_id)
    result = await meet_report.report(db_session, user_id=user_id, goal_id=goal_id)
    assert [(r.reason, r.count) for r in result.left_out] == [("dismissed", 4)]


async def test_the_report_leaves_out_people_that_belong_to_another_user(db_session):
    user_a = await make_user(db_session, "report-a@example.com")
    user_b = await make_user(db_session, "report-b@example.com")
    goal_a = (await meet_goal(db_session, user_a)).id
    goal_b = (await meet_goal(db_session, user_b)).id
    now = datetime.now(UTC)
    db_session.add_all([
        _person(user_a, goal_a, name="Mine", contacted_at=now - timedelta(days=3)),
        _person(user_b, goal_b, name="OtherUser", contacted_at=now - timedelta(days=3)),
    ])  # fmt: skip
    await db_session.flush()

    result = await meet_report.report(db_session, user_id=user_a, goal_id=goal_a)

    assert result.totals.sent == 1


def test_weekly_frame_lines_up_on_mondays():
    rows = meet_report._weekly_buckets(sent_dates=[date.today()], answered_dates=[], weeks_back=3)
    assert len(rows) == 3
    assert all(row.week_start.weekday() == 0 for row in rows)
    # Today lands in the current week, the last row of the frame.
    assert rows[-1].sent == 1 and rows[-1].answered == 0
