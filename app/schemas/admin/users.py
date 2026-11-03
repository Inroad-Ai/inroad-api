from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.core.admin_audit import AdminReason
from app.schemas.admin.llm import AdminLLMUsageEventItem, AdminLLMUsageTotals


class MaskedValue(BaseModel):
    masked: str


class CursorPage(BaseModel):
    next_cursor: str | None = None


class AdminUserListItem(BaseModel):
    id: UUID
    email: MaskedValue
    status: Literal["active", "disabled", "unverified"]
    created_at: datetime


class AdminUserListPage(CursorPage):
    items: list[AdminUserListItem]


class AdminUserDetail(BaseModel):
    id: UUID
    email: MaskedValue
    created_at: datetime
    email_verified: bool
    disabled: bool = False
    last_activity_at: datetime | None = None
    company_count: int
    people_count: int
    outreach_count: int
    run_count: int


class AdminProfileOut(BaseModel):
    first_name: MaskedValue | None = None
    last_name: MaskedValue | None = None
    email: MaskedValue | None = None
    phone: MaskedValue | None = None
    # Location may identify a person just as much as a name or phone number.
    # Do not expose it in a routine support view.
    location: MaskedValue | None = None
    target_roles: list[str]
    work_preference: list[str]
    has_resume: bool


class AdminCompanyItem(BaseModel):
    id: UUID
    domain: str
    stage: str
    is_hiring: bool | None
    open_roles: int | None
    research_status: Literal["not_started", "partial", "complete"]
    created_at: datetime


class AdminCompanyPage(CursorPage):
    items: list[AdminCompanyItem]


class AdminPersonItem(BaseModel):
    id: UUID
    company_id: UUID
    name: str
    title: str | None
    role_category: str
    stage: str
    created_at: datetime


class AdminPersonPage(CursorPage):
    items: list[AdminPersonItem]


class AdminOutreachItem(BaseModel):
    id: UUID
    person_id: UUID
    channel: str
    sequence_index: int
    subject: str | None
    sent_at: datetime | None
    created_at: datetime


class AdminOutreachPage(CursorPage):
    items: list[AdminOutreachItem]


class AdminConnectionItem(BaseModel):
    id: UUID
    provider: str
    status: str
    last_validated_at: datetime | None
    key_on_file: bool
    created_at: datetime


class AdminConnectionPage(CursorPage):
    items: list[AdminConnectionItem]


class AdminLLMAssignmentItem(BaseModel):
    id: UUID
    purpose: str
    provider: str
    model: str
    updated_at: datetime
    created_at: datetime


class AdminLLMAssignmentPage(CursorPage):
    items: list[AdminLLMAssignmentItem]
    usage_totals: AdminLLMUsageTotals
    recent_usage: list[AdminLLMUsageEventItem]
    recent_usage_next_cursor: str | None = None


class AdminNotificationItem(BaseModel):
    id: UUID
    domain: str
    kind: str
    signal_type: str
    title: str
    created_at: datetime
    seen_at: datetime | None
    opened_at: datetime | None
    researched_at: datetime | None
    dismissed_at: datetime | None


class AdminNotificationPage(CursorPage):
    items: list[AdminNotificationItem]


class RevealUserFieldIn(BaseModel):
    field: Literal["email", "phone", "resume", "outreach_body"]
    item_id: UUID | None = None
    reason: AdminReason
    note: str | None = Field(default=None, max_length=500)


class RevealUserFieldOut(BaseModel):
    field: str
    value: str | dict[str, Any] | None


class AdminUserActionIn(BaseModel):
    reason: AdminReason
    note: str | None = Field(default=None, max_length=500)
    confirm: str | None = Field(default=None, max_length=320)
