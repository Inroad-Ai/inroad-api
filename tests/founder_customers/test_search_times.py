"""A picked hour and days decide when the next repeat search runs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import available_timezones

import pytest

from app.journeys.founder.search_controls import next_run

# A Friday afternoon.
NOW = datetime(2026, 12, 25, 15, 0, tzinfo=UTC)


def test_without_a_picked_time_it_is_a_day_or_a_week_on():
    assert next_run("daily", hour=None, days=None, zone=None, now=NOW) == NOW + timedelta(days=1)
    assert next_run("weekly", hour=None, days=None, zone=None, now=NOW) == NOW + timedelta(days=7)


def test_a_daily_search_waits_for_the_next_picked_day_and_hour():
    at = next_run("daily", hour=8, days=[0, 1, 2, 3, 4], zone="UTC", now=NOW)
    assert at == datetime(2026, 12, 28, 8, 0, tzinfo=UTC)


@pytest.mark.skipif(not available_timezones(), reason="this machine has no time zone data")
def test_the_hour_is_the_founders_own():
    at = next_run("daily", hour=8, days=[0], zone="Asia/Karachi", now=NOW)
    assert at == datetime(2026, 12, 28, 3, 0, tzinfo=UTC)


def test_a_weekly_search_skips_about_a_week():
    at = next_run("weekly", hour=8, days=[0], zone="UTC", now=NOW)
    assert at == datetime(2027, 1, 4, 8, 0, tzinfo=UTC)


def test_an_unknown_zone_falls_back_to_utc():
    at = next_run("daily", hour=8, days=[5], zone="Not/AZone", now=NOW)
    assert at == datetime(2026, 12, 26, 8, 0, tzinfo=UTC)


def test_monday_twice_adds_a_look_six_hours_later():
    def after(now: datetime, **changes) -> datetime:
        chosen = {"hour": 8, "days": [0, 1], "zone": "UTC", "monday_twice": True} | changes
        return next_run("daily", now=now, **chosen)

    monday = datetime(2026, 12, 28, 8, 0, tzinfo=UTC)
    second = datetime(2026, 12, 28, 14, 0, tzinfo=UTC)
    tuesday = datetime(2026, 12, 29, 8, 0, tzinfo=UTC)
    assert [after(NOW), after(monday), after(second)] == [monday, second, tuesday]
    assert after(monday, days=[1]) == tuesday
    # 20:00 and six hours is already Tuesday: one look only.
    assert after(datetime(2026, 12, 28, 20, 0, tzinfo=UTC), hour=20) == tuesday.replace(hour=20)


def test_a_weekly_search_never_runs_twice_on_monday():
    at = next_run("weekly", hour=8, days=[0], zone="UTC", now=NOW, monday_twice=True)
    again = next_run("weekly", hour=8, days=[0], zone="UTC", now=at, monday_twice=True)
    assert again == at + timedelta(days=7)
