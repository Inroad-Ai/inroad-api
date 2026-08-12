"""HTTP layer for the new native auth stack (email+password, JWT HS256).

Namespaced under /api/v2/auth so nothing collides with the Supabase-backed
auth flow the frontend still uses (core/auth.py, GoTrue). Not wired into
the frontend this phase.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.schemas.auth import (
    LoginRequest,
    LogoutRequest,
    LogoutResponse,
    RefreshRequest,
    RefreshResponse,
    SignupRequest,
    TokenPair,
)
from app.services import auth as auth_service

router = APIRouter(prefix="/api/v2/auth", tags=["auth-native"])


@router.post("/signup", response_model=TokenPair, status_code=201)
async def signup(body: SignupRequest, db: AsyncSession = Depends(get_db)) -> TokenPair:
    return await auth_service.signup(db, email=body.email, password=body.password)


@router.post("/login", response_model=TokenPair)
async def login(body: LoginRequest, db: AsyncSession = Depends(get_db)) -> TokenPair:
    return await auth_service.login(db, email=body.email, password=body.password)


@router.post("/refresh", response_model=RefreshResponse)
async def refresh(body: RefreshRequest, db: AsyncSession = Depends(get_db)) -> RefreshResponse:
    access_token = await auth_service.refresh(db, refresh_token=body.refresh_token)
    return RefreshResponse(access_token=access_token)


@router.post("/logout", response_model=LogoutResponse)
async def logout(body: LogoutRequest, db: AsyncSession = Depends(get_db)) -> LogoutResponse:
    await auth_service.logout(db, refresh_token=body.refresh_token)
    return LogoutResponse(detail="Logged out")
