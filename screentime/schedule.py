"""Pure rules for allowance schedules and bedtime. No I/O, no clock."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from .clock import local_dt, next_midnight

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MODES = ("daily", "weekday_weekend", "per_day")
MAX_MINUTES = 24 * 60


def _check(minutes: int) -> int:
    m = int(minutes)
    if not 0 <= m <= MAX_MINUTES:
        raise ValueError(f"minutes must be between 0 and {MAX_MINUTES}")
    return m


def expand_schedule(mode: str, *, daily: int | None = None, weekday: int | None = None,
                    weekend: int | None = None, per_day: dict[str, int] | None = None) -> dict[str, int]:
    """Turn the admin's chosen mode and values into minutes for all 7 days."""
    if mode == "daily":
        return dict.fromkeys(WEEKDAYS, _check(daily))
    if mode == "weekday_weekend":
        wd, we = _check(weekday), _check(weekend)
        return {d: (we if d in ("sat", "sun") else wd) for d in WEEKDAYS}
    if mode == "per_day":
        return {d: _check(per_day[d]) for d in WEEKDAYS}
    raise ValueError(f"unknown schedule mode: {mode!r}")


def infer_mode_fields(days: dict[str, int]) -> dict:
    """Values to pre-fill every mode's form fields, so switching modes needs no retyping."""
    return {"daily": days["mon"], "weekday": days["mon"], "weekend": days["sat"], "per_day": dict(days)}


def weekday_key(date_str: str) -> str:
    return WEEKDAYS[date.fromisoformat(date_str).weekday()]


def base_minutes(days: dict[str, int], override: int | None, date_str: str) -> int:
    if override is not None:
        return override
    return days[weekday_key(date_str)]


@dataclass(frozen=True)
class Bedtime:
    weekday: int  # 0 = Monday
    enabled: bool
    start: time
    end: time

    @property
    def crosses_midnight(self) -> bool:
        return self.end <= self.start


def _windows(ts: int, bedtimes: list[Bedtime], tz: ZoneInfo, days_back: int, days_ahead: int):
    """Yield (start_ts, end_ts) of enabled bedtime windows around ts, in order."""
    by_day = {b.weekday: b for b in bedtimes}
    today = local_dt(ts, tz).date()
    for offset in range(-days_back, days_ahead + 1):
        d = today + timedelta(days=offset)
        b = by_day.get(d.weekday())
        if not b or not b.enabled:
            continue
        start = datetime.combine(d, b.start, tz)
        end_day = d + timedelta(days=1) if b.crosses_midnight else d
        end = datetime.combine(end_day, b.end, tz)
        yield int(start.timestamp()), int(end.timestamp())


def bedtime_ends_at(ts: int, bedtimes: list[Bedtime], tz: ZoneInfo) -> int | None:
    """If ts falls in a bedtime window, when that window ends; else None."""
    for start, end in _windows(ts, bedtimes, tz, 1, 0):
        if start <= ts < end:
            return end
    return None


def in_bedtime(ts: int, bedtimes: list[Bedtime], tz: ZoneInfo) -> bool:
    return bedtime_ends_at(ts, bedtimes, tz) is not None


def next_bedtime_start(ts: int, bedtimes: list[Bedtime], tz: ZoneInfo) -> int | None:
    for start, _ in _windows(ts, bedtimes, tz, 0, 8):
        if start > ts:
            return start
    return None


def plan_end(now: int, remaining_s: int, bedtimes: list[Bedtime], tz: ZoneInfo) -> tuple[int, str]:
    """When a session started now must end, and why."""
    candidates = [(now + max(0, remaining_s), "time_up"), (next_midnight(now, tz), "midnight")]
    nb = next_bedtime_start(now, bedtimes, tz)
    if nb is not None:
        candidates.append((nb, "bedtime"))
    # On ties prefer the more specific reason: time_up, then bedtime, then midnight.
    order = {"time_up": 0, "bedtime": 1, "midnight": 2}
    return min(candidates, key=lambda c: (c[0], order[c[1]]))
