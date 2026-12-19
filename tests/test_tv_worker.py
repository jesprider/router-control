import json
import logging

import pytest

from screentime.service import RuleError
from screentime.tv import store
from screentime.tv.base import TvPairRefused, TvPairTimeout, TvUnreachable
from screentime.tv.fake import FakeTv
from screentime.tv.worker import TvWorker

HOST = "10.0.0.5"
MAC = "AA-BB-CC-DD-EE-01"


@pytest.fixture
def fake_tv():
    return FakeTv()


@pytest.fixture
def handled():
    return []


@pytest.fixture
def worker(svc, db, clock, fake_tv, handled):
    return TvWorker(svc, db, clock, fake_tv, on_handled=lambda: handled.append(1), background=False)


@pytest.fixture
def paired(db, tv):
    store.configure(db, tv, "lgwebos", HOST)
    store.set_status(db, tv, "paired", key="k")
    return tv


def offs(fake_tv):
    return [c for c in fake_tv.calls if c[0] == "off"]


def audit_rows(db, action):
    return [dict(r) for r in db.query("SELECT * FROM audit_log WHERE action = ?", (action,))]


def run_until(worker, clock, until):
    while clock.now() < until:
        wait = worker.step()
        assert 1 <= wait <= 60
        clock.advance(min(wait, until - clock.now()))
    worker.step()


def test_session_time_up_warns_then_switches_off(svc, worker, fake_tv, clock, kid2, paired, db, handled):
    # Kid 2 has 60 min: run 54 of them, then follow the last 6 minutes
    svc.start_session(kid2, paired, "2222")
    clock.advance(54 * 60)
    worker.step()
    run_until(worker, clock, clock.now() + 6 * 60 + 2)
    assert [c for c in fake_tv.calls if c[0] == "show"] == [
        ("show", HOST, "Kid 2: 5 minutes left"), ("show", HOST, "1 minute left"),
        ("show", HOST, "30 seconds left"), ("show", HOST, "10 seconds left")]
    assert offs(fake_tv) == [("off", HOST, "Time's up, Kid 2")]
    row = audit_rows(db, "tv_off")[0]
    assert json.loads(row["details"]) == {"reason": "time_up", "result": "ok"}
    assert row["device_id"] == paired
    cfg = store.get(db, paired)
    assert cfg.last_off_result == "ok" and cfg.handled_end_at == svc.last_closed_window(paired).ended_at
    assert handled


def test_kid_stop_switches_off_without_text(svc, worker, fake_tv, kid1, paired):
    sid = svc.start_session(kid1, paired, "1111")
    worker.step()
    svc.stop_session(sid, pin="1111")
    worker.step()
    assert offs(fake_tv) == [("off", HOST, None)]


def test_parent_lock_message(svc, worker, fake_tv, admin, paired):
    svc.unlock(paired, admin, None)
    worker.step()
    svc.lock(paired, admin)
    worker.step()
    assert offs(fake_tv) == [("off", HOST, "Locked by a parent")]


def test_unlock_over_session_sends_nothing(svc, worker, fake_tv, kid1, admin, paired):
    svc.start_session(kid1, paired, "1111")
    worker.step()
    svc.unlock(paired, admin, 30)
    worker.step()
    assert fake_tv.calls == []


def test_no_command_on_first_step_for_old_lock(svc, worker, fake_tv, admin, paired, clock):
    svc.unlock(paired, admin, None)
    svc.lock(paired, admin)
    clock.advance(180)
    worker.step()
    assert fake_tv.calls == []


def test_restart_within_window_acts_once(svc, worker, fake_tv, admin, paired, clock):
    svc.unlock(paired, admin, None)
    svc.lock(paired, admin)
    clock.advance(60)
    worker.step()
    worker.step()
    assert len(offs(fake_tv)) == 1


def test_no_off_when_device_reopened_before_step(svc, worker, fake_tv, kid1, kid2, paired):
    sid = svc.start_session(kid1, paired, "1111")
    svc.stop_session(sid, pin="1111")
    svc.start_session(kid2, paired, "2222")
    worker.step()
    worker.step()
    assert offs(fake_tv) == []


def test_unreachable_tv_records_and_releases_hold(svc, worker, fake_tv, admin, paired, db, clock, handled):
    svc.unlock(paired, admin, None)
    worker.step()
    svc.lock(paired, admin)
    assert worker.held_macs() == {MAC: clock.now() + 12}
    fake_tv.reachable = False
    worker.step()
    assert worker.held_macs() == {}
    cfg = store.get(db, paired)
    assert cfg.last_off_result == "unreachable" and cfg.paired
    assert json.loads(audit_rows(db, "tv_off")[0]["details"])["result"] == "unreachable"
    assert handled


def test_hold_expires_on_its_own(svc, worker, admin, paired, clock):
    svc.unlock(paired, admin, None)
    svc.lock(paired, admin)
    clock.advance(12)
    assert worker.held_macs() == {}


def test_unpaired_tv_is_never_held(svc, worker, admin, db, paired):
    store.set_status(db, paired, "unpaired", key=None)
    svc.unlock(paired, admin, None)
    svc.lock(paired, admin)
    assert worker.held_macs() == {}


def test_rejected_key_clears_pairing(svc, worker, fake_tv, admin, paired, db, clock):
    fake_tv.rejected_keys.add("k")
    svc.unlock(paired, admin, None)
    svc.lock(paired, admin)
    worker.step()
    cfg = store.get(db, paired)
    assert cfg.status == "key_rejected" and cfg.client_key is None and not cfg.paired
    assert cfg.last_off_result == "key_rejected"
    assert worker.held_macs() == {}
    svc.unlock(paired, admin, 6)
    clock.advance(60)
    worker.step()
    assert offs(fake_tv) == [] and [c for c in fake_tv.calls if c[0] == "show"] == []


def test_warning_with_rejected_key_clears_pairing(svc, worker, fake_tv, admin, paired, db, clock):
    svc.unlock(paired, admin, 5)
    fake_tv.rejected_keys.add("k")
    worker.step()
    assert store.get(db, paired).status == "key_rejected"


def test_pairing_marks_existing_lock_handled(svc, worker, fake_tv, admin, db, tv, clock):
    store.configure(db, tv, "lgwebos", HOST)
    svc.unlock(tv, admin, None)
    svc.lock(tv, admin)
    clock.advance(5)
    worker._pair(tv, HOST, admin)
    cfg = store.get(db, tv)
    assert cfg.paired and cfg.client_key == "fake-key"
    worker.step()
    assert offs(fake_tv) == []
    assert audit_rows(db, "tv_pair")


@pytest.mark.parametrize("result,status", [
    (TvPairRefused("x"), "refused"), (TvPairTimeout("x"), "no_answer"), (TvUnreachable("x"), "unreachable"),
])
def test_pairing_errors_map_to_status(worker, fake_tv, db, tv, admin, result, status):
    store.configure(db, tv, "lgwebos", HOST)
    fake_tv.pair_result = result
    worker._pair(tv, HOST, admin)
    cfg = store.get(db, tv)
    assert cfg.status == status and cfg.client_key is None


def test_start_pairing_needs_tv_and_address(worker, db, tv, admin):
    with pytest.raises(RuleError):
        worker.start_pairing(tv, admin)
    store.configure(db, tv, "lgwebos", None)
    with pytest.raises(RuleError):
        worker.start_pairing(tv, admin)


def test_start_pairing_runs_in_background(worker, db, tv, admin):
    store.configure(db, tv, "lgwebos", HOST)
    worker.start_pairing(tv, admin)
    worker._pair_thread.join(5)
    assert store.get(db, tv).paired


def test_test_message(worker, fake_tv, db, paired, tv):
    assert worker.test_message(paired) == "ok"
    assert fake_tv.calls[-1] == ("show", HOST, "Screen time test message")
    fake_tv.reachable = False
    assert worker.test_message(paired) == "unreachable"
    fake_tv.reachable = True
    fake_tv.rejected_keys.add("k")
    assert worker.test_message(paired) == "key_rejected"
    assert worker.test_message(paired) == "not_paired"


def test_unpair(worker, db, paired, admin):
    worker.unpair(paired, admin)
    cfg = store.get(db, paired)
    assert cfg.status == "unpaired" and cfg.client_key is None
    assert audit_rows(db, "tv_unpair")


def test_unpaired_or_none_kind_is_ignored(svc, worker, fake_tv, admin, db, tv):
    svc.unlock(tv, admin, 5)
    worker.step()
    store.configure(db, tv, "lgwebos", HOST)
    svc.lock(tv, admin)
    worker.step()
    assert fake_tv.calls == []


def test_step_wait_targets_next_warning(svc, worker, admin, paired, clock):
    svc.unlock(paired, admin, 30)
    assert worker.step() == 60  # nothing sooner than the regular minute
    clock.advance(30 * 60 - 310)
    assert worker.step() == 10


def test_key_never_logged(svc, worker, fake_tv, admin, db, tv, caplog):
    caplog.set_level(logging.DEBUG)
    fake_tv.pair_result = "secret-key-123"
    store.configure(db, tv, "lgwebos", HOST)
    worker._pair(tv, HOST, admin)
    svc.unlock(tv, admin, None)
    worker.step()
    svc.lock(tv, admin)
    fake_tv.reachable = False
    worker.step()
    for r in db.query("SELECT details FROM audit_log"):
        assert "secret-key-123" not in r["details"]
    assert "secret-key-123" not in caplog.text



def test_new_session_during_pause_is_not_switched_off(svc, worker, fake_tv, kid1, admin, paired, db):
    svc.unlock(paired, admin, None)
    worker.step()
    svc.lock(paired, admin)
    # a kid starts a session while "Locked by a parent" is on screen
    fake_tv.on_pause = lambda: svc.start_session(kid1, paired, "1111")
    worker.step()
    assert offs(fake_tv) == []
    assert fake_tv.calls[-1] == ("cancelled", HOST, "Locked by a parent")
    assert store.get(db, paired).last_off_at is None
    assert json.loads(audit_rows(db, "tv_off")[0]["details"])["result"] == "cancelled"


def test_two_tvs_locking_together_are_switched_off_in_parallel(svc, db, clock, admin, tv):
    import threading
    import time as _time

    other = svc.create_device("Bedroom TV", ["aa:bb:cc:dd:ee:02"], admin)
    for dev, host in ((tv, "10.0.0.5"), (other, "10.0.0.6")):
        store.configure(db, dev, "lgwebos", host)
        store.set_status(db, dev, "paired", key="k")
    started = []
    barrier = threading.Barrier(2, timeout=2)

    class SlowTv(FakeTv):
        def switch_off(self, host, key, text, pause, still_locked=lambda: True):
            started.append(host)
            barrier.wait()  # both TVs must be in their switch-off at the same time
            return super().switch_off(host, key, text, pause, still_locked)

    fake = SlowTv()
    w = TvWorker(svc, db, clock, fake, background=True)
    for dev in (tv, other):
        svc.unlock(dev, admin, None)
        svc.lock(dev, admin)
    t0 = _time.monotonic()
    w.step()
    assert _time.monotonic() - t0 < 1  # step() doesn't wait for the TVs
    w.join(3)
    assert sorted(c[1] for c in fake.calls if c[0] == "off") == ["10.0.0.5", "10.0.0.6"]
    assert w.held_macs() == {}


def test_busy_tv_is_not_sent_a_second_switch_off(svc, db, clock, admin, paired):
    import threading

    gate = threading.Event()

    class GatedTv(FakeTv):
        def switch_off(self, host, key, text, pause, still_locked=lambda: True):
            gate.wait(2)
            return super().switch_off(host, key, text, pause, still_locked)

    fake = GatedTv()
    w = TvWorker(svc, db, clock, fake, background=True)
    svc.unlock(paired, admin, None)
    svc.lock(paired, admin)
    w.step()
    w.step()
    gate.set()
    w.join(3)
    assert len([c for c in fake.calls if c[0] == "off"]) == 1


@pytest.mark.parametrize("key,status", [("k", "paired"), (None, "unpaired")])
def test_leftover_pairing_status_is_reset_on_start(worker, db, tv, key, status):
    store.configure(db, tv, "lgwebos", HOST)
    store.set_status(db, tv, "pairing", key=key)
    worker.recover()
    assert store.get(db, tv).status == status


def test_pairing_failure_logs_the_cause(worker, fake_tv, db, tv, admin, caplog):
    caplog.set_level(logging.INFO)
    store.configure(db, tv, "lgwebos", HOST)
    fake_tv.pair_result = TvUnreachable("Can't reach the TV at 10.0.0.5 (WSServerHandshakeError)")
    worker._pair(tv, HOST, admin)
    assert "WSServerHandshakeError" in caplog.text


def test_lost_tv_is_still_acted_on_after_backdating(svc, worker, fake_tv, admin, paired, clock):
    svc.unlock(paired, admin, None)
    w = svc.open_window(paired)
    clock.advance(400)
    svc.end_tv_off(w, clock.now() - 185, lost=True)
    assert worker.held_macs() == {MAC: clock.now() + 12}
    worker.step()
    worker.step()
    assert offs(fake_tv) == [("off", HOST, None)]
    assert worker.held_macs() == {}


def test_reported_off_sends_nothing_and_holds_nothing(svc, worker, fake_tv, admin, paired, clock):
    svc.unlock(paired, admin, None)
    w = svc.open_window(paired)
    clock.advance(400)
    svc.end_tv_off(w, clock.now() - 60, lost=False)
    assert worker.held_macs() == {}
    worker.step()
    assert fake_tv.calls == []
