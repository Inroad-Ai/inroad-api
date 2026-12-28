"""Sentences a user removed or replaced in drafts, found by plain code."""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher

from app.models.outreach_edit import OutreachEdit

MAX_LEARNED = 3
# record_edit cuts each text here, so its last sentence may be half one.
_CUT_AT = 500
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_MIN_WORDS = 3


@dataclass
class LearnedChange:
    before: str
    after: str | None
    times: int


def _sentences(text: str) -> list[str]:
    parts = [p.strip() for p in _SENTENCE_END.split(text) if p.strip()]
    return parts[:-1] if len(text) >= _CUT_AT else parts


def learned_from(edits: list[OutreachEdit]) -> list[LearnedChange]:
    """Most often first, then newest. `edits` is newest first, so `after` is what
    they wrote last."""
    seen: dict[str, LearnedChange] = {}
    for edit in edits:
        before, after = _sentences(edit.before), _sentences(edit.after)
        matcher = SequenceMatcher(None, before, after, autojunk=False)
        for tag, a, b, c, d in matcher.get_opcodes():
            if tag not in ("replace", "delete"):
                continue
            for n, sentence in enumerate(before[a:b]):
                if len(sentence.split()) < _MIN_WORDS or sentence in after:
                    continue
                if held := seen.get(sentence.casefold()):
                    held.times += 1
                    continue
                new = after[c + n] if tag == "replace" and c + n < d else None
                seen[sentence.casefold()] = LearnedChange(before=sentence, after=new, times=1)
    return sorted(seen.values(), key=lambda item: -item.times)[:MAX_LEARNED]
