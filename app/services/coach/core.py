"""The shared profile coach. A pipeline registers a manifest: what it learned from
its last run (signals) and which profile facts it works better with (wants). The
coach ranks them into a short list of changes the person can make, each with the
profile action that does it."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from app.pipelines.state import ProfileSnapshot

MAX_NUDGES = 4


@dataclass(frozen=True)
class Candidate:
    text: str
    action: str
    weight: int = 0


@dataclass(frozen=True)
class Want:
    action: str
    text: str
    missing: Callable[[ProfileSnapshot], bool]


@dataclass(frozen=True)
class Manifest:
    pipeline: str
    wants: tuple[Want, ...]
    signals: Callable[[ProfileSnapshot, dict[str, int]], list[Candidate]]


def advise(
    manifest: Manifest,
    profile: ProfileSnapshot,
    observed: dict[str, int],
    *,
    limit: int = MAX_NUDGES,
) -> list[Candidate]:
    """What the last run saw comes first, biggest first, then missing profile
    facts in the manifest's order. One nudge per action."""
    found = sorted(manifest.signals(profile, observed), key=lambda c: -c.weight)
    gaps = [Candidate(w.text, w.action) for w in manifest.wants if w.missing(profile)]
    out: list[Candidate] = []
    seen: set[str] = set()
    for candidate in [*found, *gaps]:
        if candidate.action not in seen:
            seen.add(candidate.action)
            out.append(candidate)
    return out[:limit]
