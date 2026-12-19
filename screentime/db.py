"""SQLite storage: one shared connection guarded by a re-entrant lock.

The app is tiny (a handful of users), so a single connection serialised by a
lock is simpler and safer than a pool. Every public method takes the lock.
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SCHEMA_VERSION = 3

MIGRATIONS: list[str] = [
    # 1: initial schema
    """
    CREATE TABLE admins (
        id INTEGER PRIMARY KEY,
        username TEXT NOT NULL UNIQUE COLLATE NOCASE,
        password_hash TEXT NOT NULL,
        session_version INTEGER NOT NULL DEFAULT 1,
        failed_attempts INTEGER NOT NULL DEFAULT 0,
        locked_until INTEGER,
        created_at INTEGER NOT NULL,
        deleted_at INTEGER
    );
    CREATE TABLE kids (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        color TEXT NOT NULL DEFAULT '#4f7cff',
        pin_hash TEXT NOT NULL,
        schedule_mode TEXT NOT NULL CHECK (schedule_mode IN ('daily', 'weekday_weekend', 'per_day')),
        mon INTEGER NOT NULL, tue INTEGER NOT NULL, wed INTEGER NOT NULL, thu INTEGER NOT NULL,
        fri INTEGER NOT NULL, sat INTEGER NOT NULL, sun INTEGER NOT NULL,
        failed_pin_attempts INTEGER NOT NULL DEFAULT 0,
        pin_locked_until INTEGER,
        created_at INTEGER NOT NULL,
        deleted_at INTEGER
    );
    CREATE TABLE allowance_overrides (
        kid_id INTEGER NOT NULL REFERENCES kids(id),
        date TEXT NOT NULL,
        minutes INTEGER NOT NULL,
        PRIMARY KEY (kid_id, date)
    );
    CREATE TABLE bonuses (
        id INTEGER PRIMARY KEY,
        kid_id INTEGER NOT NULL REFERENCES kids(id),
        date TEXT NOT NULL,
        minutes INTEGER NOT NULL,
        note TEXT NOT NULL DEFAULT '',
        admin_id INTEGER REFERENCES admins(id),
        created_at INTEGER NOT NULL
    );
    CREATE INDEX bonuses_kid_date ON bonuses(kid_id, date);
    CREATE TABLE devices (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        created_at INTEGER NOT NULL,
        deleted_at INTEGER
    );
    CREATE TABLE device_macs (
        id INTEGER PRIMARY KEY,
        device_id INTEGER NOT NULL REFERENCES devices(id),
        mac TEXT NOT NULL,
        preexisting_block INTEGER,
        released INTEGER NOT NULL DEFAULT 0
    );
    CREATE UNIQUE INDEX device_macs_active_mac ON device_macs(mac) WHERE released = 0;
    CREATE TABLE sessions (
        id INTEGER PRIMARY KEY,
        kid_id INTEGER NOT NULL REFERENCES kids(id),
        device_id INTEGER NOT NULL REFERENCES devices(id),
        started_at INTEGER NOT NULL,
        planned_end_at INTEGER NOT NULL,
        planned_end_reason TEXT NOT NULL,
        ended_at INTEGER,
        end_reason TEXT
    );
    CREATE INDEX sessions_open ON sessions(ended_at);
    CREATE TABLE unlocks (
        id INTEGER PRIMARY KEY,
        device_id INTEGER NOT NULL REFERENCES devices(id),
        admin_id INTEGER REFERENCES admins(id),
        started_at INTEGER NOT NULL,
        planned_end_at INTEGER NOT NULL,
        planned_end_reason TEXT NOT NULL,
        ended_at INTEGER,
        end_reason TEXT
    );
    CREATE TABLE bedtime (
        weekday INTEGER PRIMARY KEY CHECK (weekday BETWEEN 0 AND 6),
        enabled INTEGER NOT NULL DEFAULT 0,
        start TEXT NOT NULL DEFAULT '20:30',
        "end" TEXT NOT NULL DEFAULT '07:00'
    );
    INSERT INTO bedtime(weekday) VALUES (0), (1), (2), (3), (4), (5), (6);
    CREATE TABLE audit_log (
        id INTEGER PRIMARY KEY,
        at INTEGER NOT NULL,
        actor_type TEXT NOT NULL CHECK (actor_type IN ('kid', 'admin', 'system')),
        actor_id INTEGER,
        actor_name TEXT NOT NULL,
        device_id INTEGER,
        action TEXT NOT NULL,
        details TEXT NOT NULL DEFAULT '{}'
    );
    CREATE INDEX audit_log_at ON audit_log(at);
    CREATE TABLE app_state (
        key TEXT PRIMARY KEY,
        value TEXT
    );
    """,
    # 2: TV control (LG webOS)
    """
    CREATE TABLE tvs (
        device_id INTEGER PRIMARY KEY REFERENCES devices(id),
        kind TEXT NOT NULL,
        host_manual TEXT,
        host_seen TEXT,
        client_key TEXT,
        status TEXT NOT NULL DEFAULT 'unpaired',
        handled_end_at INTEGER,
        last_off_at INTEGER,
        last_off_result TEXT
    );
    """,
    # 3: a TV switched off ends its session or unlock. closed_at: when the app ended it, if that's
    # later than ended_at. watch_*: the window the TV was last seen on in, and when.
    """
    ALTER TABLE sessions ADD COLUMN closed_at INTEGER;
    ALTER TABLE unlocks ADD COLUMN closed_at INTEGER;
    ALTER TABLE tvs ADD COLUMN watch_kind TEXT;
    ALTER TABLE tvs ADD COLUMN watch_id INTEGER;
    ALTER TABLE tvs ADD COLUMN watch_last_on_at INTEGER;
    """,
]
assert len(MIGRATIONS) == SCHEMA_VERSION


class Database:
    def __init__(self, path: str | Path) -> None:
        self._lock = threading.RLock()
        self._depth = 0
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        if str(path) != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL")
        self._migrate()

    def _migrate(self) -> None:
        with self._lock:
            current = self._conn.execute("PRAGMA user_version").fetchone()[0]
            for version in range(current + 1, SCHEMA_VERSION + 1):
                self._conn.executescript(
                    "BEGIN;" + MIGRATIONS[version - 1] + f"; PRAGMA user_version = {version}; COMMIT;"
                )

    @contextmanager
    def tx(self) -> Iterator[None]:
        """A write transaction. Nested calls join the outer transaction."""
        with self._lock:
            outer = self._depth == 0
            if outer:
                self._conn.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield
            except BaseException:
                self._depth -= 1
                if outer:
                    self._conn.execute("ROLLBACK")
                raise
            else:
                self._depth -= 1
                if outer:
                    self._conn.execute("COMMIT")

    def execute(self, sql: str, params: Any = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, params)

    def query(self, sql: str, params: Any = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def one(self, sql: str, params: Any = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, params).fetchone()

    def backup_to(self, target: sqlite3.Connection) -> None:
        """Copy the whole database (including what is still in the WAL) into ``target``."""
        with self._lock:
            self._conn.backup(target)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def get_state(self, key: str, default: str | None = None) -> str | None:
        row = self.one("SELECT value FROM app_state WHERE key = ?", (key,))
        return row["value"] if row else default

    def set_state(self, key: str, value: str | None) -> None:
        if value is None:
            self.execute("DELETE FROM app_state WHERE key = ?", (key,))
        else:
            self.execute(
                "INSERT INTO app_state(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()
