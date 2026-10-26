"""No RLS backstop on this database, so every query here filters by user_id
explicitly. That filter is the authorization boundary, not a convenience."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.connection import Connection


async def list_connections(db: AsyncSession, *, user_id: UUID) -> list[Connection]:
    result = await db.execute(select(Connection).where(Connection.user_id == user_id))
    return list(result.scalars().all())


async def get_connection(db: AsyncSession, *, user_id: UUID, provider: str) -> Connection | None:
    """None whether the row is missing or just someone else's: a guessed
    provider name must not confirm another user's connection exists."""
    result = await db.execute(
        select(Connection).where(Connection.user_id == user_id, Connection.provider == provider)
    )
    return result.scalar_one_or_none()


async def upsert_api_key_connection(
    db: AsyncSession,
    *,
    user_id: UUID,
    provider: str,
    encrypted_api_key: str,
    status: str,
    last_validated_at: datetime,
) -> Connection:
    """Re-saving a key for a provider replaces the row rather than
    duplicating it. Commits: unlike upsert_company, there's no paired insert
    for a caller to batch this with."""
    statement = (
        insert(Connection)
        .values(
            user_id=user_id,
            provider=provider,
            encrypted_api_key=encrypted_api_key,
            status=status,
            last_validated_at=last_validated_at,
        )
        .on_conflict_do_update(
            index_elements=[Connection.user_id, Connection.provider],
            set_={
                "encrypted_api_key": encrypted_api_key,
                "status": status,
                "last_validated_at": last_validated_at,
                "updated_at": func.now(),
            },
        )
        .returning(Connection)
    )
    # Without populate_existing, RETURNING hands back the identity map's
    # pre-update instance and the change appears to no-op.
    result = await db.execute(statement, execution_options={"populate_existing": True})
    await db.commit()
    return result.scalar_one()


async def upsert_oauth_connection(
    db: AsyncSession,
    *,
    user_id: UUID,
    provider: str,
    encrypted_access_token: str,
    encrypted_refresh_token: str,
    token_expires_at: datetime,
    status: str,
    last_validated_at: datetime,
) -> Connection:
    """Same shape as upsert_api_key_connection, targeting the token columns
    instead - reconnecting or refreshing both replace the row rather than
    duplicating it."""
    statement = (
        insert(Connection)
        .values(
            user_id=user_id,
            provider=provider,
            encrypted_access_token=encrypted_access_token,
            encrypted_refresh_token=encrypted_refresh_token,
            token_expires_at=token_expires_at,
            status=status,
            last_validated_at=last_validated_at,
        )
        .on_conflict_do_update(
            index_elements=[Connection.user_id, Connection.provider],
            set_={
                "encrypted_access_token": encrypted_access_token,
                "encrypted_refresh_token": encrypted_refresh_token,
                "token_expires_at": token_expires_at,
                "status": status,
                "last_validated_at": last_validated_at,
                "updated_at": func.now(),
            },
        )
        .returning(Connection)
    )
    result = await db.execute(statement, execution_options={"populate_existing": True})
    await db.commit()
    return result.scalar_one()


async def set_connection_status(
    db: AsyncSession, *, user_id: UUID, provider: str, status: str
) -> None:
    """Flip a connection's status (e.g. to 'invalid' after the provider
    rejects its key mid-request). Scoped to the caller's own row."""
    await db.execute(
        update(Connection)
        .where(Connection.user_id == user_id, Connection.provider == provider)
        .values(status=status, updated_at=func.now())
    )
    await db.commit()


async def delete_connection(db: AsyncSession, *, user_id: UUID, provider: str) -> bool:
    result = await db.execute(
        delete(Connection)
        .where(Connection.user_id == user_id, Connection.provider == provider)
        .returning(Connection.id)
    )
    deleted = result.scalar_one_or_none() is not None
    await db.commit()
    return deleted
