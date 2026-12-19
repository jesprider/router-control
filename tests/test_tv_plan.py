import pytest

from screentime.tv import plan
from screentime.tv.plan import ClosedWindow, Window, WarningTracker, lock_action, pending_lock, hold_until
from screentime.tv.store import TvConfig

END = 10_000


def session(ends_at=END, kid="Kid 1", id=1):
    return Window("session", id, kid, ends_at)


def unlock(ends_at=END, id=1):
    return Window("unlock", id, None, ends_at)


def test_constants_match_spec():
    assert plan.WARNINGS == (300, 60, 30, 10)
    assert (plan.LATE_LIMIT, plan.REARM_AFTER, plan.OFF_PAUSE, plan.HOLD_SECONDS, plan.RESTART_WINDOW) == \
        (15, 300, 5, 12, 120)


def test_warning_texts():
    assert plan.warning_text(session(), 300) == "Kid 1: 5 minutes left"
    assert plan.warning_text(unlock(), 300) == "5 minutes left"
    assert plan.warning_text(session(), 60) == "1 minute left"
    assert plan.warning_text(session(), 30) == "30 seconds left"
    assert plan.warning_text(unlock(), 10) == "10 seconds left"


def _run(tracker, window_at, start, stop, step=1):
    out = []
    for now in range(start, stop, step):
        out += [(now, t) for t in tracker.due(window_at(now), now)]
    return out


def test_warnings_fire_once_each_in_order():
    sent = _run(WarningTracker(), lambda now: session(), END - 360, END + 1)
    assert sent == [(END - 300, "Kid 1: 5 minutes left"), (END - 60, "1 minute left"),
                    (END - 30, "30 seconds left"), (END - 10, "10 seconds left")]


def test_warning_skipped_when_late():
    t = WarningTracker()
    assert t.due(session(), END - 40) == []          # 300 and 60 are more than 15 s late
    assert t.due(session(), END - 30) == ["30 seconds left"]
    assert t.due(session(), END - 10) == ["10 seconds left"]
    assert t.due(session(), END - 5) == []


def test_slightly_late_warning_still_sent():
    t = WarningTracker()
    assert t.due(session(), END - 290) == ["Kid 1: 5 minutes left"]


def test_warnings_rearm_only_after_big_extension():
    t = WarningTracker()
    assert t.due(session(), END - 300) == ["Kid 1: 5 minutes left"]
    # a 2-minute bonus: no repeat of the 5-minute warning
    assert t.due(session(END + 120), END - 299) == []
    # a 10-minute bonus (end now 10 min later than when warned): warnings re-arm
    later = END + 600
    assert t.due(session(later), later - 300) == ["Kid 1: 5 minutes left"]
    assert t.due(session(later), later - 60) == ["1 minute left"]


def test_next_moment():
    t = WarningTracker()
    assert t.next_moment(session(), END - 400) == END - 300
    t.due(session(), END - 300)
    assert t.next_moment(session(), END - 300) == END - 60
    for now in (END - 60, END - 30, END - 10):
        t.due(session(), now)
    assert t.next_moment(session(), END - 10) is None


def test_prune_forgets_closed_windows():
    t = WarningTracker()
    t.due(session(), END - 300)
    t.prune(set())
    assert t.due(session(), END - 300) == ["Kid 1: 5 minutes left"]


def closed(kind="session", reason="time_up", ended_at=END, kid="Kid 1"):
    return ClosedWindow(kind, 1, kid if kind == "session" else None, ended_at, reason)


@pytest.mark.parametrize("kind,reason,expected", [
    ("session", "time_up", (True, "Time's up, Kid 1", 5)),
    ("session", "midnight", (True, "Time's up, Kid 1", 5)),
    ("session", "bedtime", (True, "Bedtime, Kid 1", 5)),
    ("session", "admin_end", (True, "Locked by a parent", 5)),
    ("session", "admin_lock", (True, "Locked by a parent", 5)),
    ("session", "stopped", (True, None, 0)),
    ("session", "device_removed", (False, None, 0)),
    ("session", "admin_unlock", (False, None, 0)),
    ("unlock", "timer", (True, "Time's up", 5)),
    ("unlock", "midnight", (True, "Time's up", 5)),
    ("unlock", "admin_lock", (True, "Locked by a parent", 5)),
    ("unlock", "replaced", (False, None, 0)),
    ("unlock", "device_removed", (False, None, 0)),
    ("session", "something_new", (True, "Locked by a parent", 5)),
])
def test_lock_action_mapping(kind, reason, expected):
    assert lock_action(closed(kind, reason)) == expected


def cfg(status="paired", key="k", handled=None):
    return TvConfig(1, "lgwebos", None, "10.0.0.5", key, status, handled, None, None)


def test_pending_lock_rules():
    c = closed()
    assert pending_lock(cfg(), True, c, END + 1) == c
    assert pending_lock(cfg(status="unpaired", key=None), True, c, END + 1) is None
    assert pending_lock(cfg(), False, c, END + 1) is None
    assert pending_lock(cfg(handled=END), True, c, END + 1) is None
    assert pending_lock(cfg(handled=END - 50), True, c, END + 1) == c
    assert pending_lock(cfg(), True, c, END + 121) is None
    assert pending_lock(cfg(), True, closed(reason="admin_unlock"), END + 1) is None
    assert pending_lock(cfg(), True, None, END + 1) is None


def test_hold_until_bounded():
    c = closed()
    assert hold_until(cfg(), True, c, END) == END + 12
    assert hold_until(cfg(), True, c, END + 11) == END + 12
    assert hold_until(cfg(), True, c, END + 12) is None
    assert hold_until(cfg(handled=END), True, c, END + 1) is None


def test_service_windows(svc, kid1, tv, admin, clock):
    assert svc.open_window(tv) is None and svc.last_closed_window(tv) is None
    sid = svc.start_session(kid1, tv, "1111")
    w = svc.open_window(tv)
    assert (w.kind, w.id, w.kid, w.ends_at) == ("session", sid, "Kid 1", clock.now() + 3600)
    clock.advance(60)
    svc.stop_session(sid, pin="1111")
    c = svc.last_closed_window(tv)
    assert (c.kind, c.id, c.kid, c.ended_at, c.reason) == ("session", sid, "Kid 1", clock.now(), "stopped")
    clock.advance(60)
    svc.unlock(tv, admin, 30)
    w = svc.open_window(tv)
    assert (w.kind, w.kid, w.ends_at) == ("unlock", None, clock.now() + 1800)
    clock.advance(60)
    svc.lock(tv, admin)
    c = svc.last_closed_window(tv)
    assert (c.kind, c.reason, c.ended_at) == ("unlock", "admin_lock", clock.now())


def test_service_window_expires_on_read(svc, kid1, tv, clock):
    svc.start_session(kid1, tv, "1111")
    clock.advance(3600)
    assert svc.open_window(tv) is None
    assert svc.last_closed_window(tv).reason == "time_up"


def test_tv_off_needs_no_action():
    assert lock_action(ClosedWindow("session", 1, "Kid 1", END, "tv_off", END + 60))[0] is False


def test_tv_lost_switches_off_without_text():
    assert lock_action(ClosedWindow("unlock", 1, None, END, "tv_lost", END + 180)) == (True, None, 0)
