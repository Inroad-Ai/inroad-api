"""The schemas of a meeting, for the journeys that share it. They are defined once,
by meet people: a second class of the same name would rename it in the API's
schema."""

from app.pipelines.meet_people.schemas.conversations import (
    MAX_CHECKLIST,
    MAX_REMEMBER,
    ChecklistItem,
    Meeting,
    MeetingIn,
    OutcomeIn,
    Prep,
    PrepIn,
    PrepLine,
    PrepQuestion,
    Promise,
    Remember,
    Summary,
    SummaryIn,
    SummaryPromise,
)

__all__ = [
    "MAX_CHECKLIST",
    "MAX_REMEMBER",
    "ChecklistItem",
    "Meeting",
    "MeetingIn",
    "OutcomeIn",
    "Prep",
    "PrepIn",
    "PrepLine",
    "PrepQuestion",
    "Promise",
    "Remember",
    "Summary",
    "SummaryIn",
    "SummaryPromise",
]
