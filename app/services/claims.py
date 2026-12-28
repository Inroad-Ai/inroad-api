"""Sentences a model likes to invent that the number and name check cannot
see: a relation the user never had ("I have been following your work"), the
user's own field given to the other person, and a line telling the reader not
to write. A plain check, not a proof."""

from __future__ import annotations

import re

# The same list, in words, for the prompts.
FORBIDDEN = (
    "Never claim the user followed or follows their work, is a fan, has read, seen, watched "
    "or heard something of theirs, has met or spoken with them, or admires them, unless a "
    "fact says exactly that. Never give the user's own field, product or customers to the "
    "other person, or theirs to the user."
)

_CLAIMS = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\b(?:i(?:['’]ve|['’]m| have| am| was| had)?|we(?:['’]ve| have)?|have|having)\s+"
        r"(?:(?:\w+ly|also|long|always)\s+)*(?:been\s+)?(?:\w+ly\s+)?"
        r"(follow(?:ed|ing)?|read(?:ing)?|heard|saw|seen|watch(?:ed|ing)?|met|spoken?|talked"
        r"|admir\w*|enjoy(?:ed|ing)|lov(?:ed|ing)|keeping an eye|c[ao]me across)\b",
        r"\b(admir\w+|enjoyed|loved)\s+(?:reading\b|your\b|their\b|his\b|her\b)",
        r"\b(?:a|an)\s+(?:(?:big|huge|great|long[- ]?time)\s+)?(fan)\b",
        r"\b(inspir|impress)(?:ed|es|ing)?\s+(?:me\b|by\b)",
        r"\b(?:great|good|nice)\s+(meeting|talking|speaking)\b",
    )
]
# One name for the forms of a verb, so "heard" is backed by a fact that says "heard".
_STEMS = (
    ("follow", "follow"), ("keeping", "follow"), ("read", "read"), ("hear", "hear"),
    ("saw", "see"), ("seen", "see"), ("came", "see"), ("come", "see"), ("watch", "watch"),
    ("meet", "meet"), ("met", "meet"), ("spoke", "talk"), ("speak", "talk"), ("talk", "talk"),
    ("admir", "admire"), ("enjoy", "enjoy"), ("lov", "love"), ("fan", "fan"),
    ("inspir", "inspire"), ("impress", "impress"),
)  # fmt: skip

_TELLS_NOT = re.compile(
    r"\b(?:do not|don['’]t|please (?:do not|don['’]t|stop)|never)\s+"
    r"(?:write|writing|reply|respond|contact|contacting|message|messaging|email)"
    r"|\bstop (?:writing|contacting|emailing|messaging)\b|\bunsubscribe\b",
    re.IGNORECASE,
)
_OWN_OPT_OUT = re.compile(
    r"\b(?:won['’]t|will not)\s+(?:write|contact|message|email|bother)\b"
    r"|\bopt(?:ing)? out\b|\bif (?:this|it) is(?: not|n['’]t) (?:relevant|for you|of interest)\b",
    re.IGNORECASE,
)

_WORD = re.compile(r"[^\W\d_]{3,}")
_POSSESSIVE = r"\b(?:their|his|her|your{names})\s+((?:[\w-]+[ \t]+){{0,2}}[\w-]+)"
# Them as the one doing something, up to what they are said to do it to.
_DOES = (
    r"\b(?:they|he|she{names})\s+(?:(?:would|will|can|could|has|have|had|is|are|was|first|now"
    r"|currently|actually)\s+)*"
    r"(?:sell|sold|buil[dt]|make|made|run|ran|serve|offer|develop|market|price|ship|grow|grew"
    r"|use|target|approach|work|reach|hire|design|manage|found|start|win|get|got|do|does|did)"
    r"(?:s|es|d|ed|ing|ning)?\b([^.;?!]*)"
)
# Ends the thing that is owned.
_ENDS = frozenset("of for in at on about and or to with from is are was be".split())  # noqa: SIM905
# Words anyone's work has, so sharing one says nothing about a mix up.
_ANYONE = frozenset(
    """the you your they them their her his work company team product project experience
    approach job role advice time day week software tool business customer sales market
    startup industry call meeting plan thing story problem idea way view side first next
    own new one two what how who why when where thoughts question questions""".split()  # noqa: SIM905
)


def _stems(text: str) -> set[str]:
    found = set()
    for pattern in _CLAIMS:
        for match in pattern.finditer(text):
            word = match.group(1).lower()
            found.add(next((stem for start, stem in _STEMS if word.startswith(start)), word))
    return found


def invented(text: str, facts: list[str]) -> list[str]:
    """The relations `text` claims that no fact states."""
    return sorted(_stems(text) - _stems(". ".join(facts)))


def tells_not_to_write(text: str) -> bool:
    return _TELLS_NOT.search(text) is not None


def opts_out(text: str) -> bool:
    """An opt out sentence of the model's own, or one telling them not to write."""
    return tells_not_to_write(text) or _OWN_OPT_OUT.search(text) is not None


def _words(text: str) -> set[str]:
    return {w.rstrip("s") for w in _WORD.findall(text.lower())}


def given_to_them(
    text: str, *, mine: list[str], theirs: list[str], name: str, written: str = ""
) -> list[str]:
    """What `text` calls the other person's that only the user's facts know:
    "their heat pump software" or "how Dev sells to heat pump installers" when
    heat pumps are the user's. A phrase the
    user already wrote themselves (`written`) is left to them."""
    first = name.split()[0] if name.split() else ""
    people = [re.escape(n) for n in (name, first) if n]
    names = "".join(f"|{n}['’]s" for n in people)
    only_mine = _words(" ".join(mine)) - _words(" ".join(theirs)) - _words(" ".join(_ANYONE))
    found = []
    for match in re.finditer(_POSSESSIVE.format(names=names), text, re.IGNORECASE):
        owned: list[str] = []
        for word in match.group(1).split():
            if word.lower() in _ENDS:
                break
            owned.append(word)
        if _words(" ".join(owned)) & only_mine and match.group().lower() not in written.lower():
            found.append(match.group())
    subjects = "".join(f"|{n}" for n in people)
    for match in re.finditer(_DOES.format(names=subjects), text, re.IGNORECASE):
        if _words(match.group(1)) & only_mine and match.group().lower() not in written.lower():
            found.append(match.group())
    return found
