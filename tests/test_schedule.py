from datetime import datetime, time
from zoneinfo import ZoneInfo

import pytest

from screentime.schedule import (
    Bedtime,
    base_minutes,
    bedtime_ends_at,
    expand_schedule,
    in_bedtime,
    infer_mode_fields,
    next_bedtime_start,
    plan_end,
)

TZ = ZoneInfo("Europe/Berlin")


def ts(s: str) -> int:
    return int(datetime.fromisoformat(s).replace(tzinfo=TZ).timestamp())


def bt(enabled_days, start="21:00", end="07:00"):
    return [
        Bedtime(d, d in enabled_days, time.fromisoformat(start), time.fromisoformat(end))
        for d in range(7)
    ]


def test_expand_daily():
    assert expand_schedule("daily", daily=90) == dict.fromkeys(
        ("mon", "tue", "wed", "thu", "fri", "sat", "sun"), 90)


def test_expand_weekday_weekend():
    d = expand_schedule("weekday_weekend", weekday=60, weekend=120)
    assert [d[k] for k in ("mon", "fri", "sat", "sun")] == [60, 60, 120, 120]


def test_expand_per_day():
    per = {"mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6, "sun": 7}
    assert expand_schedule("per_day", per_day=per) == per


@pytest.mark.parametrize("bad", [-1, 1441])
def test_expand_rejects_out_of_range(bad):
    with pytest.raises(ValueError):
        expand_schedule("daily", daily=bad)


def test_expand_rejects_unknown_mode():
    with pytest.raises(ValueError):
        expand_schedule("hourly", daily=1)


def test_infer_mode_fields_prefills_from_days():
    days = {"mon": 60, "tue": 61, "wed": 62, "thu": 63, "fri": 64, "sat": 120, "sun": 121}
    assert infer_mode_fields(days) == {"daily": 60, "weekday": 60, "weekend": 120, "per_day": days}


def test_base_minutes_uses_weekday_of_date():
    days = expand_schedule("weekday_weekend", weekday=60, weekend=120)
    assert base_minutes(days, None, "2026-12-12") == 120  # Saturday
    assert base_minutes(days, None, "2026-12-14") == 60  # Monday


def test_override_wins_including_zero():
    days = expand_schedule("daily", daily=90)
    assert base_minutes(days, 30, "2026-12-12") == 30
    assert base_minutes(days, 0, "2026-12-12") == 0


# Mon 2026-12-14 has bedtime 21:00 -> Tue 07:00
def test_in_bedtime_evening_and_next_morning():
    b = bt({0})
    assert in_bedtime(ts("2026-12-14T22:00"), b, TZ)
    assert in_bedtime(ts("2026-12-15T06:30"), b, TZ)
    assert not in_bedtime(ts("2026-12-15T07:00"), b, TZ)
    assert not in_bedtime(ts("2026-12-14T20:59"), b, TZ)


def test_disabled_weekday_ignored():
    b = bt({1})  # only Tuesday enabled
    assert not in_bedtime(ts("2026-12-14T22:00"), b, TZ)


def test_same_day_window():
    b = bt({0}, start="13:00", end="15:00")
    assert in_bedtime(ts("2026-12-14T14:00"), b, TZ)
    assert not in_bedtime(ts("2026-12-14T15:00"), b, TZ)


def test_next_bedtime_start_and_end():
    b = bt({0})
    assert next_bedtime_start(ts("2026-12-14T20:00"), b, TZ) == ts("2026-12-14T21:00")
    assert next_bedtime_start(ts("2026-12-15T08:00"), b, TZ) == ts("2026-12-21T21:00")
    assert bedtime_ends_at(ts("2026-12-15T06:30"), b, TZ) == ts("2026-12-15T07:00")
    assert bedtime_ends_at(ts("2026-12-15T08:00"), b, TZ) is None
    assert next_bedtime_start(ts("2026-12-15T08:00"), bt(set()), TZ) is None


def test_plan_end_stops_at_bedtime():
    assert plan_end(ts("2026-12-14T20:00"), 120 * 60, bt({0}), TZ) == (ts("2026-12-14T21:00"), "bedtime")


def test_plan_end_stops_at_midnight():
    assert plan_end(ts("2026-12-14T23:30"), 60 * 60, bt(set()), TZ) == (ts("2026-12-15T00:00"), "midnight")


def test_plan_end_time_up():
    assert plan_end(ts("2026-12-14T10:00"), 30 * 60, bt({0}), TZ) == (ts("2026-12-14T10:30"), "time_up")
