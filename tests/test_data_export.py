"""The download holds what is yours and nothing that opens a door."""

from __future__ import annotations

import json

from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.connection import Connection
from app.models.do_not_contact import DoNotContact
from app.services import data_export
from tests.helpers import make_user


async def test_the_download_is_yours_alone_and_holds_no_keys(db_session):
    mine = await make_user(db_session, "mine@example.com")
    theirs = await make_user(db_session, "theirs@example.com")
    db_session.add_all(
        [
            DoNotContact(user_id=mine, kind="email", value="stop@example.com"),
            DoNotContact(user_id=theirs, kind="email", value="other@example.com"),
            Connection(
                user_id=mine,
                provider="hunter",
                status="connected",
                encrypted_api_key="secret-key",
            ),
        ]
    )
    await db_session.commit()

    out = await data_export.export_for(db_session, user_id=mine)

    assert out["account"]["email"] == "mine@example.com"
    assert [row["value"] for row in out["data"]["do_not_contact"]] == ["stop@example.com"]
    assert out["data"]["connections"][0]["provider"] == "hunter"
    text = json.dumps(out)
    for hidden in (
        "secret-key",
        "encrypted_",
        "hashed_password",
        "token_hash",
        "other@example.com",
    ):
        assert hidden not in text


async def test_the_download_needs_a_signed_in_person():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/api/auth/export")).status_code in {401, 403}
