"""Database backups: a safe copy once a day, copies on demand, and restore.

Backups are plain SQLite files in ``DATA_DIR/backups``:

- ``daily-YYYY-MM-DD.db``: taken automatically, the newest ``keep`` are kept;
- ``manual-YYYY-MM-DD-HHMMSS.db``: ``screentime backup``, never deleted by the app;
- ``before-restore-YYYY-MM-DD-HHMMSS.db``: the database as it was just before a restore.

Copies use SQLite's online backup, so they are consistent even while the app runs.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
from pathlib import Path
from zoneinfo import ZoneInfo

from .clock import Clock, local_dt
from .db import SCHEMA_VERSION, Database

log = logging.getLogger(__name__)

DAILY = "daily-"
MANUAL = "manual-"
BEFORE_RESTORE = "before-restore-"


class BackupError(Exception):
    pass


def _write(copy_into, dest_dir: Path, name: str) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    final = dest_dir / name
    tmp = dest_dir / (name + ".tmp")
    tmp.unlink(missing_ok=True)
    target = sqlite3.connect(tmp)
    try:
        copy_into(target)
        target.execute("PRAGMA journal_mode = DELETE")  # a backup is one self-contained file
    finally:
        target.close()
    tmp.chmod(0o600)
    os.replace(tmp, final)
    return final


def _stamp(now: int, tz: ZoneInfo) -> str:
    return local_dt(now, tz).strftime("%Y-%m-%d-%H%M%S")


def daily_backup(db: Database, dest_dir: Path, now: int, tz: ZoneInfo, keep: int) -> Path | None:
    """Take today's backup unless it exists; then keep only the newest ``keep`` daily ones."""
    name = f"{DAILY}{local_dt(now, tz):%Y-%m-%d}.db"
    if (dest_dir / name).exists():
        return None
    path = _write(db.backup_to, dest_dir, name)
    prune(dest_dir, keep)
    return path


def manual_backup(db: Database, dest_dir: Path, now: int, tz: ZoneInfo) -> Path:
    return _write(db.backup_to, dest_dir, f"{MANUAL}{_stamp(now, tz)}.db")


def prune(dest_dir: Path, keep: int) -> None:
    daily = sorted(dest_dir.glob(f"{DAILY}*.db"))
    for old in daily[:max(0, len(daily) - keep)]:
        old.unlink(missing_ok=True)


def list_backups(dest_dir: Path) -> list[Path]:
    """All backups, newest first."""
    if not dest_dir.is_dir():
        return []
    return sorted((p for p in dest_dir.glob("*.db")), key=lambda p: p.stat().st_mtime, reverse=True)


def find(dest_dir: Path, name_or_path: str) -> Path:
    for candidate in (Path(name_or_path), dest_dir / name_or_path, dest_dir / f"{name_or_path}.db"):
        if candidate.is_file():
            return candidate
    raise BackupError(f"No backup called '{name_or_path}' in {dest_dir}")


def check(path: Path) -> None:
    """Raise BackupError unless ``path`` is an intact screen-time database this version can open."""
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            ok = con.execute("PRAGMA integrity_check").fetchone()[0]
            version = con.execute("PRAGMA user_version").fetchone()[0]
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        finally:
            con.close()
    except sqlite3.DatabaseError as e:
        raise BackupError(f"{path.name} isn't a readable database ({e})") from None
    if ok != "ok":
        raise BackupError(f"{path.name} is damaged ({ok})")
    if not {"kids", "devices", "sessions"} <= tables or version < 1:
        raise BackupError(f"{path.name} isn't a screen time database")
    if version > SCHEMA_VERSION:
        raise BackupError(f"{path.name} comes from a newer version of the app; update the app first")


def restore(src: Path, db_path: Path, dest_dir: Path, now: int, tz: ZoneInfo, *, force: bool = False) -> Path | None:
    """Replace the database with ``src``. The app must be stopped.

    Returns the safety copy of the database as it was before, or None if there was none.
    """
    check(src)
    wal = Path(f"{db_path}-wal")
    if wal.exists() and not force:
        raise BackupError("The app seems to be still running (screentime.db-wal exists). Stop it first, "
                          "or use --force if you're sure it's stopped.")
    safety = None
    if db_path.exists():
        def copy_current(target: sqlite3.Connection) -> None:
            cur = sqlite3.connect(db_path)
            try:
                cur.backup(target)
            finally:
                cur.close()
        safety = _write(copy_current, dest_dir, f"{BEFORE_RESTORE}{_stamp(now, tz)}.db")
    tmp = db_path.with_name(db_path.name + ".restore")
    tmp.write_bytes(src.read_bytes())
    for leftover in (wal, Path(f"{db_path}-shm")):
        leftover.unlink(missing_ok=True)
    os.replace(tmp, db_path)
    return safety


class BackupScheduler:
    """Background thread: makes the daily backup at start-up and within an hour after midnight."""

    def __init__(self, db: Database, dest_dir: Path, clock: Clock, tz: ZoneInfo, keep: int,
                 check_every: int = 3600) -> None:
        self.db, self.dest_dir, self.clock, self.tz, self.keep = db, dest_dir, clock, tz, keep
        self.check_every = check_every
        self.last_error: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def run_once(self) -> Path | None:
        try:
            path = daily_backup(self.db, self.dest_dir, self.clock.now(), self.tz, self.keep)
            self.last_error = None
            if path:
                log.info("backup written: %s", path.name)
            return path
        except Exception as e:  # a failed backup must never take the app down
            self.last_error = f"{type(e).__name__}: {e}"
            log.exception("daily backup failed")
            return None

    def start(self) -> None:
        if self.keep <= 0 or (self._thread and self._thread.is_alive()):
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="backups", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=10)

    def _run(self) -> None:
        while not self._stop.is_set():
            self.run_once()
            self._stop.wait(self.check_every)
