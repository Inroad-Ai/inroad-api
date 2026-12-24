"""Search warnings from sourcing and the matching pipeline, in words for the user.

Every note says what happened and that a short or empty list is not proof that
nothing exists. Warning text from outside is never shown as it came."""

import re

# Written by the pipeline nodes; defined here so the wording of each note sits beside it.
DISCOVERY_FAILED_WARNING = "The live company search failed; these come from saved openings only."
WIDER_SEARCH_FAILED_WARNING = "The search for related roles failed; showing what was found."
INDEX_UNREADABLE_WARNING = "The saved openings and hiring posts could not be read this time."

_SEARCHES_FAILED = re.compile(r"^(\d+) of (\d+) searches failed$")
_TRACKS_FAILED = "runtime search tracks failed:"
_NOT_PROOF = "An empty or short list here does not mean nothing exists."
_MAX_WARNING_CHARS = 120
# Braces, brackets and links mark a payload rather than a sentence.
_PAYLOAD = re.compile(r"[{}\[\]<>]|https?://|www\.", re.IGNORECASE)

_KNOWN = {
    DISCOVERY_FAILED_WARNING: (
        "The live company search failed, so these come from saved openings only. "
        f"{_NOT_PROOF} Try again in a few minutes."
    ),
    WIDER_SEARCH_FAILED_WARNING: (
        "The search for related roles failed, so only the first search is shown. "
        f"{_NOT_PROOF} Try again in a few minutes."
    ),
    INDEX_UNREADABLE_WARNING: (
        "Saved openings and hiring posts could not be read this time. "
        f"{_NOT_PROOF} Try again in a few minutes."
    ),
    "search budget spent before discovery finished": (
        "The search budget ran out before the search finished, so this list may be "
        f"incomplete. {_NOT_PROOF}"
    ),
    "search budget spent before it ended": (
        "The search budget ran out before the search finished, so this list may be "
        f"incomplete. {_NOT_PROOF}"
    ),
    "index search failed": (
        f"Our saved company index could not be searched this time. {_NOT_PROOF} "
        "Try again in a few minutes."
    ),
    "runtime search failed": (
        f"Part of the live search failed, so this list may be missing companies. {_NOT_PROOF} "
        "Try again in a few minutes."
    ),
}


def _plain(warning: str) -> str:
    text = "".join(ch if ch.isprintable() else " " for ch in warning)
    return " ".join(text.split())


def _note(warning: str) -> str | None:
    text = _plain(warning)
    if not text:
        return None
    if text in _KNOWN:
        return _KNOWN[text]
    found = _SEARCHES_FAILED.match(text)
    if found:
        failed, total = found.groups()
        return (
            f"{failed} of {total} web searches did not answer, so this list may be missing "
            "companies. Try again in a few minutes."
        )
    if text.startswith(_TRACKS_FAILED):
        return (
            f"Some live search tracks failed, so this list may be missing companies. {_NOT_PROOF} "
            "Try again in a few minutes."
        )
    if _PAYLOAD.search(text):
        return f"A search source reported a problem, so this list may be incomplete. {_NOT_PROOF}"
    return f"The search reported: {text[:_MAX_WARNING_CHARS]}. {_NOT_PROOF}"


def search_notes(warnings: list[str]) -> list[str]:
    notes = (_note(warning) for warning in warnings)
    return list(dict.fromkeys(note for note in notes if note))
