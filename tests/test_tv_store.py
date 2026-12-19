import sqlite3

from screentime.db import Database
from screentime.router.base import ClientInfo
from screentime.tv import store


def test_configure_and_get(db, tv):
    assert store.get(db, tv) is None
    store.configure(db, tv, "lgwebos", None)
    cfg = store.get(db, tv)
    assert cfg.kind == "lgwebos" and cfg.status == "unpaired" and cfg.host is None and not cfg.paired
    store.set_status(db, tv, "paired", key="k1")
    assert store.get(db, tv).paired
    store.configure(db, tv, "lgwebos", "10.0.0.9")  # changing the address keeps the pairing
    cfg = store.get(db, tv)
    assert cfg.paired and cfg.client_key == "k1" and cfg.host == "10.0.0.9"
    assert [t.device_id for t in store.all_tvs(db)] == [tv]


def test_kind_none_forgets_key(db, tv):
    store.configure(db, tv, "lgwebos", None)
    store.set_status(db, tv, "paired", key="k1")
    store.configure(db, tv, None, None)
    assert store.get(db, tv) is None
    store.configure(db, tv, "lgwebos", None)
    assert store.get(db, tv).client_key is None


def test_set_status_without_key_keeps_key(db, tv):
    store.configure(db, tv, "lgwebos", None)
    store.set_status(db, tv, "paired", key="k1")
    store.set_status(db, tv, "pairing")
    assert store.get(db, tv).client_key == "k1"
    store.set_status(db, tv, "key_rejected", key=None)
    assert store.get(db, tv).client_key is None


def test_manual_host_wins_over_seen(db, tv):
    store.configure(db, tv, "lgwebos", None)
    store.record_seen_hosts(db, [ClientInfo("AA-BB-CC-DD-EE-01", "10.0.0.5", "tv")])
    assert store.get(db, tv).host == "10.0.0.5"
    store.configure(db, tv, "lgwebos", "10.0.0.9")
    assert store.get(db, tv).host == "10.0.0.9"


def test_record_seen_hosts_matches_device_macs(db, svc, admin, tv):
    other = svc.create_device("Tablet", ["aa:bb:cc:dd:ee:02"], admin)
    store.configure(db, tv, "lgwebos", None)
    clients = [ClientInfo("AA-BB-CC-DD-EE-02", "10.0.0.2", "tablet"),
               ClientInfo("AA-BB-CC-DD-EE-01", "10.0.0.1", "tv")]
    store.record_seen_hosts(db, clients)
    assert store.get(db, tv).host_seen == "10.0.0.1"
    assert store.get(db, other) is None
    store.record_seen_hosts(db, [])  # a TV that dropped off the list keeps its last address
    assert store.get(db, tv).host_seen == "10.0.0.1"


def test_deleted_device_not_listed(db, svc, admin, tv):
    store.configure(db, tv, "lgwebos", None)
    svc.delete_device(tv, admin)
    assert store.all_tvs(db) == []


def test_handled_and_off_records(db, tv):
    store.configure(db, tv, "lgwebos", None)
    store.mark_handled(db, tv, 100)
    store.record_off(db, tv, 105, "unreachable")
    cfg = store.get(db, tv)
    assert (cfg.handled_end_at, cfg.last_off_at, cfg.last_off_result) == (100, 105, "unreachable")


def test_repr_hides_key(db, tv):
    store.configure(db, tv, "lgwebos", None)
    store.set_status(db, tv, "paired", key="super-secret")
    assert "super-secret" not in repr(store.get(db, tv))


def test_migration_from_v1(tmp_path):
    from screentime.db import MIGRATIONS

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(MIGRATIONS[0] + "; PRAGMA user_version = 1;")
    conn.execute("INSERT INTO devices(name, created_at) VALUES ('TV', 1)")
    conn.execute("INSERT INTO kids(name, pin_hash, schedule_mode, mon, tue, wed, thu, fri, sat, sun, created_at) "
                 "VALUES ('Kid', 'x', 'daily', 1, 1, 1, 1, 1, 1, 1, 1)")
    conn.execute("INSERT INTO sessions(kid_id, device_id, started_at, planned_end_at, planned_end_reason) "
                 "VALUES (1, 1, 1, 2, 'time_up')")
    conn.commit()
    conn.close()
    db = Database(path)
    assert db.one("SELECT name FROM devices")["name"] == "TV"
    assert db.query("SELECT * FROM tvs") == []
    assert db.one("SELECT closed_at FROM sessions")["closed_at"] is None


def test_save_watch(db, tv):
    store.configure(db, tv, "lgwebos", None)
    cfg = store.get(db, tv)
    assert (cfg.watch_kind, cfg.watch_id, cfg.watch_last_on_at) == (None, None, None)
    store.save_watch(db, tv, "unlock", 7, 1234)
    cfg = store.get(db, tv)
    assert (cfg.watch_kind, cfg.watch_id, cfg.watch_last_on_at) == ("unlock", 7, 1234)
