from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# Extend here when Lusha/ContactOut ship - the table and the rest of the API
# don't need a migration when this grows, only this literal. The LLM
# providers (openai/groq/modelscope/gemini/xai/claude) store a key here too, for the
# bring-your-own-key feature; they validate at save time like hunter.
ConnectionProvider = Literal[
    "apollo",
    "gmail",
    "hunter",
    "openai",
    "groq",
    "modelscope",
    "gemini",
    "xai",
    "claude",
    "prospeo",
]

# The subset that connects by redirect rather than a pasted key. Narrower
# than ConnectionProvider on purpose: it's the path param on the OAuth
# routes, so a provider with no OAuth flow 422s instead of reaching a
# KeyError inside the service.
OAuthProvider = Literal["apollo", "gmail"]

# Where an OAuth connect lands afterwards. A fixed set, never a URL from the
# request, so the callback can't be turned into an open redirect.
OAuthReturnTo = Literal["integrations", "onboarding"]


class ConnectionUpsert(BaseModel):
    # Stripped first: a key pasted with a trailing newline would otherwise be
    # rejected by the provider and look like a bad key.
    model_config = ConfigDict(str_strip_whitespace=True)

    api_key: str = Field(min_length=1, max_length=500)


class OAuthCompleteIn(BaseModel):
    """What the provider's callback handed back to the site."""

    code: str = Field(min_length=1, max_length=4096)
    state: str = Field(min_length=1, max_length=4096)


class MailboxOut(BaseModel):
    # None when Gmail is not connected or could not say which account it is.
    email: str | None = None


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
