from __future__ import annotations

import re
from collections.abc import Iterable

from app.core.career_arc_limits import NUMBER_CHECKED_FIELDS, ROLE_NUMBER_CHECKED_FIELDS
from app.schemas.career_arc import CareerArcRole, CareerArcStory, ParseWarning

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*%?")


def _normalize(number: str) -> str:
    return number.replace(",", "")


def _source_numbers(source_text: str) -> set[str]:
    return {_normalize(match) for match in _NUMBER.findall(source_text)}


def _supported(number: str, source_numbers: set[str]) -> bool:
    return number in source_numbers or number.rstrip("%") in source_numbers


def _warnings(
    item_id, item, fields: tuple[str, ...], source_numbers: set[str]
) -> list[ParseWarning]:
    warnings = []
    for field in fields:
        text = getattr(item, field)
        if not text:
            continue
        unsupported = dict.fromkeys(
            number
            for number in map(_normalize, _NUMBER.findall(text))
            if not _supported(number, source_numbers)
        )
        warnings.extend(
            ParseWarning(item_id=item_id, field=field, reason="number_not_in_source", value=number)
            for number in unsupported
        )
    return warnings


def find_unsupported_numbers(
    stories: Iterable[CareerArcStory], source_text: str
) -> list[ParseWarning]:
    """Numbers the model wrote that the document never contained. Compared
    against the document, not against the truth: a wrong number the user
    wrote is not ours to catch."""
    source_numbers = _source_numbers(source_text)
    return [
        warning
        for story in stories
        for warning in _warnings(story.id, story, NUMBER_CHECKED_FIELDS, source_numbers)
    ]


def find_unsupported_role_numbers(
    roles: Iterable[CareerArcRole], source_text: str
) -> list[ParseWarning]:
    source_numbers = _source_numbers(source_text)
    return [
        warning
        for role in roles
        for warning in _warnings(role.id, role, ROLE_NUMBER_CHECKED_FIELDS, source_numbers)
    ]
