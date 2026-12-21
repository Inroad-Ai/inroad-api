from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.errors import AppError
from app.db.session import get_db
from app.schemas.send_guard import DomainCheckOut
from app.services import sender_domain
from app.services.connectors import connections as connections_service
from app.services.connectors import gmail_api

router = APIRouter(prefix="/api/outreach", tags=["outreach"])

_GMAIL_NOT_CONNECTED = AppError(
    "gmail_not_connected", "Connect your Gmail on the Integrations page first", status_code=409
)


@router.get("/domain-check", response_model=DomainCheckOut)
async def domain_check(
    user_id: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> DomainCheckOut:
    """SPF, DMARC and DKIM for the connected Gmail's domain."""
    token = await connections_service.get_valid_oauth_access_token(
        db, user_id=user_id, provider="gmail"
    )
    if token is None:
        raise _GMAIL_NOT_CONNECTED
    address = await gmail_api.mailbox_address(token)
    if not address:
        raise AppError(
            "gmail_address_unknown",
            "We could not read your Gmail address. Try again in a moment.",
            status_code=424,
        )
    return DomainCheckOut.model_validate(await sender_domain.check(address))
