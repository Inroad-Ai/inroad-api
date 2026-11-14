from __future__ import annotations

import re

import pytest

from app.core.career_arc_errors import CareerArcAiUnavailable, CareerArcNotFound
from app.core.career_arc_limits import CHUNK_CHARS
from app.core.llm.base import LLMError, LLMIncompleteResponseError
from app.schemas.career_arc import CareerArcExtraction, RoleContent
from app.services.career_arc_chunks import split_into_chunks
from app.services.career_arc_parse import parse_career_arc_text
from tests.career_arc_builders import FakeProvider, content, one_role_answer, role_content


def _read_markers(text: str, number: int) -> CareerArcExtraction:
    """A stand-in reader: `ROLE <name>` starts a role, `STORY <title>: <result>`
    adds a story to the role most recently named in this section."""
    roles: list[RoleContent] = []
    for line in text.splitlines():
        if line.startswith("ROLE "):
            roles.append(role_content(line[5:].strip()))
        elif line.startswith("STORY "):
            title, _, outcome = line[6:].partition(":")
            if not roles:
                roles.append(role_content(None))
            roles[-1].stories.append(content(title.strip(), outcome=outcome.strip() or None))
    return CareerArcExtraction(roles=roles)


def _long_document(companies: int, stories_each: int) -> str:
    filler = "Some background paragraph that pads the page. " * 30
    parts = ["Summary of a long career."]
    for c in range(companies):
        parts.append(f"ROLE Company {c}")
        for s in range(stories_each):
            parts.append(f"STORY Company {c} story {s}: saved {s + 2} hours")
            parts.append(filler)
            parts.append("")
    return "\n".join(parts)


async def test_a_short_document_is_read_in_one_section():
    provider = FakeProvider(one_role_answer(content("Checkout queue", outcome="Fewer lost orders")))

    result = await parse_career_arc_text("Checkout work", provider=provider)

    assert len(provider.prompts) == 1
    assert "section 1 of 1" in provider.prompts[0]
    assert result.document.roles[0].stories[0].title == "Checkout queue"


async def test_a_long_document_is_read_in_sections_and_comes_back_whole():
    text = _long_document(companies=6, stories_each=7)
    provider = FakeProvider(_read_markers)

    result = await parse_career_arc_text(text, provider=provider)

    assert len(provider.prompts) > 3
    assert len(result.document.roles) == 6
    assert [len(role.stories) for role in result.document.roles] == [7] * 6
    assert result.document.story_count == 42


async def test_sections_are_read_in_order_whatever_order_they_finish():
    text = _long_document(companies=5, stories_each=6)

    result = await parse_career_arc_text(text, provider=FakeProvider(_read_markers))

    assert [role.organization for role in result.document.roles] == [
        f"Company {i}" for i in range(5)
    ]
    titles = [s.title for s in result.document.roles[2].stories]
    assert titles == [f"Company 2 story {i}" for i in range(6)]


async def test_a_story_that_continues_in_the_next_section_stays_with_its_company():
    text = _long_document(companies=1, stories_each=30)

    result = await parse_career_arc_text(text, provider=FakeProvider(_read_markers))

    assert len(result.document.roles) == 1
    assert len(result.document.roles[0].stories) == 30


async def test_progress_is_reported_as_sections_finish():
    text = _long_document(companies=4, stories_each=6)
    seen: list[tuple[str, int, int]] = []

    async def progress(stage: str, done: int, total: int) -> None:
        seen.append((stage, done, total))

    await parse_career_arc_text(text, provider=FakeProvider(_read_markers), on_progress=progress)

    total = len(split_into_chunks(text))
    assert seen[0] == ("extracting", 0, total)
    assert [done for stage, done, _ in seen if stage == "extracting"][-1] == total
    assert seen[-1][0] == "checking"
    assert all(t == total for _, _, t in seen)


async def test_a_section_the_model_cannot_read_is_reported_and_the_rest_are_kept():
    text = _long_document(companies=4, stories_each=6)

    def answer(section: str, number: int):
        return LLMError("boom") if number == 2 else _read_markers(section, number)

    result = await parse_career_arc_text(text, provider=FakeProvider(answer))

    failed = [w for w in result.warnings if w.reason == "section_failed"]
    assert [w.value for w in failed] == ["2"]
    assert result.document.story_count > 0


async def test_when_no_section_can_be_read_the_whole_read_fails():
    text = _long_document(companies=3, stories_each=5)

    with pytest.raises(CareerArcAiUnavailable):
        await parse_career_arc_text(text, provider=FakeProvider(LLMError("boom")))


async def test_a_section_cut_off_by_the_model_is_split_and_read_again():
    text = _long_document(companies=2, stories_each=8)
    attempts: list[int] = []

    def answer(section: str, number: int):
        attempts.append(len(section))
        if len(section) > CHUNK_CHARS // 2 + 2_000 and number == 1:
            return LLMIncompleteResponseError("too long")
        return _read_markers(section, number)

    result = await parse_career_arc_text(text, provider=FakeProvider(answer))

    assert result.document.story_count == 16
    assert not [w for w in result.warnings if w.reason == "section_failed"]


async def test_a_document_with_no_roles_is_a_not_found_error():
    with pytest.raises(CareerArcNotFound):
        await parse_career_arc_text("A recipe", provider=FakeProvider(CareerArcExtraction()))


async def test_numbers_are_checked_against_the_whole_document():
    text = "ROLE Payly\nSTORY Queue: orders fell 4% to 0.2%\n"

    def answer(section: str, number: int):
        return one_role_answer(content("Queue", outcome="Fell 4% and revenue rose 99%."))

    result = await parse_career_arc_text(text, provider=FakeProvider(answer))

    assert [(w.field, w.value) for w in result.warnings] == [("outcome", "99%")]


async def test_the_big_picture_survives_a_long_read():
    text = _long_document(companies=3, stories_each=6)

    def answer(section: str, number: int):
        extraction = _read_markers(section, number)
        if number == 1:
            extraction.story = "Backend engineer."
            extraction.themes = ["Measure first"]
        if number == len(split_into_chunks(text)):
            extraction.themes = ["measure first", "Fail on purpose"]
            extraction.looking_for = "A small remote team"
        return extraction

    document = (await parse_career_arc_text(text, provider=FakeProvider(answer))).document

    assert document.story == "Backend engineer."
    assert document.themes == ["Measure first", "Fail on purpose"]
    assert document.looking_for == "A small remote team"


async def test_the_section_text_reaches_the_model_with_its_position():
    text = _long_document(companies=3, stories_each=6)
    provider = FakeProvider(_read_markers)

    await parse_career_arc_text(text, provider=provider)

    assert re.search(r"section 1 of \d+ of a longer career document", provider.prompts[0])
    assert "ROLE Company 0" in provider.prompts[0]
