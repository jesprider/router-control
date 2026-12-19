"""Pure rules for a watched TV: when does switching it off end the session or unlock?

A ``Watch`` is what the app knows about the TV during one session or unlock.
Nothing ends before the TV was seen on in it, and a TV that's back within the
wait carries on as if nothing happened.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal

REPORTED_WAIT = 60  # the TV said it's off
LOST_WAIT = 180     # the TV stopped answering; it may still be on

Seen = Literal["on", "off", "lost"]


@dataclass(frozen=True)
class Watch:
    kind: str  # 'session' | 'unlock'
    window_id: int
    last_on_at: int | None = None  # the session or unlock ends here if the TV stays off
    off: Literal["reported", "lost"] | None = None
    off_since: int | None = None   # the wait counts from here


def restored(kind: str, window_id: int, last_on_at: int, now: int) -> Watch:
    """After an app restart: the TV's state is unknown, so the wait starts now."""
    return Watch(kind, window_id, last_on_at, "lost", now)


def observe(w: Watch, seen: Seen, now: int) -> Watch:
    if seen == "on":
        return Watch(w.kind, w.window_id, last_on_at=now)
    if w.last_on_at is None or w.off == "reported":
        return w
    if seen == "off":
        if w.off == "lost":
            return replace(w, off="reported")
        return replace(w, last_on_at=now, off="reported", off_since=now)
    return w if w.off == "lost" else replace(w, off="lost", off_since=now)


def should_end(w: Watch, now: int) -> bool:
    if w.off is None or w.off_since is None:
        return False
    return now - w.off_since >= (REPORTED_WAIT if w.off == "reported" else LOST_WAIT)
