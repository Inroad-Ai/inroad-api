from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from starlette.requests import Request

from app.admin_panel import reads
from app.admin_panel.routes import get_explore
from app.core.admin_auth import AdminActor
from app.models.admin_audit_event import AdminAuditEvent
from app.models.admin_user import AdminUser
from app.models.user import User
from app.pipelines.industry_explore.models.industry import Industry, IndustryCompany
from app.pipelines.industry_explore.models.industry_request import IndustryRequest


def industry(slug, name):
    return Industry(
        slug=slug,
        name=name,
        blurb="Fixture",
        sub_industries=[],
        counts={},
        people=[],
        communities=[],
        problems_shown_first=0,
        missing=[],
        notes=[],
        version=3,
        published_at=datetime.now(UTC),
    )


@pytest.mark.asyncio
async def test_explore_reads_published_counts_paginates_and_filters(db_session):
    suffix = uuid4().hex[:8]
    first, second = f"test-{suffix}-a", f"test-{suffix}-b"
    db_session.add_all(
        [industry(first, f"{suffix} Climate"), industry(second, f"{suffix} Fintech")]
    )
    await db_session.flush()
    db_session.add(
        IndustryCompany(
            industry_slug=first,
            domain="example.com",
            name="Example",
            quote="Fixture",
            sources=[],
            role_words=[],
            software_roles_90d=0,
            funding_rounds_12m=0,
            hiring_posts_90d=0,
        )
    )
    await db_session.flush()
    page = await reads.explore(db_session, q=suffix, cursor=None, limit=1)
    assert len(page.items) == 1
    assert page.items[0].slug == first
    assert page.items[0].companies == 1
    assert page.next_cursor == first
    following = await reads.explore(db_session, q=suffix, cursor=page.next_cursor, limit=1)
    assert [item.slug for item in following.items] == [second]
    assert following.next_cursor is None
    filtered = await reads.explore(db_session, q=f"{suffix} Fintech", cursor=None, limit=50)
    assert [item.slug for item in filtered.items] == [second]


@pytest.mark.asyncio
async def test_explore_aggregates_requests_excludes_hidden_and_audits(db_session):
    suffix = uuid4().hex[:8]
    users = [User(email=f"explore-{suffix}-{i}@example.com") for i in range(3)]
    admin = AdminUser(email=f"admin-{suffix}@example.com", name="Test", role="owner")
    db_session.add_all([*users, admin])
    await db_session.flush()
    db_session.add_all(
        [
            IndustryRequest(
                user_id=user.id,
                asked="test industry",
                slug=f"test-{suffix}",
                outcome="created",
                hidden_at=datetime.now(UTC) if i == 2 else None,
            )
            for i, user in enumerate(users)
        ]
    )
    await db_session.flush()
    actor = AdminActor(
        user=admin, session_id=uuid4(), session_expires_at=datetime.now(UTC) + timedelta(hours=1)
    )
    request = Request({"type": "http", "headers": [], "client": ("127.0.0.1", 1234)})
    result = await get_explore(request, db_session, q=None, cursor=None, limit=50, actor=actor)
    row = next(row for row in result.requested if row.slug == f"test-{suffix}")
    assert row.people == 2
    assert "user_id" not in row.model_dump()
    assert "email" not in row.model_dump()
    event = await db_session.scalar(
        select(AdminAuditEvent).where(AdminAuditEvent.admin_user_id == admin.id)
    )
    assert event is not None
    assert event.details["page"] == "explore"
