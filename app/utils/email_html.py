"""Turning a plain-text outreach body into the HTML half of an email.

Drafts are stored and edited as plain text - a textarea is what the contact
page gives the user, and storing markup would mean editing markup. The
greeting and the sign-off are recognised by what they say rather than by
where they sit, so an edited draft that no longer has either just renders
without bold instead of emphasising an arbitrary line.
"""

from __future__ import annotations

import re
from html import escape

_GREETING = re.compile(r"^(hi|hello|hey|dear)\b", re.IGNORECASE)
_CLOSING = re.compile(
    r"^(regards|best regards|kind regards|best|thanks|sincerely|cheers)\b[,.]?$", re.IGNORECASE
)


def _bold(line: str) -> str:
    return f"<strong>{escape(line)}</strong>"


def _sign_off_index(lines: list[str]) -> int | None:
    """Index of the closing line ('Regards,'), searched from the end: a body
    can legitimately contain the word 'thanks' mid-sentence, and only the
    last one can be the sign-off."""
    for index in range(len(lines) - 1, -1, -1):
        if _CLOSING.match(lines[index].strip()):
            return index
    return None


def to_html(body: str) -> str:
    """Blank-line-separated paragraphs become <p>, single newlines <br>. The
    greeting line and everything from the sign-off onward are bold."""
    lines = body.replace("\r\n", "\n").split("\n")
    sign_off = _sign_off_index(lines)

    rendered: list[str] = []
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            rendered.append("")
            continue
        emphasise = (index == 0 and _GREETING.match(stripped)) or (
            sign_off is not None and index >= sign_off
        )
        rendered.append(_bold(stripped) if emphasise else escape(stripped))

    paragraphs = []
    current: list[str] = []
    for line in rendered:
        if line:
            current.append(line)
            continue
        if current:
            paragraphs.append("<br>".join(current))
            current = []
    if current:
        paragraphs.append("<br>".join(current))

    return "\n".join(f"<p>{paragraph}</p>" for paragraph in paragraphs)
