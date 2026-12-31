"""The resolver that picks a user's own key when assigned and the platform
default otherwise, plus the provider constructors it leans on. Fakes stand
in for the SDK clients so nothing touches a socket."""

from __future__ import annotations

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import BaseModel

from app.core.llm.base import (
    BaseLLMProvider,
    LLMAuthenticationError,
    LLMBadRequestError,
    LLMError,
    LLMRateLimitError,
    LLMUserKeyRateLimitedError,
    LLMUserKeyRejectedError,
    LLMUserRequestRejectedError,
)
from app.core.llm.claude_provider import ClaudeProvider
from app.core.llm.gemini_provider import GeminiProvider
from app.core.llm.groq_provider import GroqProvider
from app.core.llm.modelscope_provider import ModelScopeProvider
from app.core.llm.openai_provider import OpenAIProvider
from app.core.llm.provider import (
    _platform_provider,
    build_llm_provider,
    get_resume_parse_llm_provider,
)
from app.core.llm.xai_provider import XaiProvider
from app.core.settings import settings
from app.db import llm_assignments as llm_assignments_db
from app.services import llm_resolver
from app.services.connectors import connections as connections_service
from tests.helpers import make_user

pytestmark = pytest.mark.asyncio


class Extraction(BaseModel):
    name: str


class FakeProvider(BaseLLMProvider):
    def __init__(self, label: str, *, raises: Exception | None = None) -> None:
        self.label = label
        self._raises = raises
        self.closed = False

    async def generate_structured(self, prompt: str, schema, *, instructions=None):
        if self._raises is not None:
            raise self._raises
        return schema(name=self.label)

    async def aclose(self) -> None:
        self.closed = True


@pytest.fixture(autouse=True)
def fernet_settings(monkeypatch):
    monkeypatch.setattr(settings, "fernet_key", Fernet.generate_key().decode())


def _ok_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200)))


async def _connect(db_session, user_id, provider: str, key: str = "sk-live") -> None:
    await connections_service.save_connection(
        db_session, user_id=user_id, provider=provider, api_key=key, client=_ok_client()
    )


# --- provider constructors accept a user key without changing no-arg behavior ---


async def test_openai_provider_uses_a_passed_key_even_when_settings_is_blank(monkeypatch):
    # conftest blanks settings.openai_api_key; passing a key must still build.
    provider = OpenAIProvider(api_key="sk-user", model="gpt-6-luna")
    assert provider._client.api_key == "sk-user"
    assert provider._model == "gpt-6-luna"


async def test_build_llm_provider_dispatches_on_name():
    assert isinstance(
        build_llm_provider(provider="openai", api_key="k", model="gpt-6-luna"), OpenAIProvider
    )
    assert isinstance(build_llm_provider(provider="groq", api_key="k", model="m"), GroqProvider)
    assert isinstance(
        build_llm_provider(provider="modelscope", api_key="k", model="m"), ModelScopeProvider
    )
    assert isinstance(build_llm_provider(provider="xai", api_key="k", model="m"), XaiProvider)
    # conftest blanks the platform key: this one was built with the user's.
    claude = build_llm_provider(provider="claude", api_key="sk-user", model="m")
    assert isinstance(claude, ClaudeProvider)
    assert claude._client.api_key == "sk-user"


async def test_build_llm_provider_rejects_an_unknown_name():
    with pytest.raises(LLMError):
        build_llm_provider(provider="nope", api_key="k", model="m")


async def test_resume_parsing_runs_on_the_configured_platform_provider(monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "platform-gemini-key")
    _platform_provider.cache_clear()
    try:
        assert isinstance(get_resume_parse_llm_provider(), GeminiProvider)
    finally:
        _platform_provider.cache_clear()


# --- resolution order ---


async def test_no_assignment_resolves_to_the_platform_default(db_session, monkeypatch):
    default = FakeProvider("default")
    monkeypatch.setattr(llm_resolver, "get_llm_provider", lambda: default)
    user_id = await make_user(db_session, "u@example.com")

    resolved = await llm_resolver.resolve_provider(
        db_session, user_id=user_id, purpose="outreach_draft"
    )

    assert resolved.provider is default
    assert resolved.owns_client is False


async def test_an_assigned_connected_key_resolves_to_the_user_provider(db_session, monkeypatch):
    user_id = await make_user(db_session, "u@example.com")
    await _connect(db_session, user_id, "openai")
    await llm_assignments_db.upsert_assignment(
        db_session,
        user_id=user_id,
        purpose="outreach_draft",
        provider="openai",
        model="gpt-6-luna",
    )
    built = FakeProvider("user")
    monkeypatch.setattr(llm_resolver, "build_llm_provider", lambda **kwargs: built)

    resolved = await llm_resolver.resolve_provider(
        db_session, user_id=user_id, purpose="outreach_draft"
    )

    assert resolved.owns_client is True
    # The user provider is wrapped, not returned raw: a success passes through.
    assert (await resolved.provider.generate_structured("x", Extraction)).name == "user"


async def test_an_assignment_whose_key_was_deleted_falls_back_to_default(db_session, monkeypatch):
    user_id = await make_user(db_session, "u@example.com")
    # Assignment exists, but no connection row -> no key.
    await llm_assignments_db.upsert_assignment(
        db_session,
        user_id=user_id,
        purpose="outreach_draft",
        provider="openai",
        model="gpt-6-luna",
    )
    default = FakeProvider("default")
    monkeypatch.setattr(llm_resolver, "get_llm_provider", lambda: default)

    resolved = await llm_resolver.resolve_provider(
        db_session, user_id=user_id, purpose="outreach_draft"
    )

    assert resolved.provider is default
    assert resolved.owns_client is False


async def test_a_rejected_user_key_raises_a_distinct_error_and_marks_it_invalid(
    db_session, monkeypatch
):
    user_id = await make_user(db_session, "u@example.com")
    await _connect(db_session, user_id, "openai")
    await llm_assignments_db.upsert_assignment(
        db_session,
        user_id=user_id,
        purpose="outreach_draft",
        provider="openai",
        model="gpt-6-luna",
    )
    rejecting = FakeProvider("user", raises=LLMAuthenticationError("bad key"))
    monkeypatch.setattr(llm_resolver, "build_llm_provider", lambda **kwargs: rejecting)

    resolved = await llm_resolver.resolve_provider(
        db_session, user_id=user_id, purpose="outreach_draft"
    )
    with pytest.raises(LLMUserKeyRejectedError) as exc_info:
        await resolved.provider.generate_structured("x", Extraction)

    assert exc_info.value.code == "llm_user_key_rejected"
    [connection] = await connections_service.list_connection_status(db_session, user_id=user_id)
    assert connection.status == "invalid"


async def test_a_key_marked_invalid_keeps_failing_instead_of_using_the_default(
    db_session, monkeypatch
):
    user_id = await make_user(db_session, "u@example.com")
    await _connect(db_session, user_id, "openai")
    await llm_assignments_db.upsert_assignment(
        db_session,
        user_id=user_id,
        purpose="outreach_draft",
        provider="openai",
        model="gpt-6-luna",
    )
    await connections_service.mark_connection_invalid(
        db_session, user_id=user_id, provider="openai"
    )
    monkeypatch.setattr(llm_resolver, "get_llm_provider", lambda: FakeProvider("default"))

    with pytest.raises(LLMUserKeyRejectedError):
        await llm_resolver.resolve_provider(db_session, user_id=user_id, purpose="outreach_draft")


async def test_a_rate_limited_user_key_raises_its_own_error_and_stays_connected(
    db_session, monkeypatch
):
    user_id = await make_user(db_session, "u@example.com")
    await _connect(db_session, user_id, "openai")
    await llm_assignments_db.upsert_assignment(
        db_session,
        user_id=user_id,
        purpose="outreach_draft",
        provider="openai",
        model="gpt-6-luna",
    )
    limited = FakeProvider("user", raises=LLMRateLimitError("slow down"))
    monkeypatch.setattr(llm_resolver, "build_llm_provider", lambda **kwargs: limited)

    resolved = await llm_resolver.resolve_provider(
        db_session, user_id=user_id, purpose="outreach_draft"
    )
    with pytest.raises(LLMUserKeyRateLimitedError) as exc_info:
        await resolved.provider.generate_structured("x", Extraction)

    assert exc_info.value.status_code == 429
    [connection] = await connections_service.list_connection_status(db_session, user_id=user_id)
    assert connection.status == "connected"


async def test_a_refused_request_on_a_user_key_names_the_model(db_session, monkeypatch):
    user_id = await make_user(db_session, "u@example.com")
    await _connect(db_session, user_id, "openai")
    await llm_assignments_db.upsert_assignment(
        db_session, user_id=user_id, purpose="outreach_draft", provider="openai", model="gpt-nope"
    )
    refusing = FakeProvider(
        "user", raises=LLMBadRequestError("rejected", details={"status_code": 404})
    )
    monkeypatch.setattr(llm_resolver, "build_llm_provider", lambda **kwargs: refusing)

    resolved = await llm_resolver.resolve_provider(
        db_session, user_id=user_id, purpose="outreach_draft"
    )
    with pytest.raises(LLMUserRequestRejectedError) as exc_info:
        await resolved.provider.generate_structured("x", Extraction)

    assert "gpt-nope" in exc_info.value.message
    [connection] = await connections_service.list_connection_status(db_session, user_id=user_id)
    assert connection.status == "connected"


async def test_resolution_is_scoped_to_the_caller(db_session, monkeypatch):
    user_a = await make_user(db_session, "a@example.com")
    user_b = await make_user(db_session, "b@example.com")
    await _connect(db_session, user_a, "openai")
    await llm_assignments_db.upsert_assignment(
        db_session, user_id=user_a, purpose="outreach_draft", provider="openai", model="gpt-6-luna"
    )
    default = FakeProvider("default")
    monkeypatch.setattr(llm_resolver, "get_llm_provider", lambda: default)

    # User B has no assignment, so A's assignment must not leak into B's resolve.
    resolved = await llm_resolver.resolve_provider(
        db_session, user_id=user_b, purpose="outreach_draft"
    )

    assert resolved.provider is default


async def test_the_resolved_user_provider_closes_its_client(db_session, monkeypatch):
    user_id = await make_user(db_session, "u@example.com")
    await _connect(db_session, user_id, "openai")
    await llm_assignments_db.upsert_assignment(
        db_session,
        user_id=user_id,
        purpose="outreach_draft",
        provider="openai",
        model="gpt-6-luna",
    )
    built = FakeProvider("user")
    monkeypatch.setattr(llm_resolver, "build_llm_provider", lambda **kwargs: built)

    resolved = await llm_resolver.resolve_provider(
        db_session, user_id=user_id, purpose="outreach_draft"
    )
    await resolved.aclose()

    assert built.closed is True
