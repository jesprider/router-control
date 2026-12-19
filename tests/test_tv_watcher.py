import threading
import time
from unittest import mock

import pytest

from screentime.tv import store, watcher as watcher_module
from screentime.tv.base import TvNoAnswer
from screentime.tv.fake import FakeTv
from screentime.tv.watcher import TvWatcher
from screentime.tv.worker import TvWorker

HOST = "10.0.0.5"


@pytest.fixture
def fake_tv():
    tv = FakeTv()
    tv.beat = 0.01
    return tv


@pytest.fixture
def paired(db, tv):
    store.configure(db, tv, "lgwebos", HOST)
    store.set_status(db, tv, "paired", key="k")
    return tv


@pytest.fixture
def cfg(db, paired):
    return store.get(db, paired)


def make_watcher(svc, db, clock, client):
    return TvWatcher(svc, db, clock, client, on_key_rejected=lambda tv: None, on_done=lambda: None)


@pytest.fixture
def watcher(svc, db, clock, fake_tv):
    return make_watcher(svc, db, clock, fake_tv)


# ---------- one observation at a time ----------

def test_constants_match_plan():
    assert (watcher_module.RETRY, watcher_module.SAVE_EVERY, watcher_module.NO_ANSWER_LIMIT) == (5, 15, 3)


def test_off_for_a_minute_ends_the_session(svc, watcher, clock, kid1, paired, cfg):
    svc.start_session(kid1, paired, "1111")
    clock.advance(600)
    assert watcher.observe(cfg, "on") is True
    assert watcher.observe(cfg, "off") is True
    clock.advance(59)
    assert watcher.observe(cfg, "off") is True
    clock.advance(1)
    assert watcher.observe(cfg, "off") is False
    assert svc.open_window(paired) is None
    assert svc.used_seconds(kid1, svc.today()) == 600


def test_lost_for_three_minutes_ends_the_unlock(svc, watcher, clock, admin, paired, cfg):
    svc.unlock(paired, admin, None)
    clock.advance(600)
    watcher.observe(cfg, "on")
    last_on = clock.now()
    clock.advance(10)
    assert watcher.observe(cfg, "lost") is True
    clock.advance(179)
    assert watcher.observe(cfg, "lost") is True
    clock.advance(1)
    assert watcher.observe(cfg, "lost") is False
    closed = svc.last_closed_window(paired)
    assert (closed.reason, closed.ended_at) == ("tv_lost", last_on)


def test_tv_not_switched_on_yet_changes_nothing(svc, watcher, clock, kid1, paired, cfg):
    svc.start_session(kid1, paired, "1111")
    for _ in range(30):
        assert watcher.observe(cfg, "lost") is True
        clock.advance(60)
    assert watcher.observe(cfg, "on") is True
    assert svc.open_window(paired).kind == "session"


def test_new_window_starts_afresh(svc, watcher, clock, kid1, admin, paired, cfg):
    svc.start_session(kid1, paired, "1111")
    watcher.observe(cfg, "on")
    watcher.observe(cfg, "off")
    svc.unlock(paired, admin, None)
    for _ in range(10):
        assert watcher.observe(cfg, "off") is True
        clock.advance(60)
    assert svc.open_window(paired).kind == "unlock"


def test_tv_already_on_counts_for_the_unlock_that_replaces_a_session(svc, watcher, clock, kid1, admin, paired, cfg):
    svc.start_session(kid1, paired, "1111")
    watcher.observe(cfg, "on")
    svc.unlock(paired, admin, None)
    watcher.observe(cfg, "on")
    watcher.observe(cfg, "off")
    clock.advance(60)
    assert watcher.observe(cfg, "off") is False
    assert svc.last_closed_window(paired).kind == "unlock"


def test_planned_end_during_wait_wins(svc, db, watcher, clock, admin, paired, cfg):
    svc.unlock(paired, admin, 1)
    watcher.observe(cfg, "on")
    clock.advance(30)
    watcher.observe(cfg, "off")
    clock.advance(60)
    assert watcher.observe(cfg, "off") is False
    assert svc.last_closed_window(paired).reason == "timer"
    assert len(db.query("SELECT * FROM audit_log WHERE action = 'unlock_end'")) == 1


@pytest.mark.parametrize("change", [
    lambda db, tv: store.set_status(db, tv, "unpaired", key=None),
    lambda db, tv: store.configure(db, tv, "lgwebos", "10.0.0.9"),
    lambda db, tv: store.set_status(db, tv, "paired", key="new"),
    lambda db, tv: store.configure(db, tv, None, None),
])
def test_observe_stops_when_tv_settings_change(svc, db, watcher, clock, admin, paired, cfg, change):
    svc.unlock(paired, admin, None)
    watcher.observe(cfg, "on")
    watcher.observe(cfg, "off")
    change(db, paired)
    clock.advance(600)
    assert watcher.observe(cfg, "off") is False
    assert svc.open_window(paired) is not None


@pytest.mark.parametrize("comes_back", [False, True])
def test_restart_remembers_the_last_on_moment(svc, db, watcher, fake_tv, clock, admin, paired, cfg, comes_back):
    svc.unlock(paired, admin, None)
    clock.advance(60)
    watcher.observe(cfg, "on")
    last_on = clock.now()
    clock.advance(600)
    after = make_watcher(svc, db, clock, fake_tv)
    assert after.observe(cfg, "lost") is True
    clock.advance(179)
    assert after.observe(cfg, "on" if comes_back else "lost") is True
    clock.advance(1)
    if comes_back:
        assert after.observe(cfg, "on") is True
        assert svc.open_window(paired) is not None
    else:
        assert after.observe(cfg, "lost") is False
        assert svc.last_closed_window(paired).ended_at == last_on


def test_last_on_is_saved_at_most_every_15_s(svc, db, watcher, clock, admin, paired, cfg):
    svc.unlock(paired, admin, None)
    start = clock.now()
    saved = []
    for _ in range(4):
        watcher.observe(cfg, "on")
        saved.append(store.get(db, paired).watch_last_on_at - start)
        clock.advance(5)
    assert saved == [0, 0, 0, 15]
    clock.advance(-2)
    watcher.observe(cfg, "off")  # the switch-off itself is saved right away
    assert store.get(db, paired).watch_last_on_at - start == 18


# ---------- threads ----------

class CountingTv(FakeTv):
    """Counts watches, and how many run at the same time."""

    def __init__(self, error=None):
        super().__init__()
        self.beat = 0.01
        self.error = error
        self.watches = self.running = self.most = 0

    def watch(self, host, key, seen):
        self.watches += 1
        self.running += 1
        self.most = max(self.most, self.running)
        try:
            if self.error:
                raise self.error
            super().watch(host, key, seen)
        finally:
            self.running -= 1


def until(condition):
    deadline = time.monotonic() + 2
    while not condition():
        assert time.monotonic() < deadline, "condition not met in 2 s"
        time.sleep(0.005)


def watch_threads():
    return [t for t in threading.enumerate() if t.name.startswith("tv-watch-")]


@pytest.fixture
def start(svc, db, clock):
    """Workers with real background threads, stopped after the test."""
    workers = []

    def _start(client):
        w = TvWorker(svc, db, clock, client, background=True)
        workers.append(w)
        return w

    with mock.patch.object(watcher_module, "RETRY", 0.01):
        yield _start
        for w in workers:
            w.stop()


def seen_on(db, device):
    return store.get(db, device).watch_last_on_at is not None


def test_thread_ends_session_after_switch_off(svc, db, clock, kid1, paired, fake_tv, start):
    svc.start_session(kid1, paired, "1111")
    w = start(fake_tv)
    w.step()
    until(lambda: seen_on(db, paired))
    clock.advance(7)
    fake_tv.on = False
    until(lambda: store.get(db, paired).watch_last_on_at == clock.now())
    clock.advance(60)
    until(lambda: svc.open_window(paired) is None)
    w.step()
    w.join(2)
    assert svc.last_closed_window(paired).reason == "tv_off"
    assert fake_tv.calls == []


def test_thread_reconnects(svc, db, clock, admin, paired, start):
    tv = CountingTv()
    svc.unlock(paired, admin, None)
    start(tv).step()
    until(lambda: seen_on(db, paired))
    tv.reachable = False
    until(lambda: tv.watches >= 3)
    clock.advance(100)
    tv.reachable = True
    until(lambda: store.get(db, paired).watch_last_on_at == clock.now())
    assert svc.open_window(paired) is not None


def test_only_one_thread_per_tv(svc, db, admin, paired, start):
    tv = CountingTv()
    svc.unlock(paired, admin, None)
    w = start(tv)
    for _ in range(3):
        w.step()
    until(lambda: seen_on(db, paired))
    assert (tv.watches, tv.most) == (1, 1)


def test_gives_up_when_tv_never_answers(svc, db, admin, paired, start):
    tv = CountingTv(TvNoAnswer("no answer"))
    svc.unlock(paired, admin, None)
    w = start(tv)
    w.step()
    until(lambda: tv.watches and not watch_threads())
    for _ in range(3):
        w.step()
    assert watch_threads() == [] and tv.watches == 3
    assert svc.open_window(paired) is not None and store.get(db, paired).paired
    svc.unlock(paired, admin, None)  # a new unlock: try again
    w.step()
    until(lambda: tv.watches == 6)


def test_never_gives_up_on_a_tv_that_was_seen_on(svc, db, admin, paired, start):
    tv = CountingTv()
    svc.unlock(paired, admin, None)
    start(tv).step()
    until(lambda: seen_on(db, paired))
    tv.error = TvNoAnswer("no answer")
    tv.reachable = False
    until(lambda: tv.watches > 10)
    assert watch_threads()


def test_rejected_key_stops_watching(svc, db, admin, paired, start):
    tv = CountingTv()
    tv.rejected_keys.add("k")
    svc.unlock(paired, admin, None)
    w = start(tv)
    w.step()
    until(lambda: store.get(db, paired).status == "key_rejected" and not watch_threads())
    w.step()
    assert tv.watches == 1 and svc.open_window(paired) is not None


def test_unexpected_error_is_logged_and_watching_resumes(svc, db, admin, paired, start, caplog):
    tv = CountingTv(ValueError("boom"))
    svc.unlock(paired, admin, None)
    w = start(tv)
    w.step()
    until(lambda: not watch_threads())
    assert "boom" in caplog.text
    tv.error = None
    w.step()
    until(lambda: seen_on(db, paired))


def test_stop_ends_the_threads(svc, db, admin, paired, fake_tv, start):
    svc.unlock(paired, admin, None)
    w = start(fake_tv)
    w.step()
    until(lambda: seen_on(db, paired))
    w.stop()
    assert watch_threads() == []
    w.step()
    assert watch_threads() == []


def test_pairing_again_resumes_watching_after_giving_up(svc, db, admin, paired, start):
    tv = CountingTv(TvNoAnswer("no answer"))
    svc.unlock(paired, admin, None)
    w = start(tv)
    w.step()
    until(lambda: tv.watches == 3 and not watch_threads())
    tv.error = None
    w._pair(paired, HOST, admin)  # in the same unlock: a locked TV can't be paired
    w.step()
    until(lambda: seen_on(db, paired))


def test_pairing_again_waits_afresh_for_a_tv_that_was_off(svc, db, clock, admin, paired, start):
    tv = CountingTv()
    svc.unlock(paired, admin, None)
    w = start(tv)
    w.step()
    until(lambda: seen_on(db, paired))
    clock.advance(1)
    tv.on = False
    until(lambda: store.get(db, paired).watch_last_on_at == clock.now())
    w.unpair(paired, admin)
    until(lambda: not watch_threads())
    clock.advance(3600)
    tv.reachable = False
    before = tv.watches
    store.set_status(db, paired, "paired", key="new")
    w.step()
    until(lambda: tv.watches >= before + 3 or svc.open_window(paired) is None)
    assert svc.open_window(paired) is not None
