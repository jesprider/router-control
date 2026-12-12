"""Audit log writes, queries and usage stats."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from .clock import local_date

if TYPE_CHECKING:
    from .db import Database
    from .service import Actor

RETENTION_SECONDS = 365 * 86400


def log(db: "Database", at: int, actor: "Actor", action: str, device_id: int | None = None,
        **details: Any) -> None:
    db.execute(
        "INSERT INTO audit_log(at, actor_type, actor_id, actor_name, device_id, action, details) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (at, actor.type, actor.id, actor.name, device_id, action, json.dumps(details, sort_keys=True)),
    )


def purge(db: "Database", now: int) -> None:
    db.execute("DELETE FROM audit_log WHERE at < ?", (now - RETENTION_SECONDS,))


def query(db: "Database", *, actor_type: str | None = None, actor_id: int | None = None,
          start: int | None = None, end: int | None = None, limit: int = 200) -> list[dict]:
    where, params = [], []
    if actor_type:
        where.append("a.actor_type = ?")
        params.append(actor_type)
    if actor_id is not None:
        where.append("a.actor_id = ?")
        params.append(actor_id)
    if start is not None:
        where.append("a.at >= ?")
        params.append(start)
    if end is not None:
        where.append("a.at < ?")
        params.append(end)
    sql = ("SELECT a.*, d.name AS device_name FROM audit_log a LEFT JOIN devices d ON d.id = a.device_id"
           + (" WHERE " + " AND ".join(where) if where else "")
           + " ORDER BY a.at DESC, a.id DESC LIMIT ?")
    rows = db.query(sql, (*params, limit))
    out = []
    for r in rows:
        item = dict(r)
        item["details"] = json.loads(r["details"] or "{}")
        out.append(item)
    return out


def _clip(started: int, ended: int, start: int, end: int) -> int:
    return max(0, min(ended, end) - max(started, start))


def display_name(username: str) -> str:
    """Deleted admins keep their row with a suffixed username; show the original."""
    return username.split("~", 1)[0]


def stats(db: "Database", start: int, end: int, now: int, tz: ZoneInfo) -> dict:
    kids: dict[int, dict] = {}
    for k in db.query("SELECT id, name, color, deleted_at FROM kids ORDER BY name"):
        kids[k["id"]] = {"id": k["id"], "name": k["name"], "color": k["color"], "deleted": bool(k["deleted_at"]),
                         "used_s": 0, "bonus_min": 0, "per_day": {}}
    for s in db.query(
        "SELECT kid_id, started_at, COALESCE(ended_at, MIN(?, planned_end_at)) AS e FROM sessions "
        "WHERE started_at < ? AND COALESCE(ended_at, ?) > ?", (now, end, now, start)
    ):
        used = _clip(s["started_at"], s["e"], start, end)
        if not used:
            continue
        k = kids[s["kid_id"]]
        k["used_s"] += used
        day = local_date(max(s["started_at"], start), tz)
        k["per_day"][day] = k["per_day"].get(day, 0) + used
    for b in db.query("SELECT kid_id, SUM(minutes) AS m FROM bonuses WHERE created_at >= ? AND created_at < ? "
                      "GROUP BY kid_id", (start, end)):
        kids[b["kid_id"]]["bonus_min"] = b["m"]

    admins: dict[int, dict] = {}
    for a in db.query("SELECT id, username, deleted_at FROM admins ORDER BY username"):
        admins[a["id"]] = {"id": a["id"], "name": display_name(a["username"]), "deleted": bool(a["deleted_at"]),
                           "unlocked_s": 0, "bonus_given_min": 0}
    for u in db.query(
        "SELECT admin_id, started_at, COALESCE(ended_at, MIN(?, planned_end_at)) AS e FROM unlocks "
        "WHERE admin_id IS NOT NULL AND started_at < ? AND COALESCE(ended_at, ?) > ?", (now, end, now, start)
    ):
        admins[u["admin_id"]]["unlocked_s"] += _clip(u["started_at"], u["e"], start, end)
    for b in db.query("SELECT admin_id, SUM(minutes) AS m FROM bonuses WHERE admin_id IS NOT NULL "
                      "AND created_at >= ? AND created_at < ? GROUP BY admin_id", (start, end)):
        admins[b["admin_id"]]["bonus_given_min"] = b["m"]

    def keep(item: dict, *fields: str) -> bool:
        return not item["deleted"] or any(item[f] for f in fields)

    return {
        "kids": [k for k in kids.values() if keep(k, "used_s", "bonus_min")],
        "admins": [a for a in admins.values() if keep(a, "unlocked_s", "bonus_given_min")],
    }
