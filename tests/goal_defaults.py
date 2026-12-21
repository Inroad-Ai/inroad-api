"""Tests that build goal-scoped rows without naming a goal get the user's job
search, created on first use. Isolation tests pass goal_id explicitly."""

from sqlalchemy import event, text

from app.models.company import Company
from app.models.match_rating import MatchRating
from app.models.notification import Notification
from app.models.outreach_draft import OutreachDraft
from app.models.person import Person
from app.models.person_outcome import PersonOutcome
from app.models.research_run import ResearchRun
from app.models.today_item_state import TodayItemState

_FIND = text(
    "select id from goals where user_id = :user_id and journey = 'job_seeker' "
    "order by created_at limit 1"
)
_CREATE = text(
    "insert into goals (user_id, journey, title, intent, intent_version, status) "
    "values (:user_id, 'job_seeker', 'Job search', '{}'::jsonb, 1, 'active') returning id"
)


def _fill_goal(mapper, connection, target) -> None:
    if target.goal_id is not None:
        return
    params = {"user_id": target.user_id}
    goal_id = connection.execute(_FIND, params).scalar()
    if goal_id is None:
        goal_id = connection.execute(_CREATE, params).scalar()
    target.goal_id = goal_id


for model in (
    Company,
    Person,
    OutreachDraft,
    PersonOutcome,
    MatchRating,
    TodayItemState,
    Notification,
    ResearchRun,
):
    event.listen(model, "before_insert", _fill_goal)
