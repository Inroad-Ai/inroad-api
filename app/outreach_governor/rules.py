from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

# Days to wait before follow-up 1, 2, 3: gaps grow, the last one repeats.
GAP_DAYS = (4, 7, 7)


class Mailbox(StrEnum):
    healthy = "healthy"
    strained = "strained"
    paused = "paused"


class Action(StrEnum):
    draft = "draft"
    wait = "wait"
    stop = "stop"


@dataclass(frozen=True)
class Decision:
    action: Action
    reason: str
    earliest: datetime | None = None


def next_step(
    *,
    replied: bool,
    closed: bool,
    bounced: bool,
    follow_ups_sent: int,
    last_sent_at: datetime,
    strong_facts: int,
    user_limit: int,
    ceiling: int,
    mailbox: Mailbox,
    now: datetime,
) -> Decision:
    """Whether a follow-up to this person is worth drafting now, and why not.

    The first message uses one strong fact, so each follow-up needs another:
    a person with two strong facts can get one follow-up, with one fact none.
    A strained mailbox (a recent bounce) takes one follow-up away from
    everyone; a paused one stops them all. `ceiling` is the hard safety cap."""
    if replied:
        return Decision(Action.stop, "replied")
    if bounced:
        return Decision(Action.stop, "bounced")
    if closed:
        return Decision(Action.stop, "closed")
    if mailbox is Mailbox.paused:
        return Decision(Action.stop, "mailbox_paused")

    by_material = max(strong_facts - 1, 0)
    allowed = min(user_limit, ceiling, by_material)
    if mailbox is Mailbox.strained:
        allowed = max(allowed - 1, 0)
    if follow_ups_sent >= allowed:
        if follow_ups_sent >= min(user_limit, ceiling):
            return Decision(Action.stop, "limit_reached")
        if follow_ups_sent >= by_material:
            return Decision(Action.stop, "no_new_material")
        return Decision(Action.stop, "mailbox_strained")

    earliest = last_sent_at + timedelta(days=GAP_DAYS[min(follow_ups_sent, len(GAP_DAYS) - 1)])
    if now < earliest:
        return Decision(Action.wait, "too_soon", earliest)
    return Decision(Action.draft, "due", earliest)
