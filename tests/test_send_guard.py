import ast
import pathlib
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import func, select

from app.core.errors import AppError
from app.core.settings import settings
from app.db import companies as companies_db
from app.db import outreach as outreach_db
from app.db import people as people_db
from app.goals import db as goals_db
from app.models.contact_ledger import ContactLedger
from app.schemas.dossier import Person, PersonRole
from app.schemas.send_guard import DoNotContactIn
from app.services import outreach_gmail, send_guard
from app.services.connectors import gmail_api
from tests.helpers import make_user
from tests.test_outreach_gmail import _connect_gmail, _patch_gmail, _send_handler


async def _goal(db, user_id, title):
    return await goals_db.create_goal(
        db, user_id=user_id, journey="job_seeker", title=title, intent={"note": title}
    )


async def _recipient(db, user_id, goal_id, address="jane@acme.com", domain="acme.com"):
    """A company, a person with this address and a saved email draft, in one goal."""
    company = await companies_db.upsert_company(
        db, user_id=user_id, goal_id=goal_id, domain=domain, values={"homepage_title": "Acme"}
    )
    [person] = await people_db.upsert_people(
        db,
        user_id=user_id,
        goal_id=goal_id,
        company_id=company.id,
        people=[
            Person(
                name="Jane Doe",
                role_category=PersonRole.founder,
                title="CEO",
                email=address,
                source="team-page",
            )
        ],
    )
    await outreach_db.upsert_drafts(
        db,
        user_id=user_id,
        goal_id=goal_id,
        person_id=person.id,
        drafts=[{"channel": "email", "sequence_index": 0, "subject": "Hi", "body": "Hello"}],
    )
    return person


async def _send(db, user_id, goal_id, person):
    return await outreach_gmail.send_outreach_email(
        db, user_id=user_id, goal_id=goal_id, person_id=person.id
    )


@pytest.fixture
async def two_goals(db_session, monkeypatch):
    # These tests send back to back; the gap has its own tests.
    monkeypatch.setattr(settings, "send_min_gap_seconds", 0)
    user_id = await make_user(db_session, "guard@example.com")
    goal_a = await _goal(db_session, user_id, "A")
    goal_b = await _goal(db_session, user_id, "B")
    await _connect_gmail(db_session, user_id)
    sent: list[httpx.Request] = []
    _patch_gmail(monkeypatch, _send_handler(sent))
    return user_id, goal_a, goal_b, sent


async def _ledger_count(db, user_id):
    return await db.scalar(
        select(func.count()).select_from(ContactLedger).where(ContactLedger.user_id == user_id)
    )


async def test_the_same_person_from_a_second_goal_is_refused_inside_the_window(
    db_session, two_goals
):
    user_id, goal_a, goal_b, sent = two_goals
    person_a = await _recipient(db_session, user_id, goal_a.id)
    person_b = await _recipient(db_session, user_id, goal_b.id)

    await _send(db_session, user_id, goal_a.id, person_a)
    with pytest.raises(AppError) as refused:
        await _send(db_session, user_id, goal_b.id, person_b)

    assert refused.value.code == "contact_window_active"
    assert "available_on" in refused.value.details
    assert len(sent) == 1
    assert await _ledger_count(db_session, user_id) == 1


async def test_the_window_ends_and_a_follow_up_in_the_same_goal_is_allowed(
    db_session, two_goals, monkeypatch
):
    user_id, goal_a, goal_b, sent = two_goals
    person_a = await _recipient(db_session, user_id, goal_a.id)
    person_b = await _recipient(db_session, user_id, goal_b.id)
    await _send(db_session, user_id, goal_a.id, person_a)
    await outreach_db.upsert_drafts(
        db_session,
        user_id=user_id,
        goal_id=goal_a.id,
        person_id=person_a.id,
        drafts=[{"channel": "email", "sequence_index": 1, "subject": "Re", "body": "Following up"}],
    )

    await outreach_gmail.send_outreach_email(
        db_session, user_id=user_id, goal_id=goal_a.id, person_id=person_a.id, sequence_index=1
    )
    assert len(sent) == 2

    ledger = (await db_session.execute(select(ContactLedger))).scalars().all()
    for row in ledger:
        row.sent_at = datetime.now(UTC) - timedelta(days=settings.contact_window_days + 1)
    await db_session.flush()
    await _send(db_session, user_id, goal_b.id, person_b)
    assert len(sent) == 3


async def test_deleting_the_goal_does_not_reopen_the_window(db_session, two_goals):
    user_id, goal_a, goal_b, sent = two_goals
    person_a = await _recipient(db_session, user_id, goal_a.id)
    person_b = await _recipient(db_session, user_id, goal_b.id)
    await _send(db_session, user_id, goal_a.id, person_a)

    assert await goals_db.delete_goal(db_session, user_id=user_id, goal_id=goal_a.id)

    assert await _ledger_count(db_session, user_id) == 1
    with pytest.raises(AppError) as refused:
        await _send(db_session, user_id, goal_b.id, person_b)
    assert refused.value.code == "contact_window_active"


async def test_do_not_contact_wins_for_an_address_and_for_a_domain(db_session, two_goals):
    user_id, goal_a, _, sent = two_goals
    person = await _recipient(db_session, user_id, goal_a.id)

    entry = await send_guard.add_blocked(
        db_session,
        user_id=user_id,
        body=DoNotContactIn(kind="email", value=" Jane@Acme.com ", reason="asked"),
    )
    assert entry.value == "jane@acme.com"
    with pytest.raises(AppError) as refused:
        await _send(db_session, user_id, goal_a.id, person)
    assert refused.value.code == "recipient_do_not_contact"

    await send_guard.remove_blocked(db_session, user_id=user_id, entry_id=entry.id)
    await send_guard.add_blocked(
        db_session, user_id=user_id, body=DoNotContactIn(kind="domain", value="@ACME.com")
    )
    with pytest.raises(AppError) as refused:
        await _send(db_session, user_id, goal_a.id, person)
    assert refused.value.code == "recipient_do_not_contact"
    assert sent == []
    assert await _ledger_count(db_session, user_id) == 0


async def test_do_not_contact_is_per_user(db_session, two_goals):
    user_id, goal_a, _, sent = two_goals
    other = await make_user(db_session, "other-guard@example.com")
    await send_guard.add_blocked(
        db_session, user_id=other, body=DoNotContactIn(kind="domain", value="acme.com")
    )
    person = await _recipient(db_session, user_id, goal_a.id)

    await _send(db_session, user_id, goal_a.id, person)

    assert len(sent) == 1
    assert await send_guard.list_blocked(db_session, user_id=user_id) == []
    [entry] = await send_guard.list_blocked(db_session, user_id=other)
    with pytest.raises(AppError) as missing:
        await send_guard.remove_blocked(db_session, user_id=user_id, entry_id=entry.id)
    assert missing.value.status_code == 404


@pytest.mark.parametrize(
    ("kind", "value"),
    [("email", "acme.com"), ("email", "jane@"), ("domain", "jane@acme.com"), ("domain", "acme")],
)
async def test_a_malformed_entry_is_refused(db_session, kind, value):
    user_id = await make_user(db_session, f"bad-{kind}-{len(value)}@example.com")
    with pytest.raises(AppError) as refused:
        await send_guard.add_blocked(
            db_session, user_id=user_id, body=DoNotContactIn(kind=kind, value=value)
        )
    assert refused.value.code == "invalid_do_not_contact"


async def test_the_daily_cap_counts_every_goal(db_session, two_goals, monkeypatch):
    user_id, goal_a, goal_b, sent = two_goals
    monkeypatch.setattr(settings, "send_daily_cap", 1)
    person_a = await _recipient(db_session, user_id, goal_a.id, "a@one.com", "one.com")
    person_b = await _recipient(db_session, user_id, goal_b.id, "b@two.com", "two.com")

    await _send(db_session, user_id, goal_a.id, person_a)
    with pytest.raises(AppError) as refused:
        await _send(db_session, user_id, goal_b.id, person_b)

    assert (refused.value.code, refused.value.status_code) == ("send_cap_reached", 429)
    assert len(sent) == 1


async def test_a_refusal_from_gmail_releases_the_ledger_entry(db_session, two_goals, monkeypatch):
    user_id, goal_a, goal_b, _ = two_goals
    person_a = await _recipient(db_session, user_id, goal_a.id)
    person_b = await _recipient(db_session, user_id, goal_b.id)
    _patch_gmail(
        monkeypatch,
        lambda request: httpx.Response(400, json={"error": {"message": "Invalid To header"}}),
    )
    with pytest.raises(AppError):
        await _send(db_session, user_id, goal_a.id, person_a)
    assert await _ledger_count(db_session, user_id) == 0

    _patch_gmail(monkeypatch, _send_handler([]))
    await _send(db_session, user_id, goal_b.id, person_b)
    assert await _ledger_count(db_session, user_id) == 1


async def test_a_lost_response_keeps_the_ledger_entry(db_session, two_goals, monkeypatch):
    user_id, goal_a, _, _ = two_goals
    person_a = await _recipient(db_session, user_id, goal_a.id)

    def handler(request):
        raise httpx.ConnectError("gone")

    _patch_gmail(monkeypatch, handler)
    with pytest.raises(AppError) as lost:
        await _send(db_session, user_id, goal_a.id, person_a)
    assert lost.value.code == "gmail_unreachable"
    assert await _ledger_count(db_session, user_id) == 1


def test_only_the_guarded_path_sends_mail():
    """Every journey's send goes through send_guard: nothing else may call
    the Gmail send endpoint."""
    callers = []
    for path in pathlib.Path("app").rglob("*.py"):
        if path.name == "gmail_api.py":
            continue
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "send_message"
            ):
                callers.append(path)
    assert sorted(set(callers)) == [pathlib.Path("app/services/outreach_gmail.py")]
    assert "send_guard.check_and_record" in pathlib.Path(callers[0]).read_text()
    assert gmail_api.send_message
