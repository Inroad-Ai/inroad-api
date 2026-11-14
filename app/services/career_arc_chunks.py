from __future__ import annotations

import re

from app.core.career_arc_limits import CHUNK_CHARS, CHUNK_OVERLAP_CHARS

# A cut just before one of these keeps a story whole.
_PREFERRED_BREAK = re.compile(r"^(story\s+\d+|\d+\.\s+\S)", re.IGNORECASE)
# Only look for a good cut in the last quarter of a section.
_BREAK_SEARCH_FRACTION = 0.25


def split_into_chunks(text: str) -> list[str]:
    """Sections of about CHUNK_CHARS, cut at a blank line or a story heading
    where one is near, sharing CHUNK_OVERLAP_CHARS with the section before so
    a story cut in two is still readable in the second half."""
    lines = _hard_split_long_lines(text.split("\n"))
    if sum(len(line) + 1 for line in lines) <= CHUNK_CHARS:
        return ["\n".join(lines)]

    chunks: list[str] = []
    start = 0
    while start < len(lines):
        end = _chunk_end(lines, start)
        chunks.append("\n".join(lines[start:end]))
        if end >= len(lines):
            break
        start = max(_overlap_start(lines, start, end), start + 1)
    return chunks


def _hard_split_long_lines(lines: list[str]) -> list[str]:
    out: list[str] = []
    for line in lines:
        while len(line) > CHUNK_CHARS:
            out.append(line[:CHUNK_CHARS])
            line = line[CHUNK_CHARS:]
        out.append(line)
    return out


def _chunk_end(lines: list[str], start: int) -> int:
    size = 0
    end = start
    while end < len(lines) and size + len(lines[end]) + 1 <= CHUNK_CHARS:
        size += len(lines[end]) + 1
        end += 1
    if end >= len(lines):
        return end
    floor = start + int(max(end - start, 1) * (1 - _BREAK_SEARCH_FRACTION))
    for candidate in range(end, floor, -1):
        if candidate < len(lines) and _is_good_break(lines, candidate):
            return candidate
    return max(end, start + 1)


def _is_good_break(lines: list[str], index: int) -> bool:
    return not lines[index - 1].strip() or bool(_PREFERRED_BREAK.match(lines[index].strip()))


def _overlap_start(lines: list[str], start: int, end: int) -> int:
    size = 0
    index = end
    while index > start and size + len(lines[index - 1]) + 1 <= CHUNK_OVERLAP_CHARS:
        size += len(lines[index - 1]) + 1
        index -= 1
    return index
