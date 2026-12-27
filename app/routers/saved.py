"""/api/saved: what the signed-in person saved or follows. HTTP only."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.db.session import get_db
from app.schemas.saved import KEY_PATTERN, Relation, SavedItemOut, SavedKind, SavedList, SaveIn
from app.services import saved_items

router = APIRouter(prefix="/api/saved", tags=["saved"])


@router.get("", response_model=SavedList)
async def list_saved(
    user_id: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> SavedList:
    return await saved_items.list_items(db, user_id=user_id)


@router.put("/{kind}/{key}", response_model=SavedItemOut)
async def save_item(
    body: SaveIn,
    kind: SavedKind,
    key: str = Path(..., pattern=KEY_PATTERN),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> SavedItemOut:
    return await saved_items.save(db, user_id=user_id, kind=kind, key=key, body=body)


@router.delete("/{kind}/{key}", status_code=204)
async def remove_item(
    kind: SavedKind,
    key: str = Path(..., pattern=KEY_PATTERN),
    relation: Relation = Query("saved"),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Response:
    await saved_items.remove(db, user_id=user_id, kind=kind, key=key, relation=relation)
    return Response(status_code=204)
