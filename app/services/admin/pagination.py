from __future__ import annotations

import base64
import binascii
from datetime import datetime
from uuid import UUID

from app.core.errors import AppError

_BAD_CURSOR = AppError("invalid_cursor", "The cursor is not one this API issued", status_code=422)


def encode_cursor(created_at: datetime, item_id: UUID) -> str:
    raw = f"{created_at.isoformat()}|{item_id}".encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        raw_date, raw_id = raw.split("|")
        value = datetime.fromisoformat(raw_date), UUID(raw_id)
    except (binascii.Error, UnicodeDecodeError, ValueError):
        raise _BAD_CURSOR from None
    if value[0].tzinfo is None:
        raise _BAD_CURSOR
    return value
