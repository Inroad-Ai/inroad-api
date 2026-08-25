from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# Extend here when Lusha/ContactOut ship - the table and the rest of the API
# don't need a migration when this grows, only this literal.
ConnectionProvider = Literal["apollo", "hunter"]


class ConnectionUpsert(BaseModel):
    api_key: str = Field(min_length=1, max_length=500)


class ConnectionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    provider: str
    status: Literal["connected", "invalid"]
    last_validated_at: datetime | None
    created_at: datetime
    updated_at: datetime
    # The raw/encrypted key or token is never on any response model - write-only.


class OAuthStartOut(BaseModel):
    authorize_url: str
