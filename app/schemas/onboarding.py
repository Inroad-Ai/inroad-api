from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal, get_args

from pydantic import BaseModel, Field, StringConstraints, field_validator

from app.goals.schemas import GoalOut
from app.schemas.pipeline import PipelineRunOut
from app.schemas.profile import (
    ProfileOut,
    ProfileUpsert,
    RegionOption,
    WorkPreferenceOption,
)
from app.schemas.resume import (
    CertificateEntry,
    EducationEntry,
    LanguageEntry,
    ProjectEntry,
    WorkHistoryEntry,
)

JourneyKey = Literal["job_seeker", "founder", "explore", "meet_people", "general"]
RowKey = Literal[
    "company", "role", "location", "linkedin", "github", "website", "youtube", "x", "threads"
]
RowSource = Literal["public", "connected", "told", "unknown"]
LookupStatus = Literal["pending", "found", "thin", "nothing", "failed"]
# How a fact is known: the person said it, they confirmed it or pointed us at it, one
# strict source read it, or it is only a guess.
Basis = Literal["told", "verified", "likely", "guess"]

ROW_KEYS: tuple[str, ...] = get_args(RowKey)


class FoundRow(BaseModel):
    """One fact the lookup read. A row without a source URL never exists."""

    key: str
    value: str
    source: Literal["public", "connected"]
    source_name: str
    source_url: str
    read_at: datetime


class DraftRow(BaseModel):
    key: RowKey
    value: str | None
    source: RowSource
    source_name: str | None = None
    source_url: str | None = None
    read_at: datetime | None = None
    basis: Basis = "guess"


class DraftRowIn(BaseModel):
    key: RowKey
    value: str | None = Field(default=None, max_length=500)

    @field_validator("value")
    @classmethod
    def _clean(cls, value: str | None) -> str | None:
        cleaned = (value or "").strip()
        return cleaned or None


class UnderstandFields(BaseModel):
    """What the profile and the match are filled from once the person confirms."""

    target_roles: list[str]
    work_preference: list[WorkPreferenceOption]
    regions: list[RegionOption]
    location: str | None
    years_experience: int | None
    skills: list[str]


class ConfirmedAnswers(BaseModel):
    """What the person confirmed at step 3, kept so a return lands back where
    they left off. `intent` is the journey's own details."""

    fields: UnderstandFields
    intent: dict[str, Any] = Field(default_factory=dict)


class DraftResume(BaseModel):
    """What a resume parse found, held in the draft until the profile is saved."""

    skills: list[str] = Field(default_factory=list, max_length=100)
    work_history: list[WorkHistoryEntry] = Field(default_factory=list, max_length=30)
    education: list[EducationEntry] = Field(default_factory=list, max_length=10)
    projects: list[ProjectEntry] = Field(default_factory=list, max_length=20)
    certificates: list[CertificateEntry] = Field(default_factory=list, max_length=30)
    languages: list[LanguageEntry] = Field(default_factory=list, max_length=20)

    def is_empty(self) -> bool:
        return not any(
            (
                self.skills,
                self.work_history,
                self.education,
                self.projects,
                self.certificates,
                self.languages,
            )
        )


class IntakeSlotOut(BaseModel):
    value: str
    basis: Basis


class IntakeFactOut(BaseModel):
    label: str
    value: str
    basis: Basis


class IntakeCardOut(BaseModel):
    """What the intake conversation knows so far. The person's quotes stay on the server."""

    slots: dict[str, IntakeSlotOut] = Field(default_factory=dict)
    facts: list[IntakeFactOut] = Field(default_factory=list)


class IntakeQuestionOut(BaseModel):
    asks: str
    text: str
    choices: list[str] = Field(default_factory=list)


class IntakeOptionOut(BaseModel):
    journey: JourneyKey
    label: str
    reason: str


class IntakeDetailsOut(BaseModel):
    who: str | None = None
    where: str | None = None
    industry: str | None = None
    roles: list[str] | None = None


class IntakeResultOut(BaseModel):
    """How a finished conversation ended."""

    outcome: Literal["confident", "assumed", "options"]
    journey: JourneyKey | None = None
    label: str = ""
    reason: str = ""
    details: IntakeDetailsOut = Field(default_factory=IntakeDetailsOut)
    options: list[IntakeOptionOut] = Field(default_factory=list)


class LookupSource(BaseModel):
    """One place the signup lookup reads, and how far it got."""

    key: Literal["google", "company_site", "github", "gravatar", "personal_site"]
    state: Literal["waiting", "reading", "found", "nothing"]
    # Row keys this source returned.
    keys: list[str] = Field(default_factory=list)


class OnboardingDraftOut(BaseModel):
    lookup_status: LookupStatus
    name: str | None
    rows: list[DraftRow]
    step: int
    about: str
    goal: str
    journey: JourneyKey | None
    confirmed: ConfirmedAnswers | None = None
    # A resume read during setup, kept until the profile is saved.
    resume: DraftResume | None = None
    # The intake conversation, so a refresh picks it up where it stopped.
    intake: IntakeCardOut | None = None
    intake_question: IntakeQuestionOut | None = None
    intake_result: IntakeResultOut | None = None
    intake_questions: int = 0
    # What the person wrote, in order, shown back only to them.
    intake_answers: list[str] = Field(default_factory=list)
    # Where the signup lookup reads, in order, so step 1 can show each one arrive.
    sources: list[LookupSource] = Field(default_factory=list)


class IntakeTurnIn(BaseModel):
    answer: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1200)]
    question: str = Field(default="", max_length=300)
    # The person rewrote what they said: drop the stored talk and read this afresh.
    restart: bool = False


class IntakeTurnOut(BaseModel):
    """One turn. `fallback` true means: ask the two fixed questions instead."""

    fallback: bool = False
    done: bool = False
    question: IntakeQuestionOut | None = None
    outcome: Literal["confident", "assumed", "options"] | None = None
    journey: JourneyKey | None = None
    label: str = ""
    reason: str = ""
    details: IntakeDetailsOut = Field(default_factory=IntakeDetailsOut)
    options: list[IntakeOptionOut] = Field(default_factory=list)
    card: IntakeCardOut | None = None
    questions: int = 0


class OnboardingDraftIn(BaseModel):
    step: int = Field(ge=0, le=10)
    name: str | None = Field(default=None, max_length=200)
    rows: list[DraftRowIn] = Field(default_factory=list, max_length=len(ROW_KEYS))
    about: str = Field(default="", max_length=4000)
    goal: str = Field(default="", max_length=2000)
    journey: JourneyKey | None = None
    confirmed: ConfirmedAnswers | None = None
    # Omitted or null keeps the stored resume; all lists empty removes it.
    resume: DraftResume | None = None


class UnderstandIn(BaseModel):
    about: str = Field(min_length=1, max_length=4000)
    goal: str = Field(default="", max_length=2000)


class UnderstandRow(BaseModel):
    label: str
    value: str
    source: Literal["told", "inferred"]


class UnderstandConfirm(BaseModel):
    label: str
    question: str
    value: str


class UnderstandOut(BaseModel):
    about: list[UnderstandRow]
    goal: list[UnderstandRow]
    confirm: UnderstandConfirm | None
    meaning: str
    suggested_journey: JourneyKey
    fields: UnderstandFields


class LinkReadIn(BaseModel):
    url: str = Field(min_length=3, max_length=300)


class SuggestIn(BaseModel):
    """The question being answered and what the person has typed so far."""

    field: Literal["about", "goal", "who", "why", "job_titles", "industry", "buyers", "product"]
    about: str = Field(default="", max_length=500)
    goal: str = Field(default="", max_length=500)
    who: str = Field(default="", max_length=200)
    product: str = Field(default="", max_length=300)


class Suggestion(BaseModel):
    text: str
    reason: str | None = None


class SuggestOut(BaseModel):
    """At most 4. Empty when the model is off, slow or failing: the screen has its own."""

    items: list[Suggestion]


class LinkReadOut(BaseModel):
    """What a pasted link said, to merge into rows the person has not filled."""

    rows: list[DraftRow]
    name: str | None = None
    about: str | None = None
    # A resume the page links to, read the same way as an uploaded one.
    resume: DraftResume | None = None


class OnboardingCompleteIn(BaseModel):
    """Everything onboarding finishes with, in one call."""

    journey: JourneyKey
    profile: ProfileUpsert
    # The person's goal sentence; it titles the goal.
    title: str = Field(default="", max_length=120)
    # The journey's own details (industry, who to meet), checked against the
    # journey before anything is saved.
    intent: dict[str, Any] = Field(default_factory=dict)


class OnboardingCompleteOut(BaseModel):
    profile: ProfileOut
    goal: GoalOut
    # None when the journey has no search yet, or the queue was down.
    run: PipelineRunOut | None = None
