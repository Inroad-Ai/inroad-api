"""needs_translation and translate_homepage_to_english: the provider itself
is mocked at the BaseLLMProvider boundary, same as synthesis and resume
parsing - there's no HTTP layer here to fake instead."""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from app.core.llm.base import BaseLLMProvider, SchemaT
from app.schemas.dossier import HomepageResult
from app.services.homepage import (
    _EnglishHomepageText,
    needs_translation,
    translate_homepage_to_english,
)

class FakeProvider(BaseLLMProvider):
    def __init__(self, result: BaseModel) -> None:
        self._result = result
        self.prompts: list[str] = []

    async def generate_structured(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        self.prompts.append(prompt)
        return self._result


def _homepage(**overrides) -> HomepageResult:
    values = {
        "url": "https://hala.com/",
        "final_url": "https://hala.com/",
        "status_code": 200,
        "title": "حساب بنكي متكامل",
        "description": None,
        "headings": ["المنتجات"],
        "word_count": 40,
    }
    values.update(overrides)
    return HomepageResult(**values)


def test_needs_translation_true_for_arabic_title():
    assert needs_translation(_homepage()) is True


def test_needs_translation_false_for_english_title():
    homepage = _homepage(title="Hala", description="The leading solution", headings=["Products"])
    assert needs_translation(homepage) is False


def test_needs_translation_false_with_nothing_scraped():
    homepage = _homepage(title=None, description=None, headings=[])
    assert needs_translation(homepage) is False


async def test_translate_replaces_title_description_and_headings():
    homepage = _homepage(description="وصف")
    provider = FakeProvider(
        _EnglishHomepageText(
            title="Integrated bank account",
            description="Description",
            headings=["Products"],
        )
    )

    result = await translate_homepage_to_english(homepage, provider)

    assert result.title == "Integrated bank account"
    assert result.description == "Description"
    assert result.headings == ["Products"]
    # Everything else passes through untouched.
    assert result.url == homepage.url
    assert result.word_count == homepage.word_count


async def test_translate_falls_back_to_original_on_empty_model_fields():
    homepage = _homepage()
    provider = FakeProvider(_EnglishHomepageText())

    result = await translate_homepage_to_english(homepage, provider)

    assert result.title == homepage.title
    assert result.headings == homepage.headings
