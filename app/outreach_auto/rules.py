from __future__ import annotations

from app.outreach_evidence.schemas import Strength

# A new account approves this many messages by hand before any goes out
# unseen, so a fresh Gmail connection never starts by mailing strangers.
MIN_OWN_APPROVALS = 5
TRUSTED_ADDRESSES = frozenset({"verified", "published"})


def refusal(
    *,
    sequence_index: int,
    strongest: Strength | None,
    email_status: str | None,
    warnings: list[str],
    own_approvals: int,
    follow_ups_automatic: bool = False,
) -> str | None:
    """Why this draft is not sent automatically, or None when it may be.
    Every reason is a plain code the person can read in the log."""
    if sequence_index != 0 and not follow_ups_automatic:
        return "follow_ups_stay_manual"
    if strongest is None or strongest < Strength.specific:
        return "evidence_not_strong_enough"
    if email_status not in TRUSTED_ADDRESSES:
        return "address_not_verified"
    if warnings:
        return "draft_needs_a_look"
    if own_approvals < MIN_OWN_APPROVALS:
        return "new_account_approves_first"
    return None
