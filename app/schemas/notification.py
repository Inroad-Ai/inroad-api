from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, Field


class NotificationAction(StrEnum):
    opened = "opened"
    researched = "researched"
    dismissed = "dismissed"


class NotificationOut(BaseModel):
    id: UUID
    domain: str
    # followed_company: a company the user saved; hiring_fit: a hiring post
    # that fits their target roles.
    kind: str
    signal_type: str
    provider: str
    title: str
    url: str
    excerpt: str | None
    event_start: date | None
    reasons: list[str]
    created_at: datetime
    unread: bool
    opened_at: datetime | None
    researched_at: datetime | None


class NotificationPage(BaseModel):
    items: list[NotificationOut]
    # Pass back as `cursor` for the next, older page; null on the last page.
    next_cursor: str | None
    unread_count: int


class UnreadCount(BaseModel):
    unread_count: int


class NotificationActionIn(BaseModel):
    action: NotificationAction = Field(description="What the user did with the notification.")
