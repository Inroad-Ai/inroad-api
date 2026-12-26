"""Pushing a drafted outreach email into the sender's own Gmail: what gets
sent to the Gmail API, and every way the path refuses. Real Postgres for the
person, connection and draft rows (conftest.py's db_session), Gmail itself
over httpx.MockTransport.
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.core.errors import AppError
from app.core.settings import settings
from app.db import outreach as outreach_db
from app.db import people as people_db
from app.models.company import Company
from app.schemas.dossier import Person, PersonRole
from app.schemas.outreach import OutreachChannel, OutreachDraftEdit
from app.schemas.people import PersonStage
from app.schemas.send_guard import DoNotContactIn
from app.services import outreach as outreach_service
from app.services import outreach_gmail, send_guard
from app.services import people_records as people_records_service
from app.services.connectors import connections as connections_service
from app.services.connectors import gmail_api
from app.services.connectors.oauth import OAuthTokens
from tests.goal_helpers import goal_id_for
from tests.helpers import make_user

_DRAFT_RESPONSE = {"id": "r-999", "message": {"id": "18f2abc", "threadId": "18f2abc"}}
_SEND_RESPONSE = {"id": "m-777", "threadId": "t-777", "labelIds": ["SENT"]}


def _patch_gmail(monkeypatch, handler):
    def fake_client() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(gmail_api, "_client", fake_client)


def _ok_handler(captured: list[httpx.Request]):
    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json=_DRAFT_RESPONSE)

    return handler


async def _connect_gmail(db_session, user_id, *, ttl_seconds: int = 3600):
    await connections_service.save_oauth_connection(
        db_session,
        user_id=user_id,
        provider="gmail",
        tokens=OAuthTokens(
            access_token="gmail-access",
            refresh_token="gmail-refresh",
            expires_at=datetime.now(UTC) + timedelta(seconds=ttl_seconds),
        ),
    )


async def _setup(db_session, email="gmail@outreach.test", *, person_email="jane@acme.com"):
    user_id = await make_user(db_session, email)
    company = Company(user_id=user_id, domain="acme.com", homepage_title="Acme")
    db_session.add(company)
    await db_session.flush()
    rows = await people_db.upsert_people(
        db_session,
        user_id=user_id,
        company_id=company.id,
        people=[
            Person(
                name="Jane Doe",
                role_category=PersonRole.founder,
                title="CEO",
                email=person_email,
                source="team-page",
            )
        ],
        goal_id=await goal_id_for(db_session, user_id),
    )
    return user_id, rows[0]


async def _save_email_draft(db_session, user_id, person_id):
    await outreach_db.upsert_drafts(
        db_session,
        user_id=user_id,
        person_id=person_id,
        drafts=[
            {
                "channel": "email",
                "subject": "Your Series A",
                "body": "Hi Jane,\n\nSaw the raise.\n\nRegards,\nAda Lovelace",
            },
            {"channel": "linkedin", "subject": None, "body": "Saw the raise."},
        ],
        goal_id=await goal_id_for(db_session, user_id),
    )


async def test_creates_a_draft_from_the_saved_email_draft(db_session, monkeypatch):
    user_id, person = await _setup(db_session)
    await _save_email_draft(db_session, user_id, person.id)
    await _connect_gmail(db_session, user_id)
    captured: list[httpx.Request] = []
    _patch_gmail(monkeypatch, _ok_handler(captured))

    draft = await outreach_gmail.create_gmail_draft(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )

    assert draft.draft_id == "r-999"
    assert draft.message_id == "18f2abc"
    assert "18f2abc" in draft.url

    request = captured[0]
    assert request.headers["Authorization"] == "Bearer gmail-access"
    raw = request.read().decode()
    assert '"raw"' in raw


@pytest.mark.parametrize(("kind", "value"), [("email", "jane@acme.com"), ("domain", "acme.com")])
async def test_no_draft_is_made_for_an_address_never_to_be_contacted(
    db_session, monkeypatch, kind, value
):
    user_id, person = await _setup(db_session)
    await _save_email_draft(db_session, user_id, person.id)
    await _connect_gmail(db_session, user_id)
    await send_guard.add_blocked(
        db_session, user_id=user_id, body=DoNotContactIn(kind=kind, value=value)
    )
    captured: list[httpx.Request] = []
    _patch_gmail(monkeypatch, _ok_handler(captured))

    with pytest.raises(AppError) as error:
        await outreach_gmail.create_gmail_draft(
            db_session,
            user_id=user_id,
            person_id=person.id,
            goal_id=await goal_id_for(db_session, user_id),
        )

    assert error.value.code == "recipient_do_not_contact"
    assert captured == []


async def test_the_message_carries_the_recipient_and_subject(db_session, monkeypatch):
    user_id, person = await _setup(db_session, email="msg@outreach.test")
    await _save_email_draft(db_session, user_id, person.id)
    await _connect_gmail(db_session, user_id)
    captured: list[httpx.Request] = []
    _patch_gmail(monkeypatch, _ok_handler(captured))

    await outreach_gmail.create_gmail_draft(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )

    encoded = json.loads(captured[0].read())["message"]["raw"]
    # base64url, not standard base64: Gmail rejects + and / in this field.
    decoded = base64.urlsafe_b64decode(encoded).decode()
    assert "To: jane@acme.com" in decoded
    assert "Subject: Your Series A" in decoded
    assert "Saw the raise." in decoded
    # Gmail stamps the connected mailbox itself; claiming a From would be
    # rejected.
    assert "From:" not in decoded


async def test_the_message_carries_an_html_part_with_the_greeting_bold(db_session, monkeypatch):
    """Gmail renders the HTML alternative; the plain text is the fallback.
    Both are present, and only the HTML one carries the emphasis."""
    user_id, person = await _setup(db_session, email="html@outreach.test")
    await _save_email_draft(db_session, user_id, person.id)
    await _connect_gmail(db_session, user_id)
    captured: list[httpx.Request] = []
    _patch_gmail(monkeypatch, _ok_handler(captured))

    await outreach_gmail.create_gmail_draft(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )

    encoded = json.loads(captured[0].read())["message"]["raw"]
    decoded = base64.urlsafe_b64decode(encoded).decode()
    assert "multipart/alternative" in decoded
    assert "<strong>Hi Jane,</strong>" in decoded
    assert "<strong>Regards,</strong>" in decoded
    # The plain-text part keeps the greeting unmarked, so a client that
    # won't render HTML shows text rather than markup.
    assert "Hi Jane,\n" in decoded


async def test_the_linkedin_draft_is_never_the_one_sent(db_session, monkeypatch):
    user_id, person = await _setup(db_session, email="channel@outreach.test")
    await _save_email_draft(db_session, user_id, person.id)
    await _connect_gmail(db_session, user_id)
    captured: list[httpx.Request] = []
    _patch_gmail(monkeypatch, _ok_handler(captured))

    await outreach_gmail.create_gmail_draft(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )

    decoded = base64.urlsafe_b64decode(json.loads(captured[0].read())["message"]["raw"]).decode()
    assert "Hi Jane," in decoded


async def test_drafting_leaves_the_person_stage_alone(db_session, monkeypatch):
    """A draft sitting in Gmail is not contact. Stamping contacted_at here
    would make the pipeline claim someone has heard from the user."""
    user_id, person = await _setup(db_session, email="stage@outreach.test")
    await _save_email_draft(db_session, user_id, person.id)
    await _connect_gmail(db_session, user_id)
    _patch_gmail(monkeypatch, _ok_handler([]))

    await outreach_gmail.create_gmail_draft(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )

    after = await people_db.get_person(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )
    assert after.stage == "found"
    assert after.contacted_at is None


# --------------------------------------------------------------------------
# refusals
# --------------------------------------------------------------------------


async def test_without_a_gmail_connection_it_refuses(db_session, monkeypatch):
    user_id, person = await _setup(db_session, email="noconn@outreach.test")
    await _save_email_draft(db_session, user_id, person.id)
    called: list[httpx.Request] = []
    _patch_gmail(monkeypatch, _ok_handler(called))

    with pytest.raises(AppError) as exc_info:
        await outreach_gmail.create_gmail_draft(
            db_session,
            user_id=user_id,
            person_id=person.id,
            goal_id=await goal_id_for(db_session, user_id),
        )

    assert exc_info.value.code == "gmail_not_connected"
    assert called == []


async def test_without_an_email_address_it_refuses(db_session, monkeypatch):
    user_id, person = await _setup(db_session, email="noaddr@outreach.test", person_email=None)
    await _save_email_draft(db_session, user_id, person.id)
    await _connect_gmail(db_session, user_id)
    _patch_gmail(monkeypatch, _ok_handler([]))

    with pytest.raises(AppError) as exc_info:
        await outreach_gmail.create_gmail_draft(
            db_session,
            user_id=user_id,
            person_id=person.id,
            goal_id=await goal_id_for(db_session, user_id),
        )

    assert exc_info.value.code == "person_has_no_email"


async def test_without_a_drafted_email_it_refuses(db_session, monkeypatch):
    user_id, person = await _setup(db_session, email="nodraft@outreach.test")
    await _connect_gmail(db_session, user_id)
    _patch_gmail(monkeypatch, _ok_handler([]))

    with pytest.raises(AppError) as exc_info:
        await outreach_gmail.create_gmail_draft(
            db_session,
            user_id=user_id,
            person_id=person.id,
            goal_id=await goal_id_for(db_session, user_id),
        )

    assert exc_info.value.code == "outreach_draft_not_found"


async def test_another_users_person_is_not_draftable(db_session, monkeypatch):
    user_id, person = await _setup(db_session, email="owner2@outreach.test")
    await _save_email_draft(db_session, user_id, person.id)
    await _connect_gmail(db_session, user_id)
    stranger = await make_user(db_session, "stranger2@outreach.test")
    await _connect_gmail(db_session, stranger)
    _patch_gmail(monkeypatch, _ok_handler([]))

    with pytest.raises(AppError) as exc_info:
        await outreach_gmail.create_gmail_draft(
            db_session,
            user_id=stranger,
            person_id=person.id,
            goal_id=await goal_id_for(db_session, stranger),
        )

    assert exc_info.value.code == "person_not_found"


async def test_a_revoked_token_is_reported_as_a_reconnect(db_session, monkeypatch):
    user_id, person = await _setup(db_session, email="revoked@outreach.test")
    await _save_email_draft(db_session, user_id, person.id)
    await _connect_gmail(db_session, user_id)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "Invalid Credentials"}})

    _patch_gmail(monkeypatch, handler)

    with pytest.raises(AppError) as exc_info:
        await outreach_gmail.create_gmail_draft(
            db_session,
            user_id=user_id,
            person_id=person.id,
            goal_id=await goal_id_for(db_session, user_id),
        )

    assert exc_info.value.code == "gmail_token_rejected"


async def test_an_unreachable_gmail_surfaces(db_session, monkeypatch):
    user_id, person = await _setup(db_session, email="down@outreach.test")
    await _save_email_draft(db_session, user_id, person.id)
    await _connect_gmail(db_session, user_id)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route to host")

    _patch_gmail(monkeypatch, handler)

    with pytest.raises(AppError) as exc_info:
        await outreach_gmail.create_gmail_draft(
            db_session,
            user_id=user_id,
            person_id=person.id,
            goal_id=await goal_id_for(db_session, user_id),
        )

    assert exc_info.value.code == "gmail_unreachable"


async def test_a_near_expiry_token_is_refreshed_before_use(db_session, monkeypatch):
    user_id, person = await _setup(db_session, email="refresh@outreach.test")
    await _save_email_draft(db_session, user_id, person.id)
    await _connect_gmail(db_session, user_id, ttl_seconds=30)

    async def fake_refresh(refresh_token):
        assert refresh_token == "gmail-refresh"
        return OAuthTokens(
            access_token="refreshed-access",
            refresh_token=refresh_token,
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )

    monkeypatch.setattr(connections_service.gmail_oauth, "refresh_tokens", fake_refresh)
    captured: list[httpx.Request] = []
    _patch_gmail(monkeypatch, _ok_handler(captured))

    await outreach_gmail.create_gmail_draft(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )

    assert captured[0].headers["Authorization"] == "Bearer refreshed-access"


# --------------------------------------------------------------------------
# sending
# --------------------------------------------------------------------------


def _send_handler(captured: list[httpx.Request]):
    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json=_SEND_RESPONSE)

    return handler


async def test_send_posts_the_saved_draft_to_the_send_endpoint(db_session, monkeypatch):
    user_id, person = await _setup(db_session, email="send@outreach.test")
    await _save_email_draft(db_session, user_id, person.id)
    await _connect_gmail(db_session, user_id)
    captured: list[httpx.Request] = []
    _patch_gmail(monkeypatch, _send_handler(captured))

    sent = await outreach_gmail.send_outreach_email(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )

    assert sent.message_id == "m-777"
    assert sent.thread_id == "t-777"
    assert str(captured[0].url) == gmail_api._SEND_URL
    decoded = base64.urlsafe_b64decode(json.loads(captured[0].read())["raw"]).decode()
    assert "To: jane@acme.com" in decoded
    assert "Subject: Your Series A" in decoded


async def test_send_leaves_the_person_stage_alone(db_session, monkeypatch):
    """The user moves the pipeline on the board. A send that moved it for
    them was considered and deliberately not built."""
    user_id, person = await _setup(db_session, email="sendstage@outreach.test")
    await _save_email_draft(db_session, user_id, person.id)
    await _connect_gmail(db_session, user_id)
    _patch_gmail(monkeypatch, _send_handler([]))

    await outreach_gmail.send_outreach_email(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )

    after = await people_db.get_person(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )
    assert after.stage == "found"
    assert after.contacted_at is None


async def test_closed_contact_cannot_send_outreach(db_session, monkeypatch):
    user_id, person = await _setup(db_session, email="closed-send@outreach.test")
    await _save_email_draft(db_session, user_id, person.id)
    await _connect_gmail(db_session, user_id)
    await people_records_service.update_person_stage(
        db_session,
        user_id=user_id,
        person_id=person.id,
        new_stage=PersonStage.closed,
        goal_id=await goal_id_for(db_session, user_id),
    )
    called: list[httpx.Request] = []
    _patch_gmail(monkeypatch, _send_handler(called))

    with pytest.raises(AppError) as exc_info:
        await outreach_gmail.send_outreach_email(
            db_session,
            user_id=user_id,
            person_id=person.id,
            goal_id=await goal_id_for(db_session, user_id),
        )

    assert exc_info.value.code == "outreach_closed"
    assert exc_info.value.status_code == 409
    assert called == []


@pytest.mark.parametrize(
    ("setup_kwargs", "connect", "draft", "expected_code"),
    [
        ({"person_email": None}, True, True, "person_has_no_email"),
        ({}, True, False, "outreach_draft_not_found"),
        ({}, False, True, "gmail_not_connected"),
    ],
)
async def test_send_refuses_on_the_same_conditions_a_draft_does(
    db_session, monkeypatch, setup_kwargs, connect, draft, expected_code
):
    """Sending must never be reachable under looser preconditions than
    drafting - both go through the same resolver for exactly this reason."""
    user_id, person = await _setup(
        db_session, email=f"sendrefuse-{expected_code}@outreach.test", **setup_kwargs
    )
    if draft:
        await _save_email_draft(db_session, user_id, person.id)
    if connect:
        await _connect_gmail(db_session, user_id)
    called: list[httpx.Request] = []
    _patch_gmail(monkeypatch, _send_handler(called))

    with pytest.raises(AppError) as exc_info:
        await outreach_gmail.send_outreach_email(
            db_session,
            user_id=user_id,
            person_id=person.id,
            goal_id=await goal_id_for(db_session, user_id),
        )

    assert exc_info.value.code == expected_code
    assert called == []


async def test_another_users_person_cannot_be_sent_to(db_session, monkeypatch):
    user_id, person = await _setup(db_session, email="sendowner@outreach.test")
    await _save_email_draft(db_session, user_id, person.id)
    await _connect_gmail(db_session, user_id)
    stranger = await make_user(db_session, "sendstranger@outreach.test")
    await _connect_gmail(db_session, stranger)
    called: list[httpx.Request] = []
    _patch_gmail(monkeypatch, _send_handler(called))

    with pytest.raises(AppError) as exc_info:
        await outreach_gmail.send_outreach_email(
            db_session,
            user_id=stranger,
            person_id=person.id,
            goal_id=await goal_id_for(db_session, stranger),
        )

    assert exc_info.value.code == "person_not_found"
    assert called == []


async def test_a_rejected_send_surfaces_as_a_send_failure(db_session, monkeypatch):
    user_id, person = await _setup(db_session, email="sendfail@outreach.test")
    await _save_email_draft(db_session, user_id, person.id)
    await _connect_gmail(db_session, user_id)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": "Invalid To header"}})

    _patch_gmail(monkeypatch, handler)

    with pytest.raises(AppError) as exc_info:
        await outreach_gmail.send_outreach_email(
            db_session,
            user_id=user_id,
            person_id=person.id,
            goal_id=await goal_id_for(db_session, user_id),
        )

    assert exc_info.value.code == "gmail_send_failed"


# --------------------------------------------------------------------------
# send guard and Gmail's refusals
# --------------------------------------------------------------------------


async def test_a_successful_send_stamps_sent_at(db_session, monkeypatch):
    user_id, person = await _setup(db_session, email="stamp@outreach.test")
    await _save_email_draft(db_session, user_id, person.id)
    await _connect_gmail(db_session, user_id)
    _patch_gmail(monkeypatch, _send_handler([]))

    await outreach_gmail.send_outreach_email(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )

    drafts = await outreach_db.list_drafts(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )
    email_draft = next(d for d in drafts if d.channel == "email")
    assert email_draft.sent_at is not None
    # Only the channel that was sent.
    assert next(d for d in drafts if d.channel == "linkedin").sent_at is None


async def test_sending_the_same_draft_twice_is_refused(db_session, monkeypatch):
    """The client disables Send after a success, but a reload brings it
    back and a sent email cannot be recalled."""
    user_id, person = await _setup(db_session, email="twice@outreach.test")
    await _save_email_draft(db_session, user_id, person.id)
    await _connect_gmail(db_session, user_id)
    captured: list[httpx.Request] = []
    _patch_gmail(monkeypatch, _send_handler(captured))

    await outreach_gmail.send_outreach_email(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )
    with pytest.raises(AppError) as exc_info:
        await outreach_gmail.send_outreach_email(
            db_session,
            user_id=user_id,
            person_id=person.id,
            goal_id=await goal_id_for(db_session, user_id),
        )

    assert exc_info.value.code == "outreach_already_sent"
    assert len(captured) == 1


async def test_an_edit_re_arms_the_send(db_session, monkeypatch):
    # Two sends in a row: the gap between sends has its own tests.
    monkeypatch.setattr(settings, "send_min_gap_seconds", 0)
    user_id, person = await _setup(db_session, email="rearm@outreach.test")
    await _save_email_draft(db_session, user_id, person.id)
    await _connect_gmail(db_session, user_id)
    captured: list[httpx.Request] = []
    _patch_gmail(monkeypatch, _send_handler(captured))
    await outreach_gmail.send_outreach_email(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )

    await outreach_service.save_draft_edit(
        db_session,
        user_id=user_id,
        person_id=person.id,
        channel=OutreachChannel.email,
        edit=OutreachDraftEdit(subject="A second attempt", body="Rewritten, and worth sending."),
        goal_id=await goal_id_for(db_session, user_id),
    )
    await outreach_gmail.send_outreach_email(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )

    assert len(captured) == 2


async def test_a_redraft_re_arms_the_send(db_session, monkeypatch):
    user_id, person = await _setup(db_session, email="redraftsend@outreach.test")
    await _save_email_draft(db_session, user_id, person.id)
    await _connect_gmail(db_session, user_id)
    _patch_gmail(monkeypatch, _send_handler([]))
    await outreach_gmail.send_outreach_email(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )

    await _save_email_draft(db_session, user_id, person.id)

    drafts = await outreach_db.list_drafts(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )
    assert next(d for d in drafts if d.channel == "email").sent_at is None


async def test_a_quota_403_does_not_tell_the_user_to_reconnect(db_session, monkeypatch):
    """Gmail returns 403 for quota and admin policy too. Reconnecting fixes
    neither, so saying so sends the user round a loop."""
    user_id, person = await _setup(db_session, email="quota@outreach.test")
    await _save_email_draft(db_session, user_id, person.id)
    await _connect_gmail(db_session, user_id)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            json={
                "error": {
                    "code": 403,
                    "message": "User-rate limit exceeded. Retry after 2026-08-26T12:00:00Z",
                    "errors": [{"reason": "rateLimitExceeded"}],
                }
            },
        )

    _patch_gmail(monkeypatch, handler)

    with pytest.raises(AppError) as exc_info:
        await outreach_gmail.send_outreach_email(
            db_session,
            user_id=user_id,
            person_id=person.id,
            goal_id=await goal_id_for(db_session, user_id),
        )

    assert exc_info.value.code == "gmail_send_failed"
    assert "rate limit" in exc_info.value.message.lower()
    assert "reconnect" not in exc_info.value.message.lower()


async def test_an_insufficient_permission_403_does_tell_the_user_to_reconnect(
    db_session, monkeypatch
):
    user_id, person = await _setup(db_session, email="scope@outreach.test")
    await _save_email_draft(db_session, user_id, person.id)
    await _connect_gmail(db_session, user_id)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            json={
                "error": {
                    "code": 403,
                    "message": "Request had insufficient authentication scopes.",
                    "status": "PERMISSION_DENIED",
                    "errors": [{"reason": "insufficientPermissions"}],
                }
            },
        )

    _patch_gmail(monkeypatch, handler)

    with pytest.raises(AppError) as exc_info:
        await outreach_gmail.send_outreach_email(
            db_session,
            user_id=user_id,
            person_id=person.id,
            goal_id=await goal_id_for(db_session, user_id),
        )

    assert exc_info.value.code == "gmail_token_rejected"


async def test_a_multi_line_subject_still_sends(db_session, monkeypatch):
    """A linefeed in a header makes Python's email policy raise, which would
    surface as an opaque 500 on every attempt."""
    user_id, person = await _setup(db_session, email="header@outreach.test")
    await outreach_db.upsert_drafts(
        db_session,
        user_id=user_id,
        person_id=person.id,
        drafts=[
            {"channel": "email", "subject": "Line one\nLine two", "body": "Hi Jane,"},
            {"channel": "linkedin", "subject": None, "body": "Hi"},
        ],
        goal_id=await goal_id_for(db_session, user_id),
    )
    await _connect_gmail(db_session, user_id)
    captured: list[httpx.Request] = []
    _patch_gmail(monkeypatch, _send_handler(captured))

    await outreach_gmail.send_outreach_email(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )

    decoded = base64.urlsafe_b64decode(json.loads(captured[0].read())["raw"]).decode()
    assert "Subject: Line one Line two" in decoded


# --------------------------------------------------------------------------
# the draft deep link, and the retry window on a lost response
# --------------------------------------------------------------------------


def test_the_draft_link_addresses_the_connected_mailbox_by_name():
    """/u/0 is whichever Google account the browser signed into first, which
    is not necessarily the one that holds this draft."""
    url = gmail_api.draft_url("18f2abc", "someone@example.com")

    assert "authuser=someone%40example.com" in url
    assert "/u/0/" not in url
    assert "compose=18f2abc" in url


def test_the_draft_link_falls_back_when_the_address_is_unknown():
    assert gmail_api.draft_url("18f2abc", None).startswith("https://mail.google.com/mail/u/0/")


async def test_a_lost_response_does_not_re_arm_the_send(db_session, monkeypatch):
    """Gmail may have accepted the message before the connection dropped, so
    a retry could put a second copy in the recipient's inbox."""
    user_id, person = await _setup(db_session, email="lost@outreach.test")
    await _save_email_draft(db_session, user_id, person.id)
    await _connect_gmail(db_session, user_id)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection reset")

    _patch_gmail(monkeypatch, handler)

    with pytest.raises(AppError) as exc_info:
        await outreach_gmail.send_outreach_email(
            db_session,
            user_id=user_id,
            person_id=person.id,
            goal_id=await goal_id_for(db_session, user_id),
        )

    assert exc_info.value.code == "gmail_unreachable"
    drafts = await outreach_db.list_drafts(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )
    assert next(d for d in drafts if d.channel == "email").sent_at is not None


async def test_a_refusal_gmail_answered_with_re_arms_the_send(db_session, monkeypatch):
    """Gmail answered, so nothing was sent and the guard has to release."""
    user_id, person = await _setup(db_session, email="refused@outreach.test")
    await _save_email_draft(db_session, user_id, person.id)
    await _connect_gmail(db_session, user_id)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": "Invalid To header"}})

    _patch_gmail(monkeypatch, handler)

    with pytest.raises(AppError):
        await outreach_gmail.send_outreach_email(
            db_session,
            user_id=user_id,
            person_id=person.id,
            goal_id=await goal_id_for(db_session, user_id),
        )

    drafts = await outreach_db.list_drafts(
        db_session,
        user_id=user_id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, user_id),
    )
    assert next(d for d in drafts if d.channel == "email").sent_at is None
