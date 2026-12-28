"""Reminders and notifications of the founder journey."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

# The switches on the notifications page. "everything" covers calls and reminders.
NoticeGroup = Literal["answers", "companies", "everything"]
NoticeKind = Literal["reply", "search", "call", "reminder", "send"]


_Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class FounderReminderIn(BaseModel):
    """About a saved person, or a company by name, or neither."""

    person_id: UUID | None = None
    customer_key: str | None = Field(default=None, max_length=2100)
    company: str | None = Field(default=None, max_length=300)
    note: _Note
    due_at: AwareDatetime


class FounderReminderChange(BaseModel):
    note: _Note | None = None
    due_at: AwareDatetime | None = None
    done: bool | None = None


class FounderReminderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    person_id: UUID | None
    customer_key: str | None
    company: str | None
    note: str
    due_at: datetime
    done_at: datetime | None


class FounderNotice(BaseModel):
    key: str
    kind: NoticeKind
    at: datetime
    title: str
    detail: str
    # The app page where the founder acts on it.
    href: str
    unread: bool = False


class FounderNotices(BaseModel):
    items: list[FounderNotice]
    # What is set to reach the founder, or to go out for them, soonest first.
    upcoming: list[FounderNotice]
    unread_count: int
    muted: list[NoticeGroup]
    # False when this server sends no founder emails; the choices below then
    # have nothing to act on.
    email_available: bool = False
    weekends: bool = False
    weekly_report: bool = False
    emails_last_week: int = 0


class FounderNoticeSettingsIn(BaseModel):
    """Only what is given changes."""

    muted: list[NoticeGroup] | None = Field(default=None, max_length=3)
    weekends: bool | None = None
    weekly_report: bool | None = None
