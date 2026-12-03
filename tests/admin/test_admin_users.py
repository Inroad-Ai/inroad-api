from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.admin_audit import AdminAuditAction
from app.core.admin_auth import AdminActor
from app.models.admin_audit_event import AdminAuditEvent
from app.models.admin_user import AdminUser
from app.models.company import Company
from app.models.outreach_draft import OutreachDraft
from app.models.person import Person
from app.models.profile import Profile
from app.models.user import User
from app.services.admin import user_records
from app.services.admin import users as users_service


def _actor(admin: AdminUser) -> AdminActor:
    return AdminActor(
        user=admin,
        session_id=uuid4(),
        session_expires_at=datetime.now(UTC) + timedelta(hours=1),
    )


@pytest.mark.asyncio
async def test_user_list_shows_full_email_keyset_paginated_and_filterable(db_session):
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
    assert page.items[0].email == "april@example.test"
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
    assert second_page.items[0].email == "alex@example.test"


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
    companies = await user_records.get_companies(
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
    next_companies = await user_records.get_companies(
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
async def test_detail_returns_profile_values_without_authentication_secrets(db_session):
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
            resume_parsed_json={"summary": "resume"},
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
    assert detail.email == user.email
    assert profile.first_name == "Person"
    assert profile.last_name == "Example"
    assert profile.email == user.email
    assert profile.phone == "+92 300 1234567"
    assert profile.resume == {"summary": "resume"}
    for forbidden in ("hashed_password", "google_sub", "secret"):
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
async def test_profile_and_outreach_return_full_values_and_audit_the_read(db_session):
    admin = AdminUser(email="viewer@example.test", name="Viewer", role="viewer", status="active")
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
                resume_parsed_json={"summary": "Backend engineer"},
                target_roles=[],
                work_preference=[],
            ),
        )
    )
    await db_session.flush()
    db_session.add(
        OutreachDraft(
            user_id=user.id,
            person_id=person.id,
            channel="email",
            sequence_index=0,
            body="Hello from the draft body",
        )
    )
    await db_session.flush()

    profile = await users_service.get_profile(
        db_session, actor=_actor(admin), user_id=user.id, request_id="request-profile"
    )
    outreach = await user_records.get_outreach(
        db_session,
        actor=_actor(admin),
        user_id=user.id,
        request_id="request-outreach",
        cursor=None,
        limit=10,
    )

    assert profile.email == "person@example.test"
    assert profile.phone == "+92 300 1234567"
    assert profile.resume == {"summary": "Backend engineer"}
    assert outreach.items[0].body == "Hello from the draft body"
    operations = (
        await db_session.scalars(
            select(AdminAuditEvent.details).where(
                AdminAuditEvent.action == AdminAuditAction.USERS_VIEW.value
            )
        )
    ).all()
    assert {"operation": "profile"} in operations
    assert {"operation": "outreach"} in operations
