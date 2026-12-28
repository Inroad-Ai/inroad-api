"""Files attached in Ask: read in process, kept briefly in Redis for their owner only,
and handed to agents with the message."""

from __future__ import annotations

import base64
import io
import json
import uuid
import zipfile
from datetime import date

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from openpyxl import Workbook
from PIL import Image

from app.core.auth import require_user_id
from app.main import app
from app.routers import ask
from app.services import ask_files
from app.utils import sheets
from app.utils.resume_text import DOCX_CONTENT_TYPE, PDF_CONTENT_TYPE
from tests.test_resume_parse import build_docx, build_pdf

FILES = "/api/ask/files"
MESSAGE = "/api/ask/threads/thread-mine1/messages"


class FakeRedis:
    def __init__(self) -> None:
        self.kept: dict[str, str] = {}
        self.ttls: dict[str, int] = {}

    async def set(self, key, value, ex=None):
        self.kept[key], self.ttls[key] = value, ex

    async def get(self, key):
        return self.kept.get(key)


@pytest.fixture
async def as_user(monkeypatch):
    """(client, redis, agents calls, messages sent, whoever is signed in)."""
    me = {"id": uuid.uuid4()}
    redis, calls, sent = FakeRedis(), [], []
    real_redis = ask.get_redis

    async def call(method, path, *, scope, json=None, params=None, timeout=None):
        calls.append({"path": path, "json": json, "timeout": timeout})
        return httpx.Response(200, json={"text": "A sign that says OPEN"})

    async def mint(user_id, **kwargs):
        return "cap"

    async def stream(*args, json, **kwargs):
        sent.append(json)

        async def empty():
            yield b""

        return empty()

    monkeypatch.setattr(ask.agents_client, "available", lambda: True)
    monkeypatch.setattr(ask.agents_client, "call", call)
    monkeypatch.setattr(ask.agents_client, "stream", stream)
    monkeypatch.setattr(ask.agent_capability, "mint", mint)
    monkeypatch.setattr(ask, "get_redis", lambda: redis)
    app.dependency_overrides[require_user_id] = lambda: me["id"]
    app.dependency_overrides[real_redis] = lambda: redis
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, redis, calls, sent, me
    app.dependency_overrides.clear()


async def _upload(client, name: str, data: bytes, content_type: str = "application/octet-stream"):
    return await client.post(FILES, files={"file": (name, data, content_type)})


def _kept(redis: FakeRedis) -> dict:
    assert len(redis.kept) == 1
    return json.loads(next(iter(redis.kept.values())))


def _workbook(**sheets: list[list]) -> bytes:
    book = Workbook()
    book.remove(book.active)
    for title, rows in sheets.items():
        sheet = book.create_sheet(title)
        for row in rows:
            sheet.append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _image(fmt: str = "PNG", size: tuple[int, int] = (3000, 1500), **save) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, "white").save(out, fmt, **save)
    return out.getvalue()


@pytest.mark.parametrize(
    ("name", "data", "content_type"),
    [
        ("offer.pdf", build_pdf(["Notice period: 30 days"]), PDF_CONTENT_TYPE),
        ("offer.docx", build_docx(["Notice period: 30 days"]), DOCX_CONTENT_TYPE),
        ("offer.txt", b"Notice period: 30 days", "text/plain"),
        ("offer.md", b"Notice period: 30 days", ""),
    ],
)
async def test_a_document_is_read_and_kept_for_its_owner(as_user, name, data, content_type):
    client, redis, _, _, me = as_user
    response = await _upload(client, name, data, content_type)

    assert response.status_code == 201, response.text
    body = response.json()
    assert (body["name"], body["kind"], body["note"]) == (name, "document", "")
    assert "text" not in body
    assert "Notice period: 30 days" in _kept(redis)["text"]
    assert list(redis.kept) == [f"inroad:ask-file:{me['id']}:{body['id']}"]
    assert list(redis.ttls.values()) == [7200]


async def test_an_excel_file_keeps_its_sheets_columns_and_numbers(as_user):
    client, redis, *_ = as_user
    data = _workbook(
        Sales=[[], ["Month", "Amount", None, "Amount"], [date(2026, 1, 5), 1200.5, "x", 3], [None]],
        Empty=[],
    )
    response = await _upload(client, "sales.xlsx", data)

    assert response.json()["kind"] == "sheet"
    assert _kept(redis)["sheets"] == [
        {
            "name": "Sales",
            "columns": ["Month", "Amount", "Column 3", "Amount (2)"],
            "rows": [["2026-01-05", 1200.5, "x", 3]],
        }
    ]


async def test_a_formula_excel_never_worked_out_is_said_to_be_empty(as_user):
    client, *_ = as_user
    data = _workbook(Sales=[["Item", "Total"], ["a", "=1+1"]])
    assert "formula" in (await _upload(client, "sales.xlsx", data)).json()["note"]


@pytest.mark.parametrize("text", ["Item;Total\nPens;1 200\n", "Item,Total\nPens,1 200\n"])
async def test_a_csv_is_a_sheet_whatever_windows_calls_it(as_user, text):
    client, redis, *_ = as_user
    response = await _upload(client, "a.csv", text.encode(), "application/vnd.ms-excel")
    assert response.json()["kind"] == "sheet"
    assert _kept(redis)["sheets"][0]["columns"] == ["Item", "Total"]
    assert _kept(redis)["sheets"][0]["rows"] == [["Pens", "1 200"]]


async def test_a_csv_saved_by_an_old_excel_is_read(as_user):
    client, redis, *_ = as_user
    assert (await _upload(client, "a.csv", "Name\nZoë".encode("cp1252"))).status_code == 201
    assert _kept(redis)["sheets"][0]["rows"] == [["Zoë"]]


async def test_a_long_sheet_is_cut_and_the_person_is_told(as_user):
    client, redis, *_ = as_user
    rows = "n\n" + "\n".join(str(i) for i in range(ask_files.MAX_ROWS + 10))
    response = await _upload(client, "a.csv", rows.encode())
    assert len(_kept(redis)["sheets"][0]["rows"]) == ask_files.MAX_ROWS
    assert "first 5,000 rows" in response.json()["note"]


async def test_a_long_text_is_cut_and_the_person_is_told(as_user):
    client, redis, *_ = as_user
    response = await _upload(client, "a.txt", b"a" * (ask_files.MAX_CHARS + 1))
    assert len(_kept(redis)["text"]) == ask_files.MAX_CHARS
    assert "first part" in response.json()["note"]


async def test_an_image_is_made_small_stripped_and_read_by_agents(as_user):
    client, redis, calls, _, me = as_user
    exif = Image.Exif()
    exif[0x010E] = "taken at home"
    response = await _upload(client, "sign.jpg", _image("JPEG", exif=exif), "image/jpeg")

    assert response.json()["kind"] == "image"
    assert _kept(redis)["text"] == "A sign that says OPEN"
    [call] = calls
    assert call["path"] == "/v1/files/read-images" and call["timeout"] == 90
    assert call["json"]["user_id"] == str(me["id"]) and call["json"]["capability"] == "cap"
    sent = base64.b64decode(call["json"]["images"][0])
    seen = Image.open(io.BytesIO(sent))
    assert max(seen.size) == 2000 and b"taken at home" not in sent


async def test_a_scanned_pdf_is_read_as_page_images(as_user):
    client, redis, calls, *_ = as_user
    response = await _upload(client, "scan.pdf", build_pdf([]), PDF_CONTENT_TYPE)
    assert response.json()["kind"] == "document"
    assert _kept(redis)["text"] == "A sign that says OPEN"
    assert len(calls[0]["json"]["images"]) == 1


async def test_a_model_that_cannot_see_images_says_so(as_user, monkeypatch):
    client, redis, *_ = as_user

    async def call(*args, **kwargs):
        return httpx.Response(422, json={"detail": "images_not_supported"})

    monkeypatch.setattr(ask.agents_client, "call", call)
    response = await _upload(client, "sign.png", _image())
    assert response.status_code == 422 and redis.kept == {}
    assert response.json()["error"]["code"] == "ask_images_not_supported"


def _bomb() -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/worksheets/sheet1.xml", b"0" * (sheets.MAX_UNPACKED_BYTES + 1))
    return out.getvalue()


def _entities() -> bytes:
    """A workbook whose sheet expands one entity into billions."""
    laughs = '<!DOCTYPE x [<!ENTITY a "ha">' + "".join(
        f'<!ENTITY {n} "{f"&{p};" * 10}">' for p, n in zip("abcdefghi", "bcdefghij", strict=True)
    )
    source, out = zipfile.ZipFile(io.BytesIO(_workbook(S=[["a"], ["b"]]))), io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for item in source.namelist():
            body = source.read(item)
            if item == "xl/worksheets/sheet1.xml":
                body = (
                    laughs + "]><worksheet xmlns="
                    '"http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                    '<row r="1"><c r="A1" t="str"><v>&j;</v></c></row></sheetData></worksheet>'
                ).encode()
            z.writestr(item, body)
    return out.getvalue()


@pytest.mark.parametrize(
    ("name", "data", "status", "code"),
    [
        ("a.exe", b"MZ", 415, "ask_file_type"),
        ("a.doc", b"old", 415, "ask_file_type"),
        ("a.pdf", b"not a pdf", 422, "ask_file_unreadable"),
        ("a.docx", b"not a zip", 422, "ask_file_unreadable"),
        ("a.xlsx", b"not a zip", 422, "ask_file_unreadable"),
        ("a.xlsx", _bomb(), 422, "ask_file_unreadable"),
        ("a.docx", _bomb(), 422, "ask_file_unreadable"),
        ("a.xlsx", _entities(), 422, "ask_file_unreadable"),
        ("a.png", b"not an image", 422, "ask_file_unreadable"),
        ("a.txt", b"  ", 422, "ask_file_empty"),
        ("a.csv", b"\n\n", 422, "ask_file_empty"),
        ("a.txt", b"a" * (ask_files.MAX_BYTES + 1), 413, "ask_file_too_large"),
    ],
)
async def test_a_file_we_cannot_read_says_why(as_user, name, data, status, code):
    client, redis, *_ = as_user
    response = await _upload(client, name, data)
    assert (response.status_code, response.json()["error"]["code"]) == (status, code)
    assert "resume" not in response.json()["error"]["message"].lower()
    assert redis.kept == {}


async def test_an_image_with_too_many_pixels_is_refused_unopened(as_user, monkeypatch):
    client, _, calls, *_ = as_user
    monkeypatch.setattr("app.utils.images.MAX_PIXELS", 100)
    response = await _upload(client, "a.png", _image(size=(20, 20)))
    assert response.json()["error"]["code"] == "ask_file_unreadable" and calls == []


async def test_the_message_carries_its_files_and_a_resend_works(as_user):
    client, _, _, sent, _ = as_user
    kept = (await _upload(client, "a.txt", b"Notice: 30 days")).json()
    body = {"text": "What is the notice period?", "file_ids": [kept["id"]]}
    for _ in range(2):
        assert (await client.post(MESSAGE, json=body)).status_code == 200
    assert [s["files"] for s in sent] == [
        [
            {
                "id": kept["id"],
                "name": "a.txt",
                "kind": "document",
                "text": "Notice: 30 days",
                "sheets": [],
                "note": "",
            }
        ]
    ] * 2


async def test_someone_elses_or_an_expired_file_stops_the_message(as_user):
    client, _, _, sent, me = as_user
    kept = (await _upload(client, "a.txt", b"private")).json()
    me["id"] = uuid.uuid4()
    for file_id in (kept["id"], str(uuid.uuid4())):
        response = await client.post(MESSAGE, json={"text": "Read it", "file_ids": [file_id]})
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "ask_file_not_found"
    assert sent == []


async def test_too_much_in_one_message_is_refused(as_user, monkeypatch):
    client, _, _, sent, _ = as_user
    monkeypatch.setattr(ask_files, "MAX_MESSAGE_CHARS", 150)
    ids = [(await _upload(client, f"{n}.txt", b"a" * 40)).json()["id"] for n in range(2)]
    response = await client.post(MESSAGE, json={"text": "Read", "file_ids": ids})
    assert response.status_code == 413 and sent == []
    six = await client.post(
        MESSAGE, json={"text": "Read", "file_ids": [str(uuid.uuid4()) for _ in range(6)]}
    )
    assert six.status_code == 422


async def test_characters_a_database_refuses_are_left_out(as_user, monkeypatch):
    client, redis, *_ = as_user
    monkeypatch.setattr(ask_files, "extract_text", lambda *_: "Rent\x00 is \ud800due")
    assert (await _upload(client, "lease.pdf", build_pdf("x"))).status_code == 201
    assert _kept(redis)["text"] == "Rent is due"

    redis.kept.clear()
    book = Workbook()
    book.active.append(["Name"])
    book.active.append(["A_x0000_da"])
    out = io.BytesIO()
    book.save(out)
    await _upload(client, "people.xlsx", out.getvalue())
    assert "\\u0000" not in next(iter(redis.kept.values()))


async def test_a_rejected_key_of_their_own_is_named_as_the_reason(as_user, monkeypatch):
    client, *_ = as_user

    async def call(*args, **kwargs):
        return httpx.Response(409, json={"error": {"code": "llm_user_key_rejected"}})

    monkeypatch.setattr(ask.agents_client, "call", call)
    response = await _upload(client, "sign.png", _image())
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "llm_user_key_rejected"


async def test_a_person_gets_ten_files_every_six_hours(as_user):
    client, _, calls, _, me = as_user
    assert (await _upload(client, "old.doc", b"x")).status_code == 415  # not counted
    for n in range(10):
        assert (await _upload(client, f"{n}.txt", b"notes")).status_code == 201

    refused = await _upload(client, "a.png", _image(size=(20, 20)))
    assert refused.status_code == 429 and calls == []  # refused before the model is paid for
    assert refused.json()["error"]["message"] == (
        "You can attach 10 files every 6 hours. Try again in 6 hours."
    )

    me["id"] = uuid.uuid4()
    assert (await _upload(client, "a.txt", b"notes")).status_code == 201
