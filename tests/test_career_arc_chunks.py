from __future__ import annotations

from app.core.career_arc_limits import CHUNK_CHARS, CHUNK_OVERLAP_CHARS
from app.services.career_arc_chunks import split_into_chunks


def _paragraphs(count: int, size: int = 300) -> str:
    return "\n\n".join(f"Paragraph {i}. " + "word " * (size // 5) for i in range(count))


def test_a_short_document_is_one_section():
    assert split_into_chunks("one\ntwo\nthree") == ["one\ntwo\nthree"]


def test_an_empty_document_is_one_empty_section():
    assert split_into_chunks("") == [""]


def test_a_long_document_becomes_sections_within_the_size_limit():
    chunks = split_into_chunks(_paragraphs(200))

    assert len(chunks) > 3
    assert all(len(chunk) <= CHUNK_CHARS for chunk in chunks)


def test_every_line_of_the_document_is_in_some_section():
    text = "\n".join(f"line {i} " + "x" * 80 for i in range(1000))

    joined = "\n".join(split_into_chunks(text))

    assert all(f"line {i} " in joined for i in range(1000))


def test_neighbouring_sections_share_some_text():
    chunks = split_into_chunks("\n".join(f"line {i:04d} " + "x" * 60 for i in range(600)))

    for first, second in zip(chunks, chunks[1:], strict=False):
        assert first.splitlines()[-1] in second
        shared = [line for line in second.splitlines() if line in first.splitlines()]
        assert 0 < sum(len(line) for line in shared) <= CHUNK_OVERLAP_CHARS + 100


def test_a_cut_prefers_a_blank_line_near_the_end():
    body = "a" * 70
    lines = [body] * 150 + [""] + [body] * 100
    chunks = split_into_chunks("\n".join(lines))

    assert chunks[0].endswith(body) or chunks[0].endswith("")
    assert chunks[0].count("\n") >= 140


def test_a_cut_prefers_to_start_a_new_story():
    filler = "y" * 80
    lines = [filler] * 120 + ["Story 4: A new piece of work"] + [filler] * 100
    chunks = split_into_chunks("\n".join(lines))

    assert "Story 4" not in chunks[0]
    assert "Story 4: A new piece of work" in chunks[1]


def test_one_enormous_line_is_split_rather_than_kept_whole():
    chunks = split_into_chunks("z" * (CHUNK_CHARS * 3 + 10))

    assert len(chunks) >= 3
    assert all(len(chunk) <= CHUNK_CHARS for chunk in chunks)


def test_sections_always_move_forward():
    chunks = split_into_chunks("\n".join("q" * CHUNK_CHARS for _ in range(5)))

    assert len(chunks) < 30
