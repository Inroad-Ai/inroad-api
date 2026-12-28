"""A file attached in Ask Inroad: read here, kept in Redis for its owner until the message
that carries it goes to agents. The file itself is never written anywhere."""

from __future__ import annotations

import asyncio
import base64
import json
from typing import Any
from uuid import UUID, uuid4

from app.core.errors import AppError
from app.core.rate_limit import enforce, refuse_if_spent
from app.core.rate_limit_policies import ASK_FILE_READ_PER_USER
from app.schemas.agents import AskFile, AskFileOut, AskSheet
from app.services import agent_capability, agents_client
from app.utils import images, sheets
from app.utils.resume_text import (
    DOCUMENT_FORMATS,
    DOCX_CONTENT_TYPE,
    MARKDOWN_CONTENT_TYPE,
    PDF_CONTENT_TYPE,
    TEXT_CONTENT_TYPE,
    EmptyResumeText,
    UnreadableResume,
    extract_text,
)

MAX_BYTES = 10 * 1024 * 1024
MAX_UNPACKED_BYTES = 50 * 1024 * 1024
MAX_CHARS = 200_000
MAX_ROWS = 5000
MAX_PDF_PAGES = 100
MAX_SCANNED_PAGES = 8
# What one file and one message may carry to agents, as JSON.
MAX_FILE_CHARS = 1_000_000
MAX_MESSAGE_CHARS = 2_000_000
_KEEP_SECONDS = 7200
_IMAGE_TIMEOUT_SECONDS = 90
_NAME_CHARS = 200

_CSV, _XLSX, _IMAGE = "csv", "xlsx", "image"
# By extension first: Windows calls a .csv an Excel file and gives .md no type at all.
_BY_EXTENSION = {
    "pdf": PDF_CONTENT_TYPE,
    "docx": DOCX_CONTENT_TYPE,
    "txt": TEXT_CONTENT_TYPE,
    "md": MARKDOWN_CONTENT_TYPE,
    "markdown": MARKDOWN_CONTENT_TYPE,
    "csv": _CSV,
    "xlsx": _XLSX,
    "png": _IMAGE,
    "jpg": _IMAGE,
    "jpeg": _IMAGE,
}

_UNREADABLE = AppError(
    "ask_file_unreadable",
    "That file could not be opened. It may be damaged, locked with a password or too large "
    "inside. Save it again and attach it once more.",
    status_code=422,
)
_EMPTY = AppError("ask_file_empty", "We found nothing to read in that file.", status_code=422)
_NOT_FOUND = AppError(
    "ask_file_not_found",
    "An attached file is no longer here. Files wait two hours before they are sent. "
    "Attach it again.",
    status_code=404,
)
_TOO_MUCH = AppError(
    "ask_files_too_large",
    "Those files are too much for one message. Send them in separate messages.",
    status_code=413,
)
_NO_IMAGES = AppError(
    "ask_images_not_supported",
    "The AI model you use can't read pictures. Attach a text version, or choose another "
    "model in Settings.",
    status_code=422,
)
_KEY_REJECTED = AppError(
    "llm_user_key_rejected",
    "Your own AI key was rejected. Update it in Integrations, then attach the picture again.",
    status_code=409,
)
_IMAGE_FAILED = AppError(
    "ask_image_not_read", "We could not read that picture right now. Try again.", status_code=502
)


def _key(user_id: UUID, file_id: UUID) -> str:
    return f"inroad:ask-file:{user_id}:{file_id}"


async def read(redis: Any, *, user_id: UUID, data: bytes, filename: str | None) -> AskFileOut:
    if len(data) > MAX_BYTES:
        raise AppError(
            "ask_file_too_large",
            f"That file is over the {MAX_BYTES // (1024 * 1024)}MB limit.",
            status_code=413,
        )
    name = (
        sheets.storable(filename or "").replace("\\", "/").rsplit("/", 1)[-1][-_NAME_CHARS:]
        or "file"
    )
    extension = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    kind = _BY_EXTENSION.get(extension)
    if kind is None:
        raise AppError(
            "ask_file_type",
            "We can't read that kind of file. Attach a PDF, Word (.docx), text, Markdown, "
            "CSV, Excel (.xlsx), PNG or JPG file.",
            status_code=415,
        )
    await refuse_if_spent(ASK_FILE_READ_PER_USER, str(user_id))
    file = AskFile(id=uuid4(), name=name, kind="document")
    if kind == _IMAGE:
        file.kind = "image"
        file.text = await _look(user_id, [await _in_thread(images.smaller, data)])
    elif kind in (_CSV, _XLSX):
        file.kind = "sheet"
        await _in_thread(_fill_sheets, file, kind, data)
    else:
        await _fill_document(file, user_id, kind, data)
    await enforce(ASK_FILE_READ_PER_USER, str(user_id))
    await redis.set(_key(user_id, file.id), file.model_dump_json(), ex=_KEEP_SECONDS)
    return AskFileOut(id=file.id, name=file.name, kind=file.kind, note=file.note)


async def _in_thread(work: Any, *args: Any) -> Any:
    """Parsing is slow and blocking; what a parser says about a bad file is one answer."""
    try:
        return await asyncio.to_thread(work, *args)
    except (images.UnreadableImage, sheets.UnreadableSheet, UnreadableResume) as exc:
        raise _UNREADABLE from exc


async def _fill_document(file: AskFile, user_id: UUID, kind: str, data: bytes) -> None:
    notes = []
    if kind == DOCX_CONTENT_TYPE:
        await _in_thread(sheets.check_unpacked, data, MAX_UNPACKED_BYTES)
    if kind == PDF_CONTENT_TYPE and await _in_thread(images.pdf_page_count, data) > MAX_PDF_PAGES:
        raise AppError(
            "ask_file_too_large",
            f"That PDF has more than {MAX_PDF_PAGES} pages. Attach the part you need.",
            status_code=413,
        )
    try:
        text = await _in_thread(extract_text, data, kind, DOCUMENT_FORMATS)
    except EmptyResumeText as exc:
        if kind != PDF_CONTENT_TYPE:
            raise _EMPTY from exc
        # No text in it: a scan, so its pages are read as pictures.
        pages, total = await _in_thread(images.pdf_pages, data, MAX_SCANNED_PAGES)
        text = await _look(user_id, pages)
        if total > len(pages):
            notes.append(f"Only the first {len(pages)} of {total} scanned pages were read.")
    text = sheets.storable(text)
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS]
        notes.append("Only the first part of this long file was read.")
    file.text, file.note = text, " ".join(notes)


def _fill_sheets(file: AskFile, kind: str, data: bytes) -> None:
    if kind == _XLSX:
        sheets.check_unpacked(data, MAX_UNPACKED_BYTES)
        found = sheets.read_xlsx(data, MAX_ROWS)
    else:
        found = sheets.read_csv(data, MAX_ROWS)
    if not found.sheets:
        raise _EMPTY
    file.sheets = [AskSheet(name=s.name, columns=s.columns, rows=s.rows) for s in found.sheets]
    notes = []
    if found.cut:
        notes.append(
            f"Only the first {MAX_ROWS:,} rows, {sheets.MAX_COLUMNS} columns and "
            f"{sheets.MAX_SHEETS} sheets were read."
        )
    while len(file.model_dump_json()) > MAX_FILE_CHARS:
        longest = max(file.sheets, key=lambda s: len(s.rows))
        longest.rows = longest.rows[: len(longest.rows) // 2]
        notes = [f"This file is large, so only part of it was read ({_rows(file)} rows)."]
    if found.unsaved_formulas:
        notes.append(
            "Some formula cells have no saved value and read as empty. Open the file in "
            "Excel, save it and attach it again to include them."
        )
    file.note = " ".join(notes)


def _rows(file: AskFile) -> str:
    return f"{sum(len(s.rows) for s in file.sheets):,}"


async def _look(user_id: UUID, pictures: list[bytes]) -> str:
    """What the person's model reads in the pictures."""
    response = await agents_client.call(
        "POST",
        "/v1/files/read-images",
        scope="conversations:write",
        json={
            "user_id": str(user_id),
            "images": [base64.b64encode(p).decode() for p in pictures],
            "capability": await agent_capability.mint(user_id),
        },
        timeout=_IMAGE_TIMEOUT_SECONDS,
    )
    if response.status_code == 422:
        raise _NO_IMAGES
    if response.status_code == 409:
        raise _KEY_REJECTED
    if response.status_code != 200:
        raise _IMAGE_FAILED
    text = sheets.storable(str(response.json().get("text") or "")).strip()
    if not text:
        raise _EMPTY
    return text


async def attached(redis: Any, *, user_id: UUID, file_ids: list[UUID]) -> list[dict[str, Any]]:
    """The files a message carries, for agents. They stay until they expire, so a message
    that has to be sent again still has them."""
    found = []
    size = 0
    for file_id in dict.fromkeys(file_ids):
        kept = await redis.get(_key(user_id, file_id))
        if kept is None:
            raise _NOT_FOUND
        size += len(kept)
        found.append(json.loads(kept))
    if size > MAX_MESSAGE_CHARS:
        raise _TOO_MUCH
    return found
