"""A file about the product: type and size are refused, and only what the file
says is kept. The model is a fake."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.auth import require_user_id
from app.db.session import get_db
from app.main import app
from app.pipelines.founder_customers.services import product_files
from app.services import model_call
from tests.helpers import make_user

TEXT = b"LabSprint gives new hires hands-on Docker labs in the browser. It costs $20 a month."


@pytest.fixture
async def client(db_session):
    user_id = await make_user(db_session, "file@founder.test")
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[require_user_id] = lambda: user_id
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        yield http
    app.dependency_overrides.clear()


def _answer(monkeypatch, **fields) -> None:
    async def ask(db, *, user_id, prompt, schema):
        return schema.model_validate(fields)

    monkeypatch.setattr(model_call, "ask", ask)


async def _post(client, name="about.txt", data=TEXT, kind="text/plain"):
    return await client.post("/api/founder/product-file", files={"file": (name, data, kind)})


async def test_values_the_file_states_are_kept_and_others_dropped(client, monkeypatch):
    _answer(
        monkeypatch,
        name={"value": "LabSprint", "quote": "LabSprint gives new hires"},
        price={"value": "$99 a month", "quote": "It costs $20 a month."},
        one_liner={"value": "Docker labs for new hires", "quote": "not in the file"},
        segments=[{"name": "DevOps teams", "why": "They train hires", "quote": "made up"}],
    )

    response = await _post(client)

    assert response.status_code == 200, response.text
    product = response.json()["product"]
    assert product["name"]["value"] == "LabSprint"
    assert product["price"] is None and product["one_liner"] is None
    assert product["segments"][0]["quote"] == ""


async def test_a_file_that_says_nothing_about_a_product_is_refused(client, monkeypatch):
    _answer(monkeypatch)
    response = await _post(client)
    assert response.json()["error"]["code"] == "product_file_no_product"


@pytest.mark.parametrize(
    ("name", "data", "kind", "status"),
    [
        ("a.png", b"png", "image/png", 415),
        ("a.txt", b"x" * (product_files.MAX_FILE_BYTES + 1), "text/plain", 413),
        ("a.pdf", b"not a pdf", "application/pdf", 422),
        ("a.txt", b"   ", "text/plain", 422),
    ],
    ids=["wrong-type", "too-large", "broken-pdf", "empty"],
)
async def test_bad_files_are_refused_before_any_model_call(client, name, data, kind, status):
    response = await _post(client, name, data, kind)
    assert response.status_code == status, response.text


async def test_signing_in_is_required(client):
    app.dependency_overrides.pop(require_user_id)
    assert (await _post(client)).status_code == 401
