import sqlite3

import pytest

from screentime import backup
from screentime.backup import BackupError
from screentime.db import Database
from screentime.service import SYSTEM, ScreenTime

from .conftest import TZ, ts


@pytest.fixture
def live(tmp_path, clock):
    db = Database(tmp_path / "screentime.db")
    svc = ScreenTime(db, clock, TZ)
    svc.create_admin("mum", "correct horse", None)
    return db, svc


def kids_in(path):
    con = sqlite3.connect(path)
    try:
        return [r[0] for r in con.execute("SELECT name FROM kids WHERE deleted_at IS NULL ORDER BY id")]
    finally:
        con.close()


def test_daily_backup_is_a_consistent_copy_taken_once_a_day(live, tmp_path, clock):
    db, svc = live
    svc.create_kid("Anna", "1111", "daily", {"daily": 60}, "#4f7cff", SYSTEM)
    dest = tmp_path / "backups"
    path = backup.daily_backup(db, dest, clock.now(), TZ, keep=14)
    assert path.name == "daily-2026-12-14.db"
    assert kids_in(path) == ["Anna"]  # includes data still in the WAL
    assert (path.stat().st_mode & 0o777) == 0o600
    assert backup.daily_backup(db, dest, clock.now() + 3600, TZ, keep=14) is None  # already done today
    assert not list(dest.glob("*.tmp"))


def test_daily_backups_keep_only_the_newest(live, tmp_path, clock):
    db, _ = live
    dest = tmp_path / "backups"
    manual = backup.manual_backup(db, dest, clock.now(), TZ)
    for day in range(5):
        backup.daily_backup(db, dest, clock.now() + day * 86400, TZ, keep=3)
    names = sorted(p.name for p in dest.iterdir())
    assert names == ["daily-2026-12-16.db", "daily-2026-12-17.db", "daily-2026-12-18.db", manual.name]
    assert manual.name == "manual-2026-12-14-100000.db"  # manual copies are never pruned


def test_restore_replaces_db_and_keeps_a_safety_copy(live, tmp_path, clock):
    db, svc = live
    svc.create_kid("Anna", "1111", "daily", {"daily": 60}, "#4f7cff", SYSTEM)
    dest = tmp_path / "backups"
    good = backup.manual_backup(db, dest, clock.now(), TZ)
    svc.create_kid("Ben", "2222", "daily", {"daily": 45}, "#f0803c", SYSTEM)
    db.close()  # the app is stopped
    db_path = tmp_path / "screentime.db"

    safety = backup.restore(good, db_path, dest, clock.now() + 60, TZ)
    assert kids_in(db_path) == ["Anna"]
    assert kids_in(safety) == ["Anna", "Ben"] and safety.name.startswith("before-restore-")
    assert not (tmp_path / "screentime.db-wal").exists()
    assert kids_in(db_path) == [k["name"] for k in ScreenTime(Database(db_path), clock, TZ).list_kids()]


def test_restore_refuses_while_app_seems_to_run(live, tmp_path, clock):
    db, _ = live
    dest = tmp_path / "backups"
    good = backup.manual_backup(db, dest, clock.now(), TZ)
    with pytest.raises(BackupError, match="still running"):
        backup.restore(good, tmp_path / "screentime.db", dest, clock.now(), TZ)


def test_restore_rejects_a_file_that_is_not_a_backup(live, tmp_path, clock):
    db, _ = live
    db.close()
    junk = tmp_path / "junk.db"
    junk.write_bytes(b"not a database at all" * 100)
    with pytest.raises(BackupError):
        backup.restore(junk, tmp_path / "screentime.db", tmp_path / "backups", clock.now(), TZ)
    other = tmp_path / "other.db"
    sqlite3.connect(other).execute("CREATE TABLE x(y)").connection.close()
    with pytest.raises(BackupError, match="screen time"):
        backup.restore(other, tmp_path / "screentime.db", tmp_path / "backups", clock.now(), TZ)


def test_find_backup_by_name(live, tmp_path, clock):
    db, _ = live
    dest = tmp_path / "backups"
    p = backup.daily_backup(db, dest, clock.now(), TZ, keep=14)
    assert backup.find(dest, "daily-2026-12-14.db") == p
    assert backup.find(dest, "daily-2026-12-14") == p
    assert backup.find(dest, str(p)) == p
    with pytest.raises(BackupError):
        backup.find(dest, "nope")
    assert backup.list_backups(dest) == [p]


def test_scheduler_run_once_and_failure_is_contained(live, tmp_path, clock):
    db, _ = live
    s = backup.BackupScheduler(db, tmp_path / "backups", clock, TZ, keep=14)
    assert s.run_once().name == "daily-2026-12-14.db"
    assert s.run_once() is None
    (tmp_path / "blocked").write_text("a file, not a folder")
    bad = backup.BackupScheduler(db, tmp_path / "blocked", clock, TZ, keep=14)
    assert bad.run_once() is None and bad.last_error


def test_settings_backup_keep(tmp_path):
    from screentime.config import Settings
    assert Settings.from_env({"DATA_DIR": str(tmp_path)}).backup_keep == 14
    s = Settings.from_env({"DATA_DIR": str(tmp_path), "BACKUP_KEEP": "0"})
    assert s.backup_keep == 0 and s.backup_dir == tmp_path.resolve() / "backups"


def test_app_has_backup_scheduler(tmp_path, clock):
    from .web_helpers import make_client
    client, app = make_client(tmp_path, clock)
    assert app.state.backups.dest_dir.name == "backups"


def test_backups_are_single_files(live, tmp_path, clock):
    db, _ = live
    dest = tmp_path / "backups"
    p = backup.manual_backup(db, dest, clock.now(), TZ)
    backup.check(p)
    kids_in(p)
    assert sorted(x.name for x in dest.iterdir()) == [p.name]  # no -wal / -shm beside it
    assert p.read_bytes()[18] == 1  # file header: rollback journal, not WAL (WAL is 2)
