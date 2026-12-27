import pytest

from app.pipelines import discover_candidates
from app.pipelines.job_seeker.services import evidence
from app.services.match_notes import search_notes

NOT_PROOF = "does not mean"


def test_a_partial_failure_keeps_its_counts():
    assert search_notes(["2 of 5 searches failed"]) == [
        "2 of 5 web searches did not answer, so this list may be missing companies. "
        "Try again in a few minutes."
    ]


@pytest.mark.parametrize(
    "warning",
    [
        discover_candidates.DISCOVERY_FAILED_WARNING,
        discover_candidates.WIDER_SEARCH_FAILED_WARNING,
        evidence.WARNING,
        "search budget spent before discovery finished",
        "search budget spent before it ended",
        "index search failed",
        "runtime search failed",
        "runtime search tracks failed: jobs, funding",
    ],
)
def test_every_known_warning_becomes_a_note_that_says_empty_is_not_proof(warning):
    notes = search_notes([warning])

    assert len(notes) == 1
    assert notes[0] != warning
    assert NOT_PROOF in notes[0]


def test_unknown_warnings_pass_through_cleaned_and_capped():
    noisy = "weird\x00 thing\n\t happened " + "x" * 500

    [note] = search_notes([noisy])

    assert "\x00" not in note and "\n" not in note
    assert len(note) < 300
    assert NOT_PROOF in note


@pytest.mark.parametrize(
    "payload",
    ['{"error": "401", "key": "sk-secret"}', "failed https://api.example.com/v1?key=abc", "[1, 2]"],
)
def test_raw_provider_payloads_are_never_shown(payload):
    [note] = search_notes([payload])

    assert "sk-secret" not in note and "https://" not in note and "{" not in note
    assert NOT_PROOF in note


def test_notes_are_not_repeated_and_blank_warnings_are_ignored():
    notes = search_notes(["index search failed", "index search failed", "  ", ""])

    assert len(notes) == 1
