"""Request and response shapes for /internal/v1 (inroad-agents' tools) and
/api/ask (Ask Introlee)."""

from __future__ import annotations

from typing import Annotated, Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator, model_validator
from pydantic_core import PydanticCustomError

from app.admin_agent_observability.identity import UserIdentity
from app.schemas.profile import (
    RegionOption,
    ShiftOption,
    WorkPreferenceOption,
    anywhere_stands_alone,
    known_places,
)
from app.schemas.resume import ProjectEntry, WorkHistoryEntry
from app.services import career_fields
from app.utils.countries import country_code


class GoalBrief(BaseModel):
    id: UUID
    journey: str
    title: str
    intent: dict[str, Any]
    intent_version: int
    status: str
    priority: int

    @computed_field  # type: ignore[prop-decorator]
    @property
    def country(self) -> str | None:
        """ISO code of the place this goal searches from, read here so agents
        never parse "Lahore, Pakistan" or "Dubai" themselves."""
        return country_code(self.intent.get("location"))


class ProfileBrief(BaseModel):
    """The minimum an agent needs: never resume text, history, name, contact
    details or licences. `filled` names what is on the profile without saying what
    it says, so Ask knows what is missing."""

    headline: str | None = None
    company: str | None = None
    filled: list[str] = Field(default_factory=list)

    target_roles: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    location: str | None = None
    work_preference: list[str] = Field(default_factory=list)
    regions: list[str] = Field(default_factory=list)
    excluded_places: list[str] = Field(default_factory=list)
    # match_fit.experience_years: a number, never the work history it comes from.
    experience_years: float | None = None
    # The career field key (nursing, civil_engineering...), picked or read from titles.
    career_field: str | None = None
    field_label: str | None = None
    specialties: list[str] = Field(default_factory=list)
    shifts: list[str] = Field(default_factory=list)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def country(self) -> str | None:
        return country_code(self.location)


class ReadinessBrief(BaseModel):
    """How complete the profile is for a job search, and what to ask next."""

    score: int
    level: str
    asks: list[str] = Field(default_factory=list, max_length=3)


def _link(value: str) -> str:
    """A web address with its scheme, or "" to clear the field."""
    text = value.strip()
    if not text:
        return ""
    if "://" not in text:
        text = f"https://{text}"
    parts = urlsplit(text)
    if parts.scheme not in {"http", "https"} or "." not in (parts.hostname or ""):
        raise PydanticCustomError("bad_link", "give a full web address")
    return text


def _check_entry(entry: BaseModel, *, needs: tuple[str, ...]) -> None:
    values = entry.model_dump()
    if not any((values.get(name) or "").strip() for name in needs):
        raise PydanticCustomError("entry_unnamed", "each entry needs a name")
    if any(len(value or "") > 2000 for value in values.values()):
        raise PydanticCustomError("entry_too_long", "an entry is too long")


class ProfileLookIn(BaseModel):
    """A page the person asked Ask to read; none looks up what is public about them."""

    url: str | None = Field(default=None, min_length=3, max_length=300)


class ProfileDetailsIn(BaseModel):
    """Profile details a person confirmed in chat, each only when it changes.
    An empty string clears a field."""

    first_name: str | None = Field(default=None, min_length=1, max_length=200)
    last_name: str | None = Field(default=None, min_length=1, max_length=200)
    headline: str | None = Field(default=None, max_length=200)
    company: str | None = Field(default=None, max_length=200)
    location: str | None = Field(default=None, max_length=200)
    phone: str | None = Field(default=None, max_length=50)
    linkedin_url: str | None = Field(default=None, max_length=500)
    github_url: str | None = Field(default=None, max_length=500)
    website_url: str | None = Field(default=None, max_length=500)
    x_url: str | None = Field(default=None, max_length=500)
    summary: str | None = Field(default=None, max_length=5000)
    add_skills: list[Annotated[str, Field(min_length=1, max_length=60)]] | None = Field(
        default=None, max_length=30
    )
    remove_skills: list[Annotated[str, Field(min_length=1, max_length=60)]] | None = Field(
        default=None, max_length=30
    )
    add_projects: list[ProjectEntry] | None = Field(default=None, max_length=10)
    remove_projects: list[Annotated[str, Field(min_length=1, max_length=200)]] | None = Field(
        default=None, max_length=10
    )
    add_experience: list[WorkHistoryEntry] | None = Field(default=None, max_length=10)
    remove_experience: list[Annotated[str, Field(min_length=1, max_length=200)]] | None = Field(
        default=None, max_length=10
    )

    career_field: str | None = Field(default=None, pattern=r"^[a-z_]+$", max_length=40)
    specialties: list[Annotated[str, Field(min_length=1, max_length=60)]] | None = Field(
        default=None, max_length=6
    )
    shifts: list[ShiftOption] | None = Field(default=None, max_length=9)
    years: int | None = Field(default=None, ge=0, le=60)

    @field_validator("linkedin_url", "github_url", "website_url", "x_url")
    @classmethod
    def _web_address(cls, value: str | None) -> str | None:
        return None if value is None else _link(value)

    @field_validator("add_projects")
    @classmethod
    def _projects(cls, values: list[ProjectEntry] | None) -> list[ProjectEntry] | None:
        for entry in values or []:
            _check_entry(entry, needs=("name",))
            entry.url = _link(entry.url) or None if entry.url is not None else None
            entry.live_url = _link(entry.live_url) or None if entry.live_url is not None else None
        return values

    @field_validator("add_experience")
    @classmethod
    def _experience(cls, values: list[WorkHistoryEntry] | None) -> list[WorkHistoryEntry] | None:
        for entry in values or []:
            _check_entry(entry, needs=("company", "title"))
        return values

    @field_validator("career_field")
    @classmethod
    def _known_field(cls, value: str | None) -> str | None:
        if value is not None and value not in career_fields.BY_KEY:
            raise PydanticCustomError("unknown_field", "career_field is not a known field")
        return value

    @model_validator(mode="after")
    def _something_changes(self) -> ProfileDetailsIn:
        if not self.model_fields_set:
            raise PydanticCustomError("nothing_to_change", "send at least one detail")
        return self


class JobSearchRunOut(BaseModel):
    run_id: UUID


class OutreachFact(BaseModel):
    id: str
    text: str
    strength: int
    quotable: bool
    source_url: str | None = None


class OutreachRecipient(BaseModel):
    name: str
    first_name: str
    title: str | None = None
    org: str | None = None


class EarlierMessage(BaseModel):
    sequence_index: int
    subject: str | None
    body: str


class OutreachBrief(BaseModel):
    """What one message may be written from. The sender is described without
    name, email or phone. Used for that one call, never stored by agents."""

    # message: greeting and sign-off are added for the writer. founder: the
    # writer writes the email from the greeting on, and a LinkedIn message.
    format: Literal["message", "founder"]
    journey: str | None
    recipient: OutreachRecipient
    purpose_intro: str
    ask_rules: str
    facts: list[OutreachFact] = Field(default_factory=list)
    sender: str
    style: str = ""
    greeting: str | None = None
    earlier: list[EarlierMessage] = Field(default_factory=list)
    min_words: int
    max_words: int
    max_subject_chars: int


class OutreachSubmitIn(BaseModel):
    fact_id: str = Field(default="", max_length=60)
    subject: str = Field(min_length=1, max_length=200)
    message: str = Field(min_length=1, max_length=3000)
    linkedin_message: str | None = Field(default=None, max_length=1000)
    angle: str = Field(default="", max_length=500)
    # True when the person is shown a Send card: it is never scheduled by itself.
    hold: bool = False


class OutreachSubmitted(BaseModel):
    email_subject: str
    email_body: str
    linkedin_message: str
    # held (a card decides), scheduled, manual, or why automatic sending left it.
    sending: str


class AgentRunOut(BaseModel):
    run_id: UUID


class ResultItem(BaseModel):
    """One result of a goal's search, as the person's screen shows it. Never an
    email address: only whether one is held."""

    name: str
    detail: str | None = None
    url: str | None = None
    why: str | None = None
    fit: int | None = None
    stage: str | None = None
    person: str | None = None
    person_title: str | None = None
    # A saved person of the goal, to open or write to.
    person_id: UUID | None = None
    has_email: bool = False
    # Founder customers only: where their email and deal stand, and the draft's subject.
    email_status: str | None = None
    email_subject: str | None = None


class GoalResults(BaseModel):
    # none (never searched), pending, running, completed or failed.
    status: str
    run_id: UUID | None = None
    items: list[ResultItem] = Field(default_factory=list)


class SavedCompany(BaseModel):
    domain: str
    name: str | None
    stage: str | None
    goal_id: UUID | None


class UserContext(BaseModel):
    profile: ProfileBrief | None
    goals: list[GoalBrief]
    saved_companies: list[SavedCompany]
    # None when the readiness check is off or the person has no job search.
    readiness: ReadinessBrief | None = None
    # The nightly routine drafts first messages; agents' daily review then leaves them to it.
    nightly_drafts: bool = False
    # Kept apart from `profile`, which never holds a name or contact details.
    user: UserIdentity | None = None


class LLMChoiceOut(BaseModel):
    source: Literal["platform", "user"]
    provider: str | None = None
    model: str | None = None
    api_key: str | None = None


class GoalCreateIn(BaseModel):
    journey: str = Field(min_length=1, max_length=40)
    title: str = Field(min_length=1, max_length=120)
    intent: dict[str, Any] = Field(default_factory=dict)


class MatchIn(BaseModel):
    domain: str = Field(min_length=3, max_length=253)
    matched_role_title: str | None = Field(default=None, max_length=300)
    matched_role_url: str | None = Field(default=None, max_length=2000)
    fit_score: int | None = Field(default=None, ge=0, le=100)
    fit_reasons: list[str] = Field(default_factory=list, max_length=10)
    match_source: str = Field(default="agents", max_length=40)

    @field_validator("matched_role_url")
    @classmethod
    def _http_only(cls, value: str | None) -> str | None:
        # Shown as a link in the web app: anything but http(s) could run script.
        if value is not None and not value.lower().startswith(("http://", "https://")):
            raise PydanticCustomError("url_scheme", "matched_role_url must be an http(s) URL")
        return value


class MatchesIn(BaseModel):
    run_id: UUID | None = None
    matches: list[MatchIn] = Field(max_length=50)


class SavedIds(BaseModel):
    company_ids: list[UUID]


class DraftsIn(BaseModel):
    # Each draft is a model call on the user's or the platform's key: a few a day,
    # or one per company of a project the person asked for.
    limit: int = Field(default=3, ge=1, le=20)
    domains: list[str] | None = Field(default=None, max_length=20)

    @model_validator(mode="after")
    def _few_without_a_project(self) -> DraftsIn:
        if self.domains is None and self.limit > 5:
            raise PydanticCustomError(
                "drafts_limit", "limit is at most 5 without a list of companies"
            )
        return self


class CompanyStatus(BaseModel):
    domain: str
    researched: bool
    has_contact: bool
    # none (never asked), queued, done or failed: a project waits only on queued.
    research: str = "none"


class PeopleIn(BaseModel):
    domains: list[str] = Field(min_length=1, max_length=20)


class ResearchQueued(BaseModel):
    queued: list[str]


class PeopleOutcome(BaseModel):
    domain: str
    # had_contact, found, no_one, no_key (Hunter not connected), cap_reached,
    # not_researched or failed: what the project tells the person.
    outcome: str


class PeopleOutcomes(BaseModel):
    items: list[PeopleOutcome]


class CompanyStatusList(BaseModel):
    items: list[CompanyStatus]


class DraftStarted(BaseModel):
    domain: str
    kind: Literal["reach_out", "follow_up"]
    sequence_index: int


class DraftsStarted(BaseModel):
    started: list[DraftStarted]


class RunFinishIn(BaseModel):
    user_id: UUID
    status: Literal["completed", "failed"]
    error_code: str | None = Field(default=None, max_length=60)


class GoalUpdateIn(BaseModel):
    """A change to a goal that already exists: its title, for a job search the
    roles it looks for, and whether it is worked on (paused, active, finished)."""

    title: str | None = Field(default=None, min_length=1, max_length=120)
    status: Literal["active", "paused", "finished"] | None = None
    target_roles: list[Annotated[str, Field(min_length=1, max_length=100)]] | None = Field(
        default=None, min_length=1, max_length=6
    )

    @model_validator(mode="after")
    def _something_changes(self) -> GoalUpdateIn:
        if self.title is None and self.target_roles is None and self.status is None:
            raise ValueError("send a title, target_roles or a status")
        return self


class SearchPreferencesIn(BaseModel):
    """The saved search preferences, each field only when it changes."""

    work_preference: list[WorkPreferenceOption] | None = Field(default=None, max_length=4)
    regions: list[RegionOption] | None = Field(default=None, max_length=9)
    excluded_places: list[str] | None = Field(default=None, max_length=60)
    location: str | None = Field(default=None, max_length=200)

    @field_validator("regions")
    @classmethod
    def _anywhere(cls, values: list[RegionOption] | None) -> list[RegionOption] | None:
        return None if values is None else anywhere_stands_alone(values)

    @field_validator("excluded_places")
    @classmethod
    def _places(cls, values: list[str] | None) -> list[str] | None:
        return known_places(values)

    @model_validator(mode="after")
    def _something_changes(self) -> SearchPreferencesIn:
        if not self.model_fields_set:
            raise ValueError("send at least one preference")
        return self


class SearchPreferencesOut(BaseModel):
    work_preference: list[str]
    regions: list[str]
    excluded_places: list[str]
    location: str | None


class GoalOrderIn(BaseModel):
    goal_ids: list[UUID] = Field(min_length=1, max_length=20)


class AskMessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    goal_id: UUID | None = None
    # The company or person whose page is open, so "move this" means it.
    viewing_id: UUID | None = None
    # Files attached with POST /api/ask/files.
    file_ids: list[UUID] = Field(default_factory=list, max_length=5)


AskFileKind = Literal["document", "sheet", "image"]


class AskFileOut(BaseModel):
    id: UUID
    name: str
    kind: AskFileKind
    # What was left out of a long or unusual file, for the person.
    note: str = ""


class AskSheet(BaseModel):
    name: str
    columns: list[str]
    rows: list[list[str | int | float | None]]


class AskFile(AskFileOut):
    """What was read from an attached file, as agents gets it."""

    text: str = ""
    sheets: list[AskSheet] = Field(default_factory=list)


class AskResumeIn(BaseModel):
    approval_id: str = Field(min_length=1, max_length=100)
    decision: Literal["approve", "reject"]
    edits: dict[str, Any] | None = None


class ProjectIn(BaseModel):
    goal_id: UUID
    request: str = Field(min_length=2, max_length=500)


class ReachOutDomain(BaseModel):
    domain: str = Field(min_length=3, max_length=253)


class ResearchStarted(BaseModel):
    domain: str
    created: bool


class ResearchProgress(BaseModel):
    domain: str
    # none, queued, running, complete or failed (services/research_jobs.py).
    status: str
    events: list[dict[str, Any]] = Field(default_factory=list)


class BriefFact(BaseModel):
    kind: str
    text: str
    source: str | None = None


class BriefNews(BaseModel):
    title: str
    link: str | None = None
    published: str | None = None


class BriefPerson(BaseModel):
    id: UUID
    name: str
    title: str | None = None
    role: str
    # 1 is who to write to first; None when not picked.
    pick_rank: int | None = None
    why: str | None = None
    has_email: bool = False
    linkedin_url: str | None = None
    source_url: str | None = None


class CompanyBrief(BaseModel):
    """What research found about one company, with sources, and who to contact."""

    domain: str
    researched: bool
    name: str | None = None
    profile: dict[str, Any] = Field(default_factory=dict)
    facts: list[BriefFact] = Field(default_factory=list)
    news: list[BriefNews] = Field(default_factory=list)
    open_roles: int | None = None
    people: list[BriefPerson] = Field(default_factory=list)


class DraftIn(BaseModel):
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=6000)


class OutreachStartIn(BaseModel):
    """What the person asked this message to be about, in their own words."""

    angle: str = Field(default="", max_length=500)


class SendIn(BaseModel):
    """The text the person approved, sent word for word."""

    sequence_index: int = Field(ge=0, le=5)
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=6000)


class SentOut(BaseModel):
    message_id: str
    thread_id: str


class QuietThreadOut(BaseModel):
    person_id: UUID
    person_name: str
    person_title: str | None = None
    # None for a person with no company (met people, hand-written customers).
    domain: str | None = None
    company_name: str | None = None
    last_subject: str
    last_body: str
    days_quiet: int
    next_sequence: int


class QuietThreads(BaseModel):
    items: list[QuietThreadOut]


class FreshContactOut(BaseModel):
    person_id: UUID
    person_name: str
    person_title: str | None = None
    # None for a person with no company (met people, hand-written customers).
    domain: str | None = None
    company_name: str | None = None


class FreshContacts(BaseModel):
    items: list[FreshContactOut]


class FoundPerson(BaseModel):
    """A person a research session read about, with the words that name them."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=120)
    title: str | None = Field(default=None, max_length=160)
    org: str | None = Field(default=None, max_length=160)
    org_domain: str | None = Field(
        default=None, max_length=253, pattern=r"^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$"
    )
    why: str | None = Field(default=None, max_length=400)
    quote: str = Field(min_length=8, max_length=600)
    url: str = Field(min_length=8, max_length=600, pattern=r"^https?://")


class PeopleFoundIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    people: list[FoundPerson] = Field(min_length=1, max_length=20)


class PeopleFoundOut(BaseModel):
    # People new to the goal; ones it already held are left as they were.
    saved: int


class PlanStatusOut(BaseModel):
    # none, pending, running, completed, failed, or unavailable when agents is off.
    status: str
    steps: list[dict[str, Any]] = Field(default_factory=list)
    # The run's last word, such as that live web search was down.
    summary: str = ""


class SuggestionOut(BaseModel):
    """A next step the person can press. The objective stays on the server."""

    label: str
    reason: str


class FindingOut(BaseModel):
    """One thing agents' research found, with the words that say so and their page."""

    # company, person or fact.
    kind: str
    name: str
    quote: str
    url: str = Field(pattern=r"^https?://")
    why: str | None = None
    title: str | None = None
    org: str | None = None
    # A company's own website and what it does, when known.
    domain: str | None = None
    industry: str | None = None
    # Set when this person is already in the goal's people, to open or write to.
    person_id: UUID | None = None
    has_email: bool = False


class ResearchOut(BaseModel):
    plan: PlanStatusOut
    suggestions: list[SuggestionOut]
    results: GoalResults
    # What the newest research found, some of it among the results too.
    findings: list[FindingOut] = Field(default_factory=list)


class ResearchStart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The position of one of the suggestions shown; none runs the goal's research again.
    suggestion: int | None = Field(default=None, ge=0, le=9)
    # The label that was shown at that position: a list that changed since is refused.
    label: str | None = Field(default=None, max_length=200)
