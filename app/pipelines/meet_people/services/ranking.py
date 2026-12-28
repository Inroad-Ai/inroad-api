"""The order of the saved people under the user's weights, and the job titles
they leave out. Pure: worked out from stored checks, no model call."""

from __future__ import annotations

import re
from typing import NamedTuple

from app.pipelines.meet_people.schemas.goal import PreviewSignal, Weights
from app.pipelines.meet_people.services.scoring import POINTS

# Not knowing whether someone is open to talk, or whether the user can help
# them, costs a little. It is not a "no".
UNKNOWN_EXTRA = 0.7


class _Part(NamedTuple):
    key: str
    result: str
    share: float


def _parts(breakdown: list[dict], *, open_to_talk: bool, can_help: bool) -> list[_Part]:
    """What was found on each question, and the share of its weight that earns.
    Empty for someone who was never checked."""
    parts = []
    for check in breakdown:
        key, result = str(check.get("criterion")), str(check.get("result"))
        points = POINTS.get(key)
        if points:
            parts.append(_Part(key, result, points.get(result, 0) / points["match"]))
    if not parts:
        return []
    for key, known in (("open_to_talk", open_to_talk), ("can_help", can_help)):
        parts.append(_Part(key, *(("match", 1.0) if known else ("unknown", UNKNOWN_EXTRA))))
    return parts


def _score(weights: Weights, parts: list[_Part], breakdown: list[dict]) -> float:
    total = sum(getattr(weights, p.key) for p in parts)
    if not total:
        return min(100, sum(int(c.get("points") or 0) for c in breakdown))
    return sum(getattr(weights, p.key) * p.share for p in parts) * 100 / total


def rank(
    weights: Weights, breakdown: list[dict], *, open_to_talk: bool, can_help: bool
) -> int | None:
    """0 to 100, higher is better. None for someone who was never checked.
    Role, field, place and subject keep the shares their points give, so the
    default weights keep the order of the fit."""
    parts = _parts(breakdown, open_to_talk=open_to_talk, can_help=can_help)
    return round(_score(weights, parts, breakdown)) if parts else None


def signals(
    before: Weights, after: Weights, breakdown: list[dict], *, open_to_talk: bool, can_help: bool
) -> list[PreviewSignal]:
    """What was found on each question, and what changing its weight did to the
    score: the score now, less the score if only that weight had stayed."""
    parts = _parts(breakdown, open_to_talk=open_to_talk, can_help=can_help)
    score = _score(after, parts, breakdown)
    found = []
    for part in parts:
        kept = after.model_copy(update={part.key: getattr(before, part.key)})
        effect = round(score - _score(kept, parts, breakdown), 1)
        found.append(PreviewSignal(key=part.key, result=part.result, effect=effect))
    return found


def _words(text: str) -> str:
    return " " + " ".join(w.rstrip("s") for w in re.findall(r"[^\W_]+", text.lower())) + " "


def left_out(title: str | None, titles: list[str]) -> bool:
    """Whether the job title holds one of the titles to leave out, as words."""
    if not title or not titles:
        return False
    have = _words(title)
    return any(_words(t).strip() and _words(t) in have for t in titles)
