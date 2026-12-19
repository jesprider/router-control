import pytest

from screentime import audit
from screentime.service import SYSTEM, Actor, RuleError

from .conftest import TZ, ts


def code(excinfo):
    return excinfo.value.code


# ---------- sessions ----------

def test_start_then_stop_keeps_unused_time(svc, clock, kid1, tv):
    sid = svc.start_session(kid1, tv, "1111")
    clock.advance(20 * 60)
    svc.stop_session(sid, pin="1111")
    assert svc.remaining_seconds(kid1) == 40 * 60
    assert svc.device_state(tv)["state"] == "blocked"


def test_start_refused_with_no_time(svc, admin, tv):
    k = svc.create_kid("Zero", "0000", "daily", {"daily": 0}, "#000000", admin)
    with pytest.raises(RuleError) as e:
        svc.start_session(k, tv, "0000")
    assert code(e) == "no_time"


def test_start_refused_when_device_busy(svc, kid1, kid2, tv):
    svc.start_session(kid1, tv, "1111")
    with pytest.raises(RuleError) as e:
        svc.start_session(kid2, tv, "2222")
    assert code(e) == "device_busy"


def test_start_refused_when_kid_already_watching(svc, admin, kid1, tv):
    tablet = svc.create_device("Tablet", ["aa:bb:cc:dd:ee:02"], admin)
    svc.start_session(kid1, tv, "1111")
    with pytest.raises(RuleError) as e:
        svc.start_session(kid1, tablet, "1111")
    assert code(e) == "kid_busy"


def test_wrong_pin_five_times_locks_for_five_minutes(svc, clock, kid1, tv):
    for _ in range(4):
        with pytest.raises(RuleError) as e:
            svc.start_session(kid1, tv, "9999")
        assert code(e) == "bad_pin"
    with pytest.raises(RuleError) as e:
        svc.start_session(kid1, tv, "9999")
    assert code(e) == "pin_locked"
    with pytest.raises(RuleError) as e:
        svc.start_session(kid1, tv, "1111")
    assert code(e) == "pin_locked"
    clock.advance(5 * 60)
    svc.start_session(kid1, tv, "1111")


def test_start_refused_at_bedtime(svc, clock, admin, kid1, tv):
    svc.set_bedtime(0, True, "09:00", "11:00", admin)  # Monday
    with pytest.raises(RuleError) as e:
        svc.start_session(kid1, tv, "1111")
    assert code(e) == "bedtime"


def test_start_refused_in_previous_days_bedtime_after_midnight(svc, clock, admin, kid1, tv):
    svc.set_bedtime(6, True, "21:00", "11:00", admin)  # Sunday night into Monday 11:00
    with pytest.raises(RuleError) as e:
        svc.start_session(kid1, tv, "1111")
    assert code(e) == "bedtime"


def test_start_refused_when_admin_unlocked(svc, admin, kid1, tv):
    svc.unlock(tv, admin, None)
    with pytest.raises(RuleError) as e:
        svc.start_session(kid1, tv, "1111")
    assert code(e) == "device_unlocked"


def test_session_ends_at_planned_time_on_tick(svc, clock, kid1, tv):
    svc.start_session(kid1, tv, "1111")
    clock.advance(60 * 60 + 5)
    assert svc.tick() is True
    s = svc.db.one("SELECT * FROM sessions")
    assert s["ended_at"] == ts("2026-12-14T11:00")
    assert s["end_reason"] == "time_up"
    assert svc.remaining_seconds(kid1) == 0


def test_session_ends_at_bedtime_start(svc, clock, admin, kid1, tv):
    svc.set_bedtime(0, True, "10:30", "07:00", admin)
    sid = svc.start_session(kid1, tv, "1111")
    s = svc.db.one("SELECT * FROM sessions WHERE id=?", (sid,))
    assert (s["planned_end_at"], s["planned_end_reason"]) == (ts("2026-12-14T10:30"), "bedtime")


def test_restart_recovery_charges_only_until_planned_end(svc, clock, kid1, tv):
    svc.start_session(kid1, tv, "1111")
    clock.advance(5 * 3600)  # server was down
    svc.tick()
    s = svc.db.one("SELECT * FROM sessions")
    assert s["ended_at"] == ts("2026-12-14T11:00")
    assert svc.used_seconds(kid1, "2026-12-14") == 3600


def test_remaining_counts_down_during_session(svc, clock, kid1, tv):
    svc.start_session(kid1, tv, "1111")
    clock.advance(90)
    assert svc.remaining_seconds(kid1) == 60 * 60 - 90


def test_allowance_resets_next_day(svc, clock, kid1, tv):
    sid = svc.start_session(kid1, tv, "1111")
    clock.advance(30 * 60)
    svc.stop_session(sid, pin="1111")
    clock.set(ts("2026-12-15T09:00"))
    assert svc.remaining_seconds(kid1) == 60 * 60


def test_kid_stop_needs_correct_pin(svc, kid1, tv):
    sid = svc.start_session(kid1, tv, "1111")
    with pytest.raises(RuleError) as e:
        svc.stop_session(sid, pin="0000")
    assert code(e) == "bad_pin"


def test_admin_can_end_session_without_pin(svc, clock, admin, kid1, tv):
    sid = svc.start_session(kid1, tv, "1111")
    clock.advance(60)
    svc.stop_session(sid, actor=admin)
    assert svc.db.one("SELECT end_reason FROM sessions")["end_reason"] == "admin_end"


# ---------- bonus and schedule changes ----------

def test_bonus_mid_session_extends_planned_end(svc, clock, admin, kid1, tv):
    sid = svc.start_session(kid1, tv, "1111")
    clock.advance(10 * 60)
    svc.add_bonus(kid1, 30, "cleaned room", admin)
    s = svc.db.one("SELECT planned_end_at FROM sessions WHERE id=?", (sid,))
    assert s["planned_end_at"] == ts("2026-12-14T11:30")
    assert svc.remaining_seconds(kid1) == 80 * 60


def test_negative_bonus_clamps_at_zero_and_ends_session(svc, clock, admin, kid1, tv):
    svc.start_session(kid1, tv, "1111")
    clock.advance(10 * 60)
    stored = svc.add_bonus(kid1, -500, "", admin)
    assert stored == -50
    assert svc.remaining_seconds(kid1) == 0
    s = svc.db.one("SELECT * FROM sessions")
    assert s["ended_at"] == clock.now() and s["end_reason"] == "time_up"


def test_bonus_is_today_only(svc, clock, admin, kid1):
    svc.add_bonus(kid1, 30, "", admin)
    clock.set(ts("2026-12-15T09:00"))
    assert svc.remaining_seconds(kid1) == 60 * 60


def test_schedule_change_replans_running_session(svc, clock, admin, kid1, tv):
    sid = svc.start_session(kid1, tv, "1111")
    svc.update_kid(kid1, mode="daily", days={"daily": 90}, actor=admin)
    s = svc.db.one("SELECT planned_end_at FROM sessions WHERE id=?", (sid,))
    assert s["planned_end_at"] == ts("2026-12-14T11:30")


def test_override_for_today_applies(svc, admin, kid1):
    svc.set_override(kid1, "2026-12-14", 15, admin)
    assert svc.remaining_seconds(kid1) == 15 * 60
    svc.set_override(kid1, "2026-12-14", None, admin)
    assert svc.remaining_seconds(kid1) == 60 * 60


def test_weekday_weekend_schedule(svc, clock, admin):
    k = svc.create_kid("W", "1234", "weekday_weekend", {"weekday": 45, "weekend": 120}, "#123456", admin)
    kid = svc.get_kid(k)
    assert (kid["days"]["mon"], kid["days"]["sat"]) == (45, 120)
    assert svc.remaining_seconds(k) == 45 * 60


# ---------- admin unlock / lock ----------

def test_unlock_ends_running_session_and_kid_keeps_time(svc, clock, admin, kid1, tv):
    svc.start_session(kid1, tv, "1111")
    clock.advance(10 * 60)
    svc.unlock(tv, admin, None)
    assert svc.db.one("SELECT end_reason FROM sessions")["end_reason"] == "admin_unlock"
    assert svc.remaining_seconds(kid1) == 50 * 60
    assert svc.device_state(tv)["state"] == "unlocked"


def test_lock_clears_unlock_and_session(svc, admin, kid1, tv):
    svc.unlock(tv, admin, None)
    svc.lock(tv, admin)
    assert svc.device_state(tv)["state"] == "blocked"
    svc.start_session(kid1, tv, "1111")
    svc.lock(tv, admin)
    assert svc.db.one("SELECT end_reason FROM sessions")["end_reason"] == "admin_lock"


def test_unlock_without_minutes_ends_at_midnight(svc, clock, admin, tv):
    svc.unlock(tv, admin, None)
    clock.set(ts("2026-12-15T00:00:30"))
    svc.tick()
    u = svc.db.one("SELECT * FROM unlocks")
    assert (u["ended_at"], u["end_reason"]) == (ts("2026-12-15T00:00"), "midnight")
    assert svc.device_state(tv)["state"] == "blocked"


def test_unlock_for_minutes_ends_by_timer(svc, clock, admin, tv):
    svc.unlock(tv, admin, 30)
    clock.advance(31 * 60)
    svc.tick()
    assert svc.db.one("SELECT end_reason FROM unlocks")["end_reason"] == "timer"


def test_unlock_ignores_bedtime(svc, admin, tv):
    svc.set_bedtime(0, True, "09:00", "11:00", admin)
    svc.unlock(tv, admin, None)
    assert svc.device_state(tv)["state"] == "unlocked"


def test_two_unlocks_leave_one_active(svc, admin, tv):
    dad = Actor("admin", svc.create_admin("dad", "another pass", admin), "dad")
    svc.unlock(tv, admin, None)
    svc.unlock(tv, dad, 30)
    open_ = svc.db.query("SELECT * FROM unlocks WHERE ended_at IS NULL")
    assert len(open_) == 1 and open_[0]["admin_id"] == dad.id


# ---------- devices and desired router state ----------

def test_controlled_macs_reflect_sessions(svc, clock, admin, kid1, tv):
    assert svc.controlled_macs() == {"AA-BB-CC-DD-EE-01": True}
    sid = svc.start_session(kid1, tv, "1111")
    assert svc.controlled_macs() == {"AA-BB-CC-DD-EE-01": False}
    svc.stop_session(sid, pin="1111")
    assert svc.controlled_macs() == {"AA-BB-CC-DD-EE-01": True}


def test_device_with_two_macs(svc, admin):
    svc.create_device("Console", ["11:22:33:44:55:66", "11-22-33-44-55-67"], admin)
    assert svc.controlled_macs() == {"11-22-33-44-55-66": True, "11-22-33-44-55-67": True}


def test_duplicate_mac_across_devices_rejected(svc, admin, tv):
    with pytest.raises(RuleError) as e:
        svc.create_device("Other", ["AABBCCDDEE01"], admin)
    assert code(e) == "invalid"


def test_invalid_mac_rejected(svc, admin):
    with pytest.raises(RuleError) as e:
        svc.create_device("Bad", ["not-a-mac"], admin)
    assert code(e) == "invalid"


def test_deleting_device_releases_macs(svc, admin, tv):
    svc.delete_device(tv, admin)
    assert svc.controlled_macs() == {}
    assert [r["mac"] for r in svc.released_macs()] == ["AA-BB-CC-DD-EE-01"]


def test_updating_device_macs_releases_removed_ones(svc, admin, tv):
    svc.update_device(tv, "TV", ["aa:bb:cc:dd:ee:09"], admin)
    assert svc.controlled_macs() == {"AA-BB-CC-DD-EE-09": True}
    assert [r["mac"] for r in svc.released_macs()] == ["AA-BB-CC-DD-EE-01"]


# ---------- kids ----------

def test_deleted_kid_still_appears_in_stats(svc, clock, admin, kid1, tv):
    sid = svc.start_session(kid1, tv, "1111")
    clock.advance(600)
    svc.stop_session(sid, pin="1111")
    svc.delete_kid(kid1, admin)
    assert kid1 not in [k["id"] for k in svc.list_kids()]
    st = audit.stats(svc.db, ts("2026-12-14T00:00"), ts("2026-12-15T00:00"), clock.now(), TZ)
    assert [(k["name"], k["used_s"]) for k in st["kids"]] == [("Kid 1", 600)]


def test_pin_must_be_digits(svc, admin):
    with pytest.raises(RuleError) as e:
        svc.create_kid("X", "12a4", "daily", {"daily": 10}, "#000000", admin)
    assert code(e) == "invalid"


# ---------- admins ----------

def test_authenticate_and_lockout(svc, clock, admin):
    assert svc.authenticate("mum", "correct horse")["id"] == admin.id
    assert svc.authenticate("MUM", "correct horse")["id"] == admin.id
    for _ in range(4):
        with pytest.raises(RuleError) as e:
            svc.authenticate("mum", "wrong")
        assert code(e) == "bad_login"
    with pytest.raises(RuleError) as e:
        svc.authenticate("mum", "wrong")
    assert code(e) == "login_locked"
    clock.advance(300)
    svc.authenticate("mum", "correct horse")


def test_unknown_user_is_bad_login(svc):
    with pytest.raises(RuleError) as e:
        svc.authenticate("nobody", "x")
    assert code(e) == "bad_login"


def test_last_admin_cannot_be_deleted(svc, admin):
    with pytest.raises(RuleError) as e:
        svc.delete_admin(admin.id, admin)
    assert code(e) == "last_admin"


def test_change_password_bumps_session_version(svc, admin):
    before = svc.get_admin(admin.id)["session_version"]
    svc.change_password(admin.id, "new password!", admin)
    assert svc.get_admin(admin.id)["session_version"] == before + 1
    svc.authenticate("mum", "new password!")


def test_password_min_length(svc, admin):
    with pytest.raises(RuleError) as e:
        svc.create_admin("short", "1234567", admin)
    assert code(e) == "invalid"


def test_duplicate_admin_username(svc, admin):
    with pytest.raises(RuleError) as e:
        svc.create_admin("Mum", "whatever123", admin)
    assert code(e) == "invalid"


# ---------- audit and stats ----------

def test_stats_week(svc, clock, admin, kid1, kid2, tv):
    s1 = svc.start_session(kid1, tv, "1111")
    clock.advance(20 * 60)
    svc.stop_session(s1, pin="1111")
    svc.add_bonus(kid2, 15, "", admin)
    s2 = svc.start_session(kid2, tv, "2222")
    clock.advance(30 * 60)
    svc.stop_session(s2, pin="2222")
    svc.unlock(tv, admin, 45)
    clock.advance(10 * 60)  # unlock still running: counts up to now
    st = audit.stats(svc.db, ts("2026-12-14T00:00"), ts("2026-12-21T00:00"), clock.now(), TZ)
    kids = {k["name"]: k for k in st["kids"]}
    assert kids["Kid 1"]["used_s"] == 1200
    assert kids["Kid 2"]["used_s"] == 1800 and kids["Kid 2"]["bonus_min"] == 15
    assert kids["Kid 2"]["per_day"] == {"2026-12-14": 1800}
    admins = {a["name"]: a for a in st["admins"]}
    assert admins["mum"]["unlocked_s"] == 600 and admins["mum"]["bonus_given_min"] == 15


def test_audit_log_records_actors(svc, clock, admin, kid1, tv):
    sid = svc.start_session(kid1, tv, "1111")
    svc.stop_session(sid, pin="1111")
    svc.unlock(tv, admin, None)
    rows = audit.query(svc.db)
    actions = [(r["actor_type"], r["action"]) for r in rows]
    assert ("kid", "session_start") in actions
    assert ("admin", "unlock") in actions
    kid_rows = audit.query(svc.db, actor_type="kid", actor_id=kid1)
    assert {r["action"] for r in kid_rows} == {"session_start", "session_end"}


def test_tick_logs_system_end_and_purges_old_audit(svc, clock, kid1, tv):
    svc.db.execute(
        "INSERT INTO audit_log(at, actor_type, actor_name, action) VALUES (?, 'system', 'system', 'old')",
        (clock.now() - 366 * 86400,))
    svc.start_session(kid1, tv, "1111")
    clock.advance(3601)
    svc.tick()
    rows = audit.query(svc.db)
    assert any(r["actor_type"] == "system" and r["action"] == "session_end" for r in rows)
    assert not any(r["action"] == "old" for r in rows)


def test_system_actor_constant():
    assert SYSTEM.type == "system"


# ---------- the TV was switched off ----------

def test_end_tv_off_charges_only_until_off(svc, clock, kid1, tv):
    svc.start_session(kid1, tv, "1111")
    w = svc.open_window(tv)
    clock.advance(660)
    assert svc.end_tv_off(w, clock.now() - 60, lost=False) is True
    assert svc.used_seconds(kid1, svc.today()) == 600
    assert svc.remaining_seconds(kid1) == 3000
    closed = svc.last_closed_window(tv)
    assert (closed.reason, closed.ended_at, closed.locked_at) == ("tv_off", clock.now() - 60, clock.now())


def test_end_tv_off_ends_unlock(svc, clock, admin, tv):
    svc.unlock(tv, admin, None)
    w = svc.open_window(tv)
    clock.advance(300)
    assert svc.end_tv_off(w, clock.now() - 180, lost=True) is True
    assert svc.open_window(tv) is None
    assert svc.last_closed_window(tv).reason == "tv_lost"


def test_end_tv_off_leaves_a_replaced_window_alone(svc, clock, kid1, admin, tv):
    svc.start_session(kid1, tv, "1111")
    old = svc.open_window(tv)
    svc.unlock(tv, admin, None)
    assert svc.end_tv_off(old, clock.now(), lost=False) is False
    assert svc.open_window(tv).kind == "unlock"


def test_end_tv_off_never_before_start(svc, clock, kid1, tv):
    svc.start_session(kid1, tv, "1111")
    start = clock.now()
    clock.advance(60)
    svc.end_tv_off(svc.open_window(tv), start - 500, lost=False)
    assert svc.last_closed_window(tv).ended_at == start


def test_end_tv_off_calls_on_change_once(svc, clock, kid1, tv):
    svc.start_session(kid1, tv, "1111")
    w = svc.open_window(tv)
    calls = []
    svc.on_change = lambda: calls.append(1)
    assert svc.end_tv_off(w, clock.now(), lost=False) is True
    assert calls == [1]
    assert svc.end_tv_off(w, clock.now(), lost=False) is False
    assert calls == [1]
