from __future__ import annotations

from app.outreach_evidence.schemas import EvidenceStatus, Fact, Strength

# GitHub profile quotes list the person's top repositories after this label.
_GITHUB_WORK_MARKER = "Repositories:"
_TALK_KINDS = frozenset({"event", "article"})


def source_strength(kind: str, quote: str) -> Strength:
    """How much a page's quote lets a writer say about the person's work."""
    if kind == "github":
        return Strength.specific if _GITHUB_WORK_MARKER in quote else Strength.generic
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
