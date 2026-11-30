from datetime import UTC, datetime, timedelta

import pytest

from app.utils.timing import StageTimings, elapsed_ms


class FakeClock:
    def __init__(self):
        self.now = 10.0

    def __call__(self):
        return self.now


def test_stages_record_offset_duration_and_late_attributes():
    clock = FakeClock()
    timings = StageTimings(clock)
    clock.now += 0.5
    with timings.stage("search", kind="query") as entry:
        clock.now += 1.25
        entry["outcome"] = "live"

    assert timings.stages == [
        {"stage": "search", "kind": "query", "outcome": "live", "at_ms": 500, "ms": 1250}
    ]


def test_a_failed_stage_is_still_recorded():
    clock = FakeClock()
    timings = StageTimings(clock)
    with pytest.raises(RuntimeError), timings.stage("resolve"):
        clock.now += 2
        raise RuntimeError

    assert timings.stages == [{"stage": "resolve", "at_ms": 0, "ms": 2000}]


def test_elapsed_ms_between_two_timestamps():
    start = datetime(2026, 10, 31, 12, 0, 0, tzinfo=UTC)
    assert elapsed_ms(start, start + timedelta(seconds=1.5)) == 1500
