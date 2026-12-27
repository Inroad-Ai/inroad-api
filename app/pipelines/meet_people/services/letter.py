"""A message apart from what is put around it: the greeting, the sign off and
the fixed opt out line. A model only ever rewrites what is in between."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.services import outreach as outreach_service

# On its own line, or at the start of the first one up to its comma.
_GREETING = re.compile(
    r"^((?:hi|hello|hey|dear)\b(?:(?:dr|mr|mrs|ms|prof)\.|[^\n,.?!:]){0,60}(?:[,:]|(?=\n|$)))(\s*)",
    re.IGNORECASE,
)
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
    # What stands between the greeting and the text.
    gap: str = "\n\n"

    def with_body(self, body: str) -> str:
        """The same shape around a new middle, the opt out line once."""
        opening = self.greeting + self.gap if self.greeting else ""
        text = "\n\n".join(filter(None, [opening + body.strip(), self.sign_off]))
        return outreach_service.with_opt_out(text)


def parts(text: str) -> Letter:
    text = text.replace("\r\n", "\n")
    line = outreach_service.OPT_OUT_LINE
    text = text.replace(line, "").strip()
    greeting, gap = "", "\n\n"
    if found := _GREETING.match(text):
        greeting, gap = found.group(1), found.group(2) or gap
        text = text[found.end() :]
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    sign_off = blocks.pop() if blocks and _SIGN_OFF.match(blocks[-1]) else ""
    return Letter(greeting, "\n\n".join(blocks), sign_off, gap)
