"""Numbers and names a model wrote that nothing we know holds. A plain check,
not a proof: it catches invented years, counts, employers and places."""

from __future__ import annotations

import re

_DIGITS = re.compile(r"\d+")
_WORD = re.compile(r"[^\W\d_][\w'’&+#-]*")
_SENTENCE_END = re.compile(r"[.!?:;\n]\s*$|^\s*$|[\"“(-]\s*$")
_NUMBERS = {
    "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7",
    "eight": "8", "nine": "9", "ten": "10", "eleven": "11", "twelve": "12",
    "fifteen": "15", "twenty": "20", "thirty": "30", "forty": "40", "fifty": "50",
    "hundred": "100", "thousand": "1000", "million": "1000000", "decade": "10",
    "decades": "10", "dozen": "12", "dozens": "12",
}  # fmt: skip
# Words that are capitalised without naming anything.
_PLAIN = frozenset(
    """i i'm i've i'd i'll my me we our us you your the a an and or but so also now today
    currently recently lately right before after over since at in on for with from as to of
    by about here there it its this that these those what how why when where who which if
    would could can do does are is am have has had been being was were will want work build
    happy glad nice great good yes no sure please let looking outside most some any ask tell
    share mention bring say keep start open listen hi hello thanks thank they their them
    he she his her one more next first then not just really very learn meet""".split()  # noqa: SIM905 - reads better as text
)


def _norm(word: str) -> str:
    word = word.casefold().replace("’", "'").rstrip("'-&")
    return word[:-2] if word.endswith("'s") else word


def _known(word: str, have: set[str]) -> bool:
    if word in have:
        return True
    # "Pakistani" from "Pakistan", "sensor" from "sensors".
    return len(word) >= 5 and any(
        len(h) >= 5 and (word.startswith(h) or h.startswith(word)) for h in have
    )


def unsupported(text: str, facts: list[str]) -> list[str]:
    """The numbers and names in `text` that are in none of the facts."""
    corpus = " ".join(facts)
    have = {_norm(w) for w in _WORD.findall(corpus)}
    digits = set(_DIGITS.findall(corpus))
    missing = [n for n in _DIGITS.findall(text) if n not in digits]
    for match in _WORD.finditer(text):
        raw, word = match.group(), _norm(match.group())
        if word in _NUMBERS:
            if word not in have and _NUMBERS[word] not in digits:
                missing.append(raw)
            continue
        if not raw[0].isupper() or word in _PLAIN or _known(word, have):
            continue
        opens = _SENTENCE_END.search(text[: match.start()]) is not None
        if opens and word.endswith(("ing", "ly", "ed")):
            continue
        missing.append(raw)
    return missing


def unsupported_phrase(text: str, facts: list[str]) -> list[str]:
    """For a short line such as "Advice on hiring": its first word is
    capitalised because it starts the line, not because it names something."""
    return unsupported(text[:1].lower() + text[1:], facts)
