"""A message apart from what is put around it: the greeting, the sign off and
the fixed opt out line. A model only ever rewrites what is in between."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.services import outreach as outreach_service

_GREETING = re.compile(r"^(?:hi|hello|hey|dear)\b[^\n.?!]{0,60}[,:]?$", re.IGNORECASE)
_SIGN_OFF = re.compile(
    r"^(?:(?:best|warm|kind)\s+regards|regards|best|thanks|thank you|many thanks|cheers"
    r"|sincerely|all the best)\s*[,.]?(?:\n[^\n]{0,60}){0,3}$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Letter:
    greeting: str
    body: str
    sign_off: str

    def with_body(self, body: str) -> str:
        """The same shape around a new middle, the opt out line once."""
        text = "\n\n".join(filter(None, [self.greeting, body.strip(), self.sign_off]))
        return outreach_service.with_opt_out(text)


def parts(text: str) -> Letter:
    text = text.replace("\r\n", "\n")
    line = outreach_service.OPT_OUT_LINE
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text.replace(line, "")) if b.strip()]
    greeting = blocks.pop(0) if blocks and _GREETING.match(blocks[0]) else ""
    sign_off = blocks.pop() if blocks and _SIGN_OFF.match(blocks[-1]) else ""
    return Letter(greeting, "\n\n".join(blocks), sign_off)
