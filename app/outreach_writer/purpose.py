from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Purpose:
    """What a journey's first message is for: who the sender is to the
    recipient, and what the one small ask looks like."""

    intro: str
    ask_rules: str


GENERIC = Purpose(
    intro=(
        "The sender found this person on a public page and wants a conversation, advice or a "
        "pointer."
    ),
    ask_rules=(
        "Say in one sentence why the sender wants to meet them, using what the sender wants "
        "from the meeting. Ask for one small thing: a short call, a reply, or a pointer to "
        "the right person."
    ),
)

MEET_PEOPLE = GENERIC

FOUNDER = Purpose(
    intro=(
        "The sender is building the product described below and is writing to someone who "
        "may have the problem it solves."
    ),
    ask_rules=(
        "Connect one thing about the recipient to the problem the product solves, in plain "
        "words, without listing features or selling. Ask for one small thing: whether that "
        "problem is theirs, or a short call."
    ),
)

JOB_SEEKER = Purpose(
    intro=(
        "The sender is looking for work and is writing to someone at a company they would "
        "like to work for."
    ),
    ask_rules=(
        "When the facts list one open job, that is the job the sender wants: name it in the "
        "message in plain words, so the reader knows which one it is about. "
        "Connect one concrete thing from the sender's background to something this company "
        "needs (an open role, the tech stack, the challenge listed): one connection made "
        "well, not a list. If the sender's career stories are given, prefer them over recent "
        "work: use at most one, in one sentence naming what they did and its result, in the "
        "story's own words. Pitch to who the recipient is: a founder cares about the "
        "problem, a recruiter about role fit, an engineer about the work itself. Ask for one "
        "small next step: a short call, a reply, or a pointer to the right person."
    ),
)
