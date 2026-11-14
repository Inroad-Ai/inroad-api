from __future__ import annotations

import re

from app.core.career_arc_limits import NON_TECHNICAL_KINDS
from app.schemas.career_arc import (
    CareerArcDocument,
    CareerArcRole,
    CareerArcStory,
    CareerArcStrength,
)

_WORD = re.compile(r"[a-z0-9][a-z0-9+#.\-]*[a-z0-9+#]|[a-z0-9]")
_STOP_WORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "has",
        "have",
        "in",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "was",
        "we",
        "with",
        "our",
        "your",
        "their",
        "they",
        "which",
        "who",
        "will",
        "can",
        "not",
        "but",
        "all",
        "any",
        "new",
        "more",
        "most",
        "also",
        "into",
        "over",
        "than",
        "then",
        "them",
        "these",
        "those",
        "about",
        "how",
        "what",
        "when",
        "where",
        "why",
        "use",
        "used",
        "using",
        "built",
        "build",
    ]
)
_MIN_WORD_LENGTH = 3
# A non-technical story needs this much overlap with the company to take a slot
# on its own merit, or the company text must carry one of the cues below.
_NON_TECH_MIN_OVERLAP = 2
_NON_TECH_CUES = frozenset(
    [
        "mentor",
        "mentoring",
        "mentors",
        "teach",
        "teaching",
        "teacher",
        "lead",
        "leader",
        "leadership",
        "manager",
        "management",
        "community",
        "volunteer",
        "volunteering",
        "nonprofit",
        "mission",
        "culture",
        "people",
        "team",
        "teams",
        "open-source",
        "organizer",
        "organise",
        "organize",
        "speaker",
        "speaking",
        "education",
        "students",
    ]
)


def words(text: str) -> set[str]:
    return {
        word
        for word in _WORD.findall(text.lower())
        if len(word) >= _MIN_WORD_LENGTH and word not in _STOP_WORDS
    }


def _scored(
    document: CareerArcDocument, context: str
) -> list[tuple[int, CareerArcRole, CareerArcStory]]:
    """Every story open to outreach with the number of words it shares with the
    company text, best first. Featured stories win ties, then document order."""
    wanted = words(context)
    scored = []
    index = 0
    for owner in document.roles:
        for story in owner.stories:
            index += 1
            if not story.use_in_outreach:
                continue
            searchable = " ".join(
                [
                    story.title,
                    *story.skills,
                    *owner.stack,
                    story.actions or "",
                    story.situation or "",
                ]
            )
            overlap = len(words(searchable) & wanted)
            scored.append((-(overlap + (1 if story.featured else 0)), index, overlap, owner, story))
    scored.sort(key=lambda item: item[:2])
    return [(overlap, owner, story) for _, _, overlap, owner, story in scored]


def rank_stories(
    document: CareerArcDocument, context: str, *, limit: int
) -> list[tuple[CareerArcRole, CareerArcStory]]:
    """The stories most worth telling this company: those that share the most
    words with what the company says about itself. A story that shares none is
    not returned, so an unrelated company gets no story rather than a filler."""
    matches = [(owner, story) for overlap, owner, story in _scored(document, context) if overlap]
    return matches[:limit]


def choose_stories(
    document: CareerArcDocument, context: str, *, limit: int
) -> list[tuple[CareerArcRole, CareerArcStory]]:
    """Technical stories that match lead. One non-technical story may take a
    slot, only when the company text points at it (shared words, or a cue such
    as mentoring or community)."""
    scored = _scored(document, context)
    technical = [
        (owner, story)
        for overlap, owner, story in scored
        if overlap and owner.kind not in NON_TECHNICAL_KINDS
    ]
    other = [(owner, story) for _, owner, story in scored if owner.kind in NON_TECHNICAL_KINDS]
    chosen = technical[:limit]
    if other and _points_at(other[0], context):
        chosen = [*technical[: max(limit - 1, 0)], other[0]]
    return chosen


def strengths_proved_by(
    document: CareerArcDocument, stories: list[CareerArcStory]
) -> list[CareerArcStrength]:
    chosen = {story.id for story in stories}
    return [
        strength
        for strength in document.strengths
        if strength.source != "suggested" and chosen & set(strength.evidence)
    ]


def _points_at(pair: tuple[CareerArcRole, CareerArcStory], context: str) -> bool:
    role, story = pair
    wanted = words(context)
    searchable = words(
        " ".join([story.title, role.cause or "", role.overview or "", *story.skills])
    )
    return len(searchable & wanted) >= _NON_TECH_MIN_OVERLAP or bool(wanted & _NON_TECH_CUES)
