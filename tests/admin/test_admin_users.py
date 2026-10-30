from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.admin_audit import AdminAuditAction, AdminReason
from app.core.admin_auth import AdminActor
from app.models.admin_audit_event import AdminAuditEvent
from app.models.admin_user import AdminUser
from app.models.company import Company
from app.models.outreach_draft import OutreachDraft
from app.models.person import Person
from app.models.profile import Profile
from app.models.user import User
from app.schemas.admin.users import RevealUserFieldIn
from app.services.admin import users as users_service


def _actor(admin: AdminUser) -> AdminActor:
    return AdminActor(
        user=admin,
        session_id=uuid4(),
        session_expires_at=datetime.now(UTC) + timedelta(hours=1),
    )


@pytest.mark.asyncio
async def test_user_list_is_masked_keyset_paginated_and_filterable(db_session):
    admin = AdminUser(email="owner@example.test", name="Owner", role="owner", status="active")
    now = datetime.now(UTC)
    first = User(email="alex@example.test", created_at=now - timedelta(minutes=3))
    second = User(email="amber@example.test", created_at=now - timedelta(minutes=2))
    third = User(email="april@example.test", created_at=now - timedelta(minutes=1))
    db_session.add_all((admin, first, second, third))
    await db_session.flush()

    page = await users_service.list_users(
        db_session,
        actor=_actor(admin),
        request_id="request-users",
        query="a",
        status=None,
        created_from=None,
        created_to=None,
        cursor=None,
        limit=2,
    )

    assert len(page.items) == 2
    assert page.items[0].email.masked == "a***@example.test"
    assert page.next_cursor is not None
    second_page = await users_service.list_users(
        db_session,
        actor=_actor(admin),
        request_id="request-users-page-two",
        query="a",
        status=None,
        created_from=None,
        created_to=None,
        cursor=page.next_cursor,
        limit=2,
    )
    assert [item.id for item in page.items + second_page.items] == [third.id, second.id, first.id]
    assert "alex@example.test" not in f"{page.model_dump_json()}{second_page.model_dump_json()}"


@pytest.mark.asyncio
async def test_user_prefix_search_treats_sql_wildcards_as_literal_characters(db_session):
    admin = AdminUser(email="owner@example.test", name="Owner", role="owner", status="active")
    literal = User(email="literal%value@example.test")
    ordinary = User(email="ordinary@example.test")
    db_session.add_all((admin, literal, ordinary))
    await db_session.flush()

    page = await users_service.list_users(
        db_session,
        actor=_actor(admin),
        request_id="request-percent-prefix",
        query="literal%",
        status=None,
        created_from=None,
        created_to=None,
        cursor=None,
        limit=25,
    )

    assert [item.id for item in page.items] == [literal.id]


@pytest.mark.asyncio
async def test_active_filter_excludes_unverified_accounts_and_company_lists_are_bounded(db_session):
    admin = AdminUser(email="owner@example.test", name="Owner", role="owner", status="active")
    active = User(email="active@example.test", email_verified_at=datetime.now(UTC))
    unverified = User(email="pending@example.test")
    db_session.add_all((admin, active, unverified))
    await db_session.flush()
    db_session.add_all(
        (
            Company(user_id=active.id, domain="first.example"),
            Company(user_id=active.id, domain="second.example"),
            Company(user_id=active.id, domain="third.example"),
        )
    )
    await db_session.flush()

    users = await users_service.list_users(
        db_session,
        actor=_actor(admin),
        request_id="request-active",
        query=None,
        status="active",
        created_from=None,
        created_to=None,
        cursor=None,
        limit=25,
    )
    companies = await users_service.get_companies(
        db_session,
        actor=_actor(admin),
        user_id=active.id,
        request_id="request-companies",
        cursor=None,
        limit=1,
    )

    assert [row.id for row in users.items] == [active.id]
    assert len(companies.items) == 1
    assert companies.next_cursor is not None
    next_companies = await users_service.get_companies(
        db_session,
        actor=_actor(admin),
        user_id=active.id,
        request_id="request-companies-page-two",
        cursor=companies.next_cursor,
        limit=1,
    )
    assert len(next_companies.items) == 1
    assert next_companies.items[0].id != companies.items[0].id


@pytest.mark.asyncio
async def test_detail_never_serializes_sensitive_user_or_profile_fields(db_session):
    admin = AdminUser(email="owner@example.test", name="Owner", role="owner", status="active")
    user = User(email="person@example.test", hashed_password="secret", google_sub="google-sub")
    db_session.add_all((admin, user))
    await db_session.flush()
    db_session.add(
        Profile(
            user_id=user.id,
            first_name="Person",
            last_name="Example",
            email=user.email,
            phone="+92 300 1234567",
            resume_parsed_json={"private": "resume"},
            target_roles=["Engineer"],
            work_preference=[],
        )
    )
    await db_session.flush()

    detail = await users_service.get_user_detail(
        db_session, actor=_actor(admin), user_id=user.id, request_id="request-detail"
    )
    profile = await users_service.get_profile(
        db_session, actor=_actor(admin), user_id=user.id, request_id="request-profile"
    )
    serialized = f"{detail.model_dump_json()}{profile.model_dump_json()}"
    for forbidden in ("hashed_password", "google_sub", "secret", '"private"'):
        assert forbidden not in serialized


@pytest.mark.asyncio
async def test_user_detail_reports_latest_user_owned_activity(db_session):
    admin = AdminUser(email="owner@example.test", name="Owner", role="owner", status="active")
    user = User(email="person@example.test")
    db_session.add_all((admin, user))
    await db_session.flush()
    profile = Profile(
        user_id=user.id,
        first_name="Person",
        last_name="Example",
        email=user.email,
        phone="+92 300 1234567",
        target_roles=[],
        work_preference=[],
    )
    db_session.add(profile)
    await db_session.flush()

    detail = await users_service.get_user_detail(
        db_session, actor=_actor(admin), user_id=user.id, request_id="request-activity"
    )

    assert detail.last_activity_at == profile.updated_at


@pytest.mark.asyncio
async def test_reveal_returns_value_only_to_caller_and_audits_field_not_value(db_session):
    admin = AdminUser(email="support@example.test", name="Support", role="support", status="active")
    user = User(email="person@example.test")
    db_session.add_all((admin, user))
    await db_session.flush()

    revealed = await users_service.reveal(
        db_session,
        actor=_actor(admin),
        user_id=user.id,
        body=RevealUserFieldIn(field="email", reason=AdminReason.SUPPORT_REQUEST),
        request_id="request-reveal",
    )

    assert revealed.value == "person@example.test"
    event = await db_session.scalar(
        select(AdminAuditEvent).where(
            AdminAuditEvent.action == AdminAuditAction.USERS_REVEAL_PII.value
        )
    )
    assert event is not None
    assert event.details == {"field": "email", "item_id": None}
    assert "person@example.test" not in str(event.details)


@pytest.mark.asyncio
async def test_reveal_supports_phone_resume_and_owned_outreach_body(db_session):
    admin = AdminUser(email="support@example.test", name="Support", role="support", status="active")
    user = User(email="person@example.test")
    db_session.add_all((admin, user))
    await db_session.flush()
    company = Company(user_id=user.id, domain="example.test")
    db_session.add(company)
    await db_session.flush()
    person = Person(
        user_id=user.id,
        company_id=company.id,
        name="Person",
        role_category="employee",
        dedup_key="person-example",
    )
    db_session.add_all(
        (
            person,
            Profile(
                user_id=user.id,
                first_name="Person",
                last_name="Example",
                email=user.email,
                phone="+92 300 1234567",
                resume_parsed_json={"summary": "private"},
                target_roles=[],
                work_preference=[],
            ),
        )
    )
    await db_session.flush()
    draft = OutreachDraft(
        user_id=user.id,
        person_id=person.id,
        channel="email",
        sequence_index=0,
        body="Private draft body",
    )
    db_session.add(draft)
    await db_session.flush()

    for field, item_id, expected in (
        ("phone", None, "+92 300 1234567"),
        ("resume", None, {"summary": "private"}),
        ("outreach_body", draft.id, "Private draft body"),
    ):
        revealed = await users_service.reveal(
            db_session,
            actor=_actor(admin),
            user_id=user.id,
            body=RevealUserFieldIn(
                field=field, item_id=item_id, reason=AdminReason.SUPPORT_REQUEST
            ),
            request_id=f"request-{field}",
        )
        assert revealed.value == expected
