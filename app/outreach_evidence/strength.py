from __future__ import annotations

from app.outreach_evidence.schemas import EvidenceStatus, Fact, Strength

_TALK_KINDS = frozenset({"event", "article"})


def source_strength(kind: str) -> Strength:
    """How much a source lets a writer say about the person's work. Only the
    source kind decides: a page's own words never raise it. Sourcing keeps a
    GitHub profile only when it shows recent repositories."""
    if kind == "github":
        return Strength.specific
    if kind in _TALK_KINDS:
        return Strength.pointer
    return Strength.generic


def pack_status(facts: list[Fact]) -> EvidenceStatus:
    """Only facts that can be stated to the recipient count: the sender's own
    reasoning never makes a draft ready."""
    strongest = max((f.strength for f in facts if f.quotable), default=None)
    if strongest is None:
        return EvidenceStatus.needs_context
    if strongest >= Strength.pointer:
        return EvidenceStatus.ready
    return EvidenceStatus.thin
