"""Pure rules for the TV: which warnings are due, what to do when a device locks.

A *window* is a running session or unlock. A device *locks* when its latest
window has closed and nothing else is open; the worker acts on that once, and
the router sync holds the block back for a few seconds while it does.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .store import TvConfig

WARNINGS = (300, 60, 30, 10)  # seconds before the end
LATE_LIMIT = 15               # a warning later than this is skipped, not sent late
REARM_AFTER = 300             # warnings come again if the end moves this much later
OFF_PAUSE = 5                 # seconds between the at-lock message and the switch-off
HOLD_SECONDS = 12             # longest the router block waits for the switch-off (real TV: ~7 s)
RESTART_WINDOW = 120          # a lock older than this is never acted on


@dataclass(frozen=True)
class Window:
    kind: str  # 'session' | 'unlock'
    id: int
    kid: str | None
    ends_at: int


@dataclass(frozen=True)
class ClosedWindow:
    kind: str
    id: int
    kid: str | None
    ended_at: int
    reason: str
    closed_at: int | None = None  # when the app ended it, if later than ended_at

    @property
    def locked_at(self) -> int:
        return self.ended_at if self.closed_at is None else self.closed_at


def warning_text(window: Window, seconds: int) -> str:
    if seconds == 300:
        return f"{window.kid}: 5 minutes left" if window.kind == "session" and window.kid else "5 minutes left"
    if seconds == 60:
        return "1 minute left"
    return f"{seconds} seconds left"


@dataclass
class _Shown:
    base_end: int
    thresholds: set[int] = field(default_factory=set)


class WarningTracker:
    """Remembers which warnings were shown for which window (in memory only)."""

    def __init__(self) -> None:
        self._shown: dict[tuple[str, int], _Shown] = {}

    def _state(self, window: Window) -> _Shown:
        key = (window.kind, window.id)
        st = self._shown.get(key)
        if st is None or window.ends_at >= st.base_end + REARM_AFTER:
            st = self._shown[key] = _Shown(window.ends_at)
        return st

    def due(self, window: Window, now: int) -> list[str]:
        st = self._state(window)
        out = []
        for t in WARNINGS:
            moment = window.ends_at - t
            if t in st.thresholds or now < moment:
                continue
            st.thresholds.add(t)
            if now - moment <= LATE_LIMIT:
                out.append(warning_text(window, t))
        return out

    def next_moment(self, window: Window, now: int) -> int | None:
        st = self._state(window)
        moments = [window.ends_at - t for t in WARNINGS if t not in st.thresholds and window.ends_at - t > now]
        return min(moments) if moments else None

    def prune(self, open_keys: set[tuple[str, int]]) -> None:
        for key in list(self._shown):
            if key not in open_keys:
                del self._shown[key]


_PARENT = "Locked by a parent"
_NO_ACTION = (False, None, 0)


def lock_action(closed: ClosedWindow) -> tuple[bool, str | None, float]:
    """(act?, message, pause before switching off) for the way a window closed."""
    r = closed.reason
    if r in ("device_removed", "admin_unlock", "replaced", "tv_off"):
        return _NO_ACTION
    if r in ("stopped", "tv_lost"):  # tv_lost: the TV stopped answering, but may still be on
        return (True, None, 0)
    if closed.kind == "session":
        if r in ("time_up", "midnight"):
            return (True, f"Time's up, {closed.kid}", OFF_PAUSE)
        if r == "bedtime":
            return (True, f"Bedtime, {closed.kid}", OFF_PAUSE)
    elif r in ("timer", "midnight"):
        return (True, "Time's up", OFF_PAUSE)
    return (True, _PARENT, OFF_PAUSE)


def pending_lock(tv: TvConfig, blocked: bool, closed: ClosedWindow | None, now: int) -> ClosedWindow | None:
    """The lock the worker still has to act on for this TV, if any."""
    if not (tv.paired and blocked and closed):
        return None
    if closed.locked_at <= (tv.handled_end_at or 0) or now - closed.locked_at > RESTART_WINDOW:
        return None
    return closed if lock_action(closed)[0] else None


def hold_until(tv: TvConfig, blocked: bool, closed: ClosedWindow | None, now: int) -> int | None:
    """Until when the router should leave this device unblocked so the TV can be switched off first."""
    lock = pending_lock(tv, blocked, closed, now)
    if lock is None:
        return None
    until = lock.locked_at + HOLD_SECONDS
    return until if now < until else None
