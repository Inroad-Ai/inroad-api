"""The day a promise is due, worked out in code from the words of the notes
that name it, so the model never does the date arithmetic."""

from __future__ import annotations

import re
from datetime import date, timedelta

_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_MONTHS = (
    "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
)  # fmt: skip
_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_MONTH = "|".join(f"{m[:3]}(?:{m[3:]})?" for m in _MONTHS)
_DAY = r"(\d{1,2})(?:st|nd|rd|th)?"
_DAY_MONTH = re.compile(rf"\b{_DAY}(?: of)? ({_MONTH})\b")
_MONTH_DAY = re.compile(rf"\b({_MONTH}) {_DAY}\b")


def _on(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def due_date(words: str, said_on: date) -> date | None:
    """None unless the words name one day. A weekday or a date with no year is
    the next one after the day it was said."""
    text = words.casefold()
    if found := _ISO.search(text):
        return _on(*(int(g) for g in found.groups()))
    if "tomorrow" in text:
        return said_on + timedelta(days=1)
    if re.search(r"\b(today|tonight)\b", text):
        return said_on
    day_month = _DAY_MONTH.search(text)
    month_day = _MONTH_DAY.search(text)
    if day_month or month_day:
        day, name = day_month.groups() if day_month else month_day.groups()[::-1]
        month = next(n for n, m in enumerate(_MONTHS, start=1) if m.startswith(name[:3]))
        this_year = _on(said_on.year, month, int(day))
        if this_year and this_year >= said_on:
            return this_year
        return _on(said_on.year + 1, month, int(day))
    for number, name in enumerate(_WEEKDAYS):
        if re.search(rf"\b{name}\b", text):
            return said_on + timedelta(days=(number - said_on.weekday() - 1) % 7 + 1)
    return None
