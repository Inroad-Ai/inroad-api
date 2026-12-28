"""A goal's workspace as Ask reads it, and the changes a person approved there."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.pipelines.founder_customers.schemas.founder import NotAFitReason
from app.schemas.company import CompanyStage
from app.schemas.match_rating import RatingVerdict
from app.schemas.people import PersonOutcomeValue, PersonStage
from app.schemas.today import TodayKind


class WorkspaceCompany(BaseModel):
    id: UUID
    name: str
    domain: str
    stage: str
    role: str | None = None
    fit: int | None = None
    notes: str | None = None


class WorkspacePerson(BaseModel):
    id: UUID
    name: str
    title: str | None = None
    org: str | None = None
    stage: str
    outcome: str | None = None
    has_email: bool
    not_now: bool


class WorkspaceCustomer(BaseModel):
    """A founder's found customer. It has no row of its own, so it is acted on by name."""

    product_id: UUID
    name: str
    why: str | None = None


class WorkspaceToday(BaseModel):
    kind: TodayKind
    company_id: UUID
    name: str
    reason: str


class WorkspaceDraft(BaseModel):
    person_id: UUID
    person_name: str
    company: str | None = None
    sequence_index: int
    subject: str | None = None
    body: str


class WorkspaceScheduled(BaseModel):
    id: UUID
    person_id: UUID
    person_name: str
    company: str | None = None
    subject: str | None = None
    send_at: datetime


class WorkspaceBlocked(BaseModel):
    kind: str
    # An address is masked: agents never need one, and an entry is removed by its value.
    value: str


class WorkspaceOut(BaseModel):
    companies: list[WorkspaceCompany] = Field(default_factory=list)
    companies_total: int = 0
    # The whole goal, whatever was searched for: the lists stop at a limit.
    companies_by_stage: dict[str, int] = Field(default_factory=dict)
    people_by_stage: dict[str, int] = Field(default_factory=dict)
    people: list[WorkspacePerson] = Field(default_factory=list)
    people_total: int = 0
    customers: list[WorkspaceCustomer] = Field(default_factory=list)
    today: list[WorkspaceToday] = Field(default_factory=list)
    drafts: list[WorkspaceDraft] = Field(default_factory=list)
    # The next two are the person's, whatever the goal.
    scheduled: list[WorkspaceScheduled] = Field(default_factory=list)
    do_not_contact: list[WorkspaceBlocked] = Field(default_factory=list)


class _Action(BaseModel):
    model_config = ConfigDict(extra="forbid")


_Ids = Annotated[list[UUID], Field(min_length=1, max_length=25)]


class MoveCompanies(_Action):
    do: Literal["move_companies"]
    company_ids: _Ids
    stage: CompanyStage


class RateCompanies(_Action):
    do: Literal["rate_companies"]
    company_ids: _Ids
    # None takes the rating back.
    verdict: RatingVerdict | None = None


class NoteCompany(_Action):
    do: Literal["note_company"]
    company_id: UUID
    note: str = Field(min_length=1, max_length=1000)


class MovePeople(_Action):
    do: Literal["move_people"]
    person_ids: _Ids
    stage: PersonStage


class PersonOutcomes(_Action):
    do: Literal["person_outcome"]
    person_ids: _Ids
    # None clears it.
    outcome: PersonOutcomeValue | None = None


class NotNow(_Action):
    do: Literal["not_now"]
    person_ids: _Ids
    ask_again_on: date | None = None
    undo: bool = False


class LeaveOutCustomers(_Action):
    do: Literal["leave_out_customers"]
    product_id: UUID
    names: list[Annotated[str, Field(min_length=1, max_length=200)]] = Field(
        min_length=1, max_length=25
    )
    reason: NotAFitReason = "other"
    undo: bool = False


class TodayRef(_Action):
    kind: TodayKind
    company_id: UUID


class TodayAction(_Action):
    """Done for each item, unless it is snoozed or put back."""

    do: Literal["today"]
    items: list[TodayRef] = Field(min_length=1, max_length=25)
    snooze_days: int | None = Field(default=None, ge=1, le=30)
    undo: bool = False


class Block(_Action):
    do: Literal["block", "unblock"]
    kind: Literal["email", "domain"]
    value: str = Field(min_length=3, max_length=254)


class CancelEmails(_Action):
    do: Literal["cancel_emails"]
    draft_ids: _Ids


WorkspaceAction = Annotated[
    MoveCompanies
    | RateCompanies
    | NoteCompany
    | MovePeople
    | PersonOutcomes
    | NotNow
    | LeaveOutCustomers
    | TodayAction
    | Block
    | CancelEmails,
    Field(discriminator="do"),
]


class ActionOut(BaseModel):
    changed: int
