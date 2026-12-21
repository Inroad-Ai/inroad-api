from __future__ import annotations

from app.outreach_evidence.schemas import EvidencePack, Strength
from app.outreach_writer.schemas import Angle

GUIDE = {
    Angle.work: (
        "Open on the piece of their work named in the fact you chose: say what it is and "
        "one honest thing about why it caught your eye. Then say why you want to talk to them."
    ),
    Angle.pointer: (
        "The facts only point at something they did (a talk, an article, an event). Name it "
        "as something you came across, never claim to have read or watched what is not in "
        "the facts. Then say why you want to talk to them."
    ),
    Angle.intro: (
        "Little is known beyond who they are and where they work. Do not pretend more. "
        "Say plainly what you noticed (their role or organisation), why you picked them, "
        "and keep the message short."
    ),
}


def choose_angle(pack: EvidencePack) -> Angle:
    strongest = max((f.strength for f in pack.facts if f.quotable), default=Strength.generic)
    if strongest is Strength.specific:
        return Angle.work
    if strongest is Strength.pointer:
        return Angle.pointer
    return Angle.intro
