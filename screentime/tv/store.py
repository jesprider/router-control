"""Per-device TV settings: kind, address, pairing key and what happened last.

The pairing key is a credential: it is never shown, logged or put in the
audit log, and ``TvConfig.__repr__`` leaves it out.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..db import Database
from ..router.base import ClientInfo

KINDS = {"lgwebos": "LG webOS TV"}
_KEEP = object()


@dataclass(frozen=True)
class TvConfig:
    device_id: int
    kind: str
    host_manual: str | None
    host_seen: str | None
    client_key: str | None = field(repr=False)
    status: str
    handled_end_at: int | None
    last_off_at: int | None
    last_off_result: str | None
    watch_kind: str | None = None
    watch_id: int | None = None
    watch_last_on_at: int | None = None

    @property
    def host(self) -> str | None:
        return self.host_manual or self.host_seen

    @property
    def paired(self) -> bool:
        return self.status == "paired" and bool(self.client_key)


_FIELDS = ("device_id", "kind", "host_manual", "host_seen", "client_key", "status", "handled_end_at",
           "last_off_at", "last_off_result", "watch_kind", "watch_id", "watch_last_on_at")


def _row(r) -> TvConfig:
    return TvConfig(**{f: r[f] for f in _FIELDS})


def get(db: Database, device_id: int) -> TvConfig | None:
    r = db.one("SELECT * FROM tvs WHERE device_id = ?", (device_id,))
    return _row(r) if r else None


def all_tvs(db: Database) -> list[TvConfig]:
    return [_row(r) for r in db.query(
        "SELECT t.* FROM tvs t JOIN devices d ON d.id = t.device_id WHERE d.deleted_at IS NULL "
        "ORDER BY t.device_id")]


def configure(db: Database, device_id: int, kind: str | None, host_manual: str | None) -> None:
    """Set a device's TV kind and optional fixed address. ``kind=None`` forgets the TV and its key."""
    with db.tx():
        if kind is None:
            db.execute("DELETE FROM tvs WHERE device_id = ?", (device_id,))
            return
        if kind not in KINDS:
            raise ValueError(f"unknown TV kind {kind!r}")
        db.execute(
            "INSERT INTO tvs(device_id, kind, host_manual) VALUES (?, ?, ?) "
            "ON CONFLICT(device_id) DO UPDATE SET kind = excluded.kind, host_manual = excluded.host_manual",
            (device_id, kind, host_manual or None))


def record_seen_hosts(db: Database, clients: list[ClientInfo]) -> None:
    """Remember each TV's address from the router's client list (matched by the device's MACs)."""
    by_mac = {c.mac: c.ip for c in clients if c.ip}
    with db.tx():
        for r in db.query("SELECT t.device_id, m.mac FROM tvs t JOIN device_macs m "
                          "ON m.device_id = t.device_id AND m.released = 0"):
            ip = by_mac.get(r["mac"])
            if ip:
                db.execute("UPDATE tvs SET host_seen = ? WHERE device_id = ?", (ip, r["device_id"]))


def set_status(db: Database, device_id: int, status: str, key=_KEEP) -> None:
    if key is _KEEP:
        db.execute("UPDATE tvs SET status = ? WHERE device_id = ?", (status, device_id))
    else:
        db.execute("UPDATE tvs SET status = ?, client_key = ? WHERE device_id = ?", (status, key, device_id))


def mark_handled(db: Database, device_id: int, end_at: int) -> None:
    db.execute("UPDATE tvs SET handled_end_at = ? WHERE device_id = ?", (end_at, device_id))


def record_off(db: Database, device_id: int, at: int, result: str) -> None:
    db.execute("UPDATE tvs SET last_off_at = ?, last_off_result = ? WHERE device_id = ?", (at, result, device_id))


def save_watch(db: Database, device_id: int, kind: str, window_id: int, last_on_at: int) -> None:
    """Remember that the TV was on at ``last_on_at`` during this session or unlock."""
    db.execute("UPDATE tvs SET watch_kind = ?, watch_id = ?, watch_last_on_at = ? WHERE device_id = ?",
               (kind, window_id, last_on_at, device_id))
