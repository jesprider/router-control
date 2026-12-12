"""Time sources and local-time helpers.

All stored timestamps are integer Unix seconds. Local dates and wall-clock
times are derived using the configured time zone.
"""

from __future__ import annotations

import time
from datetime import date, datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo


class Clock(Protocol):
    def now(self) -> int: ...


class SystemClock:
    def now(self) -> int:
        return int(time.time())


class FakeClock:
    """A clock for tests and demos that only moves when told to."""

    def __init__(self, start: int) -> None:
        self._now = int(start)

    def now(self) -> int:
        return self._now

    def advance(self, seconds: int) -> None:
        self._now += int(seconds)

    def set(self, ts: int) -> None:
        self._now = int(ts)


def local_dt(ts: int, tz: ZoneInfo) -> datetime:
    return datetime.fromtimestamp(ts, tz)


def local_date(ts: int, tz: ZoneInfo) -> str:
    return local_dt(ts, tz).date().isoformat()


def midnight_of(d: date, tz: ZoneInfo) -> int:
    return int(datetime(d.year, d.month, d.day, tzinfo=tz).timestamp())


def next_midnight(ts: int, tz: ZoneInfo) -> int:
    return midnight_of(local_dt(ts, tz).date() + timedelta(days=1), tz)


def day_bounds(date_str: str, tz: ZoneInfo) -> tuple[int, int]:
    d = date.fromisoformat(date_str)
    return midnight_of(d, tz), midnight_of(d + timedelta(days=1), tz)


def hhmm(ts: int, tz: ZoneInfo) -> str:
    return local_dt(ts, tz).strftime("%H:%M")
