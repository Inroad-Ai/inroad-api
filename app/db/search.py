"""Shared by every list query that offers a substring search."""

# Backslash-escape LIKE's own wildcards so text containing "_" or "%" matches
# literally rather than as a wildcard.
LIKE_ESCAPE = "\\"


def like_pattern(search: str) -> str:
    escaped = (
        search.replace(LIKE_ESCAPE, LIKE_ESCAPE * 2)
        .replace("%", f"{LIKE_ESCAPE}%")
        .replace("_", f"{LIKE_ESCAPE}_")
    )
    return f"%{escaped}%"
