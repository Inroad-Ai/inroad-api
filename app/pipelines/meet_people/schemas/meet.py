"""What this service keeps and returns for a meet people run."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.outreach_evidence.badge import EvidenceBadge
from app.pipelines.meet_people.schemas.conversations import Answer, Conversation, Meeting, NotNow
from app.pipelines.meet_people.schemas.sourcing import SourcingPersonLinks, SourcingPersonSource

CheckResult = Literal["match", "partial", "unknown", "no"]


class FitCheck(BaseModel):
    """One part of a fit score: did the person's role, field, place or subject match,
    the words that show it, and the points it gave."""

    criterion: Literal["role", "field", "place", "subject"]
    result: CheckResult
    evidence: str
    points: int


class CommonGround(BaseModel):
    """Something the user and the person both have, each side in its own words."""

    kind: Literal["same_problem", "same_place", "same_school", "same_work", "you_can_help"]
    yours: str
    theirs: str
    text: str


class OpenToTalk(BaseModel):
    """A page's exact words saying the person is happy to be contacted."""

    quote: str
    source_url: str


class Candidate(BaseModel):
    """A person while the run works on them: sourcing's answer, then the fit
    and the email this service adds."""

    name: str
    title: str | None = None
    org: str | None = None
    org_domain: str | None = None
    place: str | None = None
    links: SourcingPersonLinks = Field(default_factory=SourcingPersonLinks)
    sources: list[SourcingPersonSource] = Field(default_factory=list)
    found_by: list[str] = Field(default_factory=list)
    context: str | None = None
    email: str | None = None
    email_status: str | None = None
    email_provider: str | None = None
    email_checked_at: datetime | None = None
    fit: int | None = None
    why: str | None = None
    fit_breakdown: list[FitCheck] = Field(default_factory=list)
    common_ground: list[CommonGround] = Field(default_factory=list)
    open_to_talk: OpenToTalk | None = None
    rank: int | None = None


class NearMiss(BaseModel):
    """Someone a search dropped narrowly, and why."""

    reason: str
    person: Candidate


class JustMissed(BaseModel):
    id: UUID
    name: str
    title: str | None = None
    org: str | None = None
    reason: str
    source_url: str | None = None


class MeetCounts(BaseModel):
    searched: int = 0
    pages_read: int = 0
    candidates: int = 0
    kept: int = 0
    removed: dict[str, int] = Field(default_factory=dict)
    olostep_credits: int = 0
    llm_calls: int = 0
    team_pages_empty: int = 0
    team_pages_failed: int = 0
    rounds: int = 1


class MeetSource(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    kind: str
    url: str
    quote: str
    seen_at: datetime | None = None


class MeetPerson(BaseModel):
    id: UUID
    name: str
    title: str | None = None
    org: str | None = None
    org_domain: str | None = None
    place: str | None = None
    # What the organization does. Null when their pages do not show it.
    industry: str | None = None
    # When the industry and a missing place were read, moments after a search. Null before.
    described_at: datetime | None = None
    links: dict[str, str | None] = Field(default_factory=dict)
    found_by: list[str] = Field(default_factory=list)
    fit: int | None = None
    why: str | None = None
    fit_breakdown: list[FitCheck] = Field(default_factory=list)
    email: str | None = None
    email_status: str | None = None
    email_provider: str | None = None
    # The last time an email was looked up, found or not.
    email_checked_at: datetime | None = None
    stage: str
    outcome: str | None = None
    # First found by the newest search of this goal.
    is_new: bool = False
    sources: list[MeetSource] = Field(default_factory=list)
    evidence: EvidenceBadge | None = None
    common_ground: list[CommonGround] = Field(default_factory=list)
    # None means not known, never "no".
    open_to_talk: OpenToTalk | None = None
    contact_url: str | None = None
    has_draft: bool = False
    # Order after the user's weights, 0 to 100.
    rank: int | None = None
    meeting: Meeting | None = None
    conversation: Conversation = "none"
    # Null when no date was stored.
    found_at: datetime | None = None
    contacted_at: datetime | None = None
    answered_at: datetime | None = None
    answer: Answer | None = None
    not_now: NotNow | None = None


class MeetProgressStep(BaseModel):
    """One step of the search as sourcing reports it: names and counts only."""

    stage: str
    state: str
    label: str
    detail: str | None = None
    # Searches answered and pages read so far, over every round.
    counts: dict[str, int] = Field(default_factory=dict)


class StopSearchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # False removes what this search added. Earlier people are never touched.
    keep: bool


class MeetPreviewPerson(BaseModel):
    """Someone a running search has found, before scoring and the email
    lookup. Shown while the run goes on; the saved list replaces it."""

    name: str
    title: str | None = None
    org: str | None = None
    place: str | None = None
    source_url: str | None = None
    # A first score from code alone. The full check can change it or drop them.
    fit: int | None = None
    # One thing the user and this person share, when code can prove it.
    shared: str | None = None
    # False means not known, never "no".
    open_to_talk: bool = False
    # The full check is done and they stay. While others are still checked, `fit` can
    # only drop to 79, when their one reason turns out to be given to everybody.
    checked: bool = False


class MeetRunIntent(BaseModel):
    """The words the run searched with, its own copy of the goal's."""

    who: str
    where: list[str] = Field(default_factory=list)


class RefineOption(BaseModel):
    """One way to refine the goal, as the words the next search would use."""

    label: str
    who: str
    where: list[str] = Field(default_factory=list)


class MeetPeopleRun(BaseModel):
    run_id: UUID
    status: str
    # The step running now, or the last one that ran.
    step: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    counts: MeetCounts = Field(default_factory=MeetCounts)
    people: list[MeetPerson] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    needs_detail: bool = False
    widen_prompts: list[str] = Field(default_factory=list)
    refine_options: list[RefineOption] = Field(default_factory=list)
    error: str | None = None
    error_code: str | None = None
    progress: list[MeetProgressStep] = Field(default_factory=list)
    # Only while the run is going: who it has found so far.
    preview: list[MeetPreviewPerson] = Field(default_factory=list)
    intent: MeetRunIntent | None = None
    # Finished, and everyone it found was already in the goal.
    # Set when the person asked this run to stop.
    stop: Literal["keep", "discard"] | None = None
    no_new_people: bool = False


class MeetSearchGroup(BaseModel):
    """People from searches with the same words on the same day."""

    run_ids: list[UUID] = Field(default_factory=list)
    intent: MeetRunIntent | None = None
    started_at: datetime | None = None
    people: list[MeetPerson] = Field(default_factory=list)


class MeetGoalPeople(BaseModel):
    """Every person a goal's searches found: the newest search first, then
    earlier ones. People the user already acts on are always in in_progress."""

    current: MeetSearchGroup | None = None
    earlier: list[MeetSearchGroup] = Field(default_factory=list)
    in_progress: list[MeetPerson] = Field(default_factory=list)
    total: int = 0
