"""Builders and fakes shared by the career arc tests."""

from __future__ import annotations

import re
import uuid
from typing import Any

from app.core.llm.base import BaseLLMProvider, SchemaT
from app.schemas.career_arc import (
    CareerArcDocument,
    CareerArcExtraction,
    CareerArcRecognition,
    CareerArcRole,
    CareerArcStory,
    CareerArcStrength,
    RoleContent,
    StoryContent,
)


def story(title: str = "Checkout queue", **fields: Any) -> CareerArcStory:
    values = {"id": uuid.uuid4(), "source": "uploaded", "title": title, **fields}
    return CareerArcStory(**values)


def role(organization: str | None = "Payly", *stories: CareerArcStory, **fields: Any):
    return CareerArcRole(
        id=uuid.uuid4(), organization=organization, stories=list(stories), **fields
    )


def strength(
    skill: str = "Mentoring", *evidence: CareerArcStory, **fields: Any
) -> CareerArcStrength:
    return CareerArcStrength(
        id=uuid.uuid4(), skill=skill, evidence=[item.id for item in evidence], **fields
    )


def recognition(title: str = "ICPC Asia Topi", **fields: Any) -> CareerArcRecognition:
    return CareerArcRecognition(id=uuid.uuid4(), title=title, **fields)


def document(*roles: CareerArcRole, **fields: Any) -> CareerArcDocument:
    return CareerArcDocument(roles=list(roles), **fields)


def content(title: str = "Checkout queue", **fields: Any) -> StoryContent:
    return StoryContent(title=title, **fields)


def role_content(organization: str | None, *stories: StoryContent, **fields: Any) -> RoleContent:
    return RoleContent(organization=organization, stories=list(stories), **fields)


class FakeProvider(BaseLLMProvider):
    """Answers each section with `answer(section_text, number)`, or raises it."""

    def __init__(self, answer) -> None:
        self.answer = answer
        self.prompts: list[str] = []

    async def generate_structured(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        self.prompts.append(prompt)
        number = int(re.search(r"section (\d+) of", prompt).group(1))
        text = prompt.split("Section:\n", 1)[1]
        result = self.answer(text, number) if callable(self.answer) else self.answer
        if isinstance(result, Exception):
            raise result
        return result


def one_role_answer(*stories: StoryContent, organization: str = "Payly") -> CareerArcExtraction:
    return CareerArcExtraction(roles=[role_content(organization, *stories)])


class FakeRedis:
    """Just the commands the career arc runs use."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.enqueued: list[tuple[str, tuple]] = []

    async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
        if nx and key in self.values:
            return False
        self.values[key] = value
        return True

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def delete(self, key: str) -> None:
        self.values.pop(key, None)

    async def hset(self, key: str, mapping: dict[str, Any]) -> None:
        self.hashes.setdefault(key, {}).update({k: str(v) for k, v in mapping.items()})

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    async def expire(self, key: str, seconds: int) -> None:
        return None

    async def enqueue_job(self, function: str, *args: Any, **kwargs: Any) -> None:
        self.enqueued.append((function, args))
