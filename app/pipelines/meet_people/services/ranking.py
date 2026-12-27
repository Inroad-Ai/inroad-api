"""The order of the saved people under the user's weights, and the job titles
they leave out. Pure: worked out from stored checks, no model call."""

from __future__ import annotations

import re

from app.pipelines.meet_people.schemas.goal import Weights
from app.pipelines.meet_people.services.scoring import POINTS

# Not knowing whether someone is open to talk, or whether the user can help
# them, costs a little. It is not a "no".
UNKNOWN_EXTRA = 0.7


def rank(
    weights: Weights, breakdown: list[dict], *, open_to_talk: bool, can_help: bool
) -> int | None:
    """0 to 100, higher is better. None for someone who was never checked.
    Role, field, place and subject keep the shares their points give, so the
    default weights keep the order of the fit."""
    parts: list[tuple[int, float]] = []
    for check in breakdown:
        points = POINTS.get(str(check.get("criterion")))
        if points:
            share = points.get(str(check.get("result")), 0) / points["match"]
            parts.append((getattr(weights, check["criterion"]), share))
    if not parts:
        return None
    parts.append((weights.open_to_talk, 1.0 if open_to_talk else UNKNOWN_EXTRA))
    parts.append((weights.can_help, 1.0 if can_help else UNKNOWN_EXTRA))
    total = sum(w for w, _ in parts)
    if not total:
        return min(100, sum(int(c.get("points") or 0) for c in breakdown))
    return round(sum(w * share for w, share in parts) * 100 / total)


def _words(text: str) -> str:
    return " " + " ".join(w.rstrip("s") for w in re.findall(r"[^\W_]+", text.lower())) + " "


def left_out(title: str | None, titles: list[str]) -> bool:
    """Whether the job title holds one of the titles to leave out, as words."""
    if not title or not titles:
        return False
    have = _words(title)
    return any(_words(t).strip() and _words(t) in have for t in titles)
