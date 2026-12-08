"""AI Discover chips: generation, cleaning, cache and fallbacks. The model and
Redis are fakes; every profile is synthetic."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.llm.base import LLMError
from app.main import app
from app.schemas.discover import ChipOut
from app.services import ai_chips
from app.services import discover_queries as svc
from app.services.profile_chips import ChipInput
from tests.test_profile_chips import make_profile, sourcing_factory

DATA = ChipInput(
    target_roles=["Backend Engineer"],
    skills=["Node.js"],
    location="London, UK",
    work_preference=["remote"],
    regions=["uk"],
)


def suggestion(label: str, filters: dict[str, Any], relevance: str = "best") -> dict[str, Any]:
    return {"label": label, "filters": filters, "reason": "fits you", "relevance": relevance}


def result(*items: dict[str, Any]) -> ai_chips.AiChipsResult:
    return ai_chips.AiChipsResult.model_validate({"chips": list(items)})


class FakeLLM:
    def __init__(self, reply: ai_chips.AiChipsResult | Exception) -> None:
        self.reply = reply
        self.calls: list[str] = []

    async def generate_structured(self, prompt: str, schema: Any) -> Any:
        self.calls.append(prompt)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


class FakeRedis:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}
        self.ttls: dict[str, int] = {}

    async def get(self, key: str) -> str | None:
        return self.store.get(key)

    async def set(self, key: str, value: str, ex: int | None = None) -> None:
        self.store[key] = value
        self.ttls[key] = ex or 0


@pytest.fixture
def redis(monkeypatch) -> FakeRedis:
    fake = FakeRedis()
    monkeypatch.setattr(ai_chips, "get_arq_pool", lambda: fake)
    return fake


def use_llm(monkeypatch, reply) -> FakeLLM:
    llm = FakeLLM(reply)
    monkeypatch.setattr(ai_chips, "get_llm_provider", lambda: llm)
    return llm


GOOD = result(
    suggestion(
        "Remote Node.js roles in London",
        {"keywords": "Node.js", "workplace": "remote", "city": "London"},
    ),
    suggestion(
        "Backend jobs in the UK", {"role_keyword": "backend engineer", "country": ["gb"]}, "good"
    ),
)


async def test_generates_ai_chips_with_clean_filters(monkeypatch):
    use_llm(monkeypatch, GOOD)
    chips = await ai_chips.generate_ai_chips(DATA)
    assert [c.kind for c in chips] == ["ai", "ai"]
    assert chips[0].filters == {"keywords": "node.js", "workplace": "remote", "city": "london"}
    assert chips[1].filters == {"role_keyword": "backend engineer", "country": ["GB"]}
    assert all(c.slug.startswith("p-") for c in chips)


async def test_bad_filters_are_dropped_and_duplicates_removed(monkeypatch):
    use_llm(
        monkeypatch,
        result(
            suggestion("Unknown key", {"salary": "100k"}),
            suggestion("Onsite", {"workplace": "onsite"}),
            suggestion("Bad country", {"country": "United Kingdom"}),
            suggestion("Mixed", {"salary": "1", "city": "Leeds"}),
            suggestion("Same again", {"city": "leeds"}),
            suggestion("   ", {"city": "paris"}),
        ),
    )
    chips = await ai_chips.generate_ai_chips(DATA)
    assert [c.filters for c in chips] == [{"city": "leeds"}]


async def test_long_label_and_reason_are_cut_at_a_word(monkeypatch):
    long_label = (
        "Software Engineer roles featuring TypeScript and Tailwind CSS in worldwide locations"
    )
    long_reason = (
        "Exploratory option highlighting modern frontend approaches relevant to backend engineers"
    )
    item = {**suggestion(long_label, {"city": "leeds"}), "reason": long_reason}
    use_llm(monkeypatch, result(item))
    (chip,) = await ai_chips.generate_ai_chips(DATA)
    assert len(chip.label) <= ai_chips.LABEL_MAX and chip.label.endswith("…")
    assert long_label.startswith(chip.label[:-1])
    assert " " not in chip.label[-2:] and len(chip.reason) <= ai_chips.REASON_MAX
    assert long_reason.startswith(chip.reason[:-1].rstrip())


def test_short_text_is_left_alone():
    assert ai_chips._shorten("  Spring Boot,   remote ", 36) == "Spring Boot, remote"


async def test_prompt_carries_profile_and_no_one_else(monkeypatch):
    llm = use_llm(monkeypatch, GOOD)
    await ai_chips.generate_ai_chips(DATA)
    assert "Node.js" in llm.calls[0] and "London, UK" in llm.calls[0]


async def test_cache_key_changes_with_the_profile():
    other = ChipInput(target_roles=["Designer"], skills=["Node.js"], location="London, UK")
    assert ai_chips._cache_key(DATA) == ai_chips._cache_key(DATA)
    assert ai_chips._cache_key(DATA) != ai_chips._cache_key(other)


async def test_second_call_is_served_from_cache(monkeypatch, redis):
    llm = use_llm(monkeypatch, GOOD)
    first = await ai_chips.get_or_generate(DATA)
    ai_chips._local.clear()  # force the Redis path
    second = await ai_chips.get_or_generate(DATA)
    assert first == second and len(llm.calls) == 1
    assert list(redis.ttls.values()) == [86400]


async def test_works_without_redis_through_the_local_cache(monkeypatch):
    llm = use_llm(monkeypatch, GOOD)
    assert await ai_chips.get_or_generate(DATA)
    assert await ai_chips.get_or_generate(DATA)
    assert len(llm.calls) == 1


async def test_llm_failure_returns_none_and_logs_no_text(monkeypatch, caplog):
    use_llm(monkeypatch, LLMError("secret prompt text Node.js"))
    assert await ai_chips.get_or_generate(DATA) is None
    assert "secret prompt text" not in caplog.text


async def test_timeout_returns_none(monkeypatch):
    class Slow:
        async def generate_structured(self, prompt, schema):
            import asyncio

            await asyncio.sleep(1)

    monkeypatch.setattr(ai_chips, "get_llm_provider", lambda: Slow())
    monkeypatch.setattr(ai_chips.settings, "ai_chips_timeout_seconds", 0.01)
    assert await ai_chips.get_or_generate(DATA) is None


async def test_empty_model_output_returns_none(monkeypatch):
    use_llm(monkeypatch, result(suggestion("x", {"salary": "1"})))
    assert await ai_chips.get_or_generate(DATA) is None


async def test_empty_profile_skips_the_model(monkeypatch):
    llm = use_llm(monkeypatch, GOOD)
    assert await ai_chips.get_or_generate(ChipInput()) is None
    assert llm.calls == []


async def test_corrupt_cache_entry_is_ignored(monkeypatch, redis):
    redis.store[ai_chips._cache_key(DATA)] = "not json"
    use_llm(monkeypatch, GOOD)
    assert await ai_chips.get_or_generate(DATA)


async def test_cached_filters_finds_the_chip_by_slug(monkeypatch, redis):
    use_llm(monkeypatch, GOOD)
    chips = await ai_chips.get_or_generate(DATA)
    assert chips
    assert await ai_chips.cached_filters(DATA, chips[1].slug) == chips[1].filters
    assert await ai_chips.cached_filters(DATA, "p-unknown") is None
    assert await ai_chips.cached_filters(ChipInput(target_roles=["Other"]), chips[0].slug) is None


async def test_list_chips_returns_ai_chips_when_available(db_session, monkeypatch):
    user = await make_profile(db_session, "ai@chips.test", target_roles=["Backend"])

    async def fake(data):
        return [
            ChipOut(
                slug="p-abc",
                label="AI",
                category="profile",
                filters={"city": "x"},
                kind="ai",
                reason="r",
                relevance="best",
            )
        ]

    monkeypatch.setattr(ai_chips, "get_or_generate", fake)
    out = await svc.list_chips(db_session, user, sourcing_factory=sourcing_factory(down=True))
    assert [c.label for c in out.chips] == ["AI"] and out.complete is True


async def test_list_chips_falls_back_to_plain_chips(db_session):
    user = await make_profile(db_session, "plain@chips.test", target_roles=["Backend"])
    out = await svc.list_chips(db_session, user, sourcing_factory=sourcing_factory(down=True))
    assert [c.label for c in out.chips] == ["Backend roles"]


async def test_clicking_an_ai_chip_resolves_through_the_cache(db_session, monkeypatch):
    user = await make_profile(db_session, "click@chips.test", target_roles=["Backend"])
    use_llm(
        monkeypatch,
        result(suggestion("Remote backend", {"role_keyword": "backend", "workplace": "remote"})),
    )
    out = await svc.list_chips(db_session, user, sourcing_factory=sourcing_factory(down=True))
    chip = out.chips[0]
    assert chip.kind == "ai"
    assert await svc.profile_chip_filters(db_session, user, chip.slug) == chip.filters
    other = await make_profile(db_session, "other2@chips.test", target_roles=["Designer"])
    assert await svc.profile_chip_filters(db_session, other, chip.slug) is None


def test_openapi_lists_the_ai_kind():
    kinds = TestClient(app).get("/openapi.json").json()["components"]["schemas"]["ChipOut"]
    assert "ai" in kinds["properties"]["kind"]["enum"]
    assert json.dumps(kinds)
