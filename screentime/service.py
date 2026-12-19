"""The screen-time rules: kids, devices, sessions, admin unlocks, bonuses and admins.

The database is the source of truth. Router state is derived from it by
``controlled_macs`` and applied elsewhere (``router.sync``). Every change that
affects the router calls ``on_change`` so the sync can react straight away.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date, time
from typing import Callable
from zoneinfo import ZoneInfo

from . import audit
from .clock import Clock, day_bounds, local_date, next_midnight
from .db import Database
from .macs import normalize_mac
from .schedule import (
    WEEKDAYS,
    Bedtime,
    base_minutes,
    expand_schedule,
    in_bedtime,
    plan_end,
)
from .tv.plan import ClosedWindow, Window
from .security import LOCKOUT_SECONDS, MAX_ATTEMPTS, hash_secret, verify_secret


class RuleError(Exception):
    def __init__(self, code: str, message: str = "", **info) -> None:
        super().__init__(message or code)
        self.code = code
        self.info = info


@dataclass(frozen=True)
class Actor:
    type: str  # 'kid' | 'admin' | 'system'
    id: int | None
    name: str


SYSTEM = Actor("system", None, "system")

_PIN = re.compile(r"\d{4,8}")
_USERNAME = re.compile(r"[A-Za-z0-9._-]{1,32}")
_HHMM = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
_COLOR = re.compile(r"#[0-9a-fA-F]{6}")


class ScreenTime:
    def __init__(self, db: Database, clock: Clock, tz: ZoneInfo,
                 on_change: Callable[[], None] = lambda: None) -> None:
        self.db = db
        self.clock = clock
        self.tz = tz
        self.on_change = on_change

    # ------------------------------------------------------------------ helpers

    def now(self) -> int:
        return self.clock.now()

    def today(self) -> str:
        return local_date(self.now(), self.tz)

    def _log(self, actor: Actor, action: str, device_id: int | None = None, at: int | None = None, **details):
        audit.log(self.db, self.now() if at is None else at, actor, action, device_id, **details)

    def _kid_row(self, kid_id: int):
        row = self.db.one("SELECT * FROM kids WHERE id = ? AND deleted_at IS NULL", (kid_id,))
        if not row:
            raise RuleError("not_found", "Kid not found")
        return row

    def _device_row(self, device_id: int):
        row = self.db.one("SELECT * FROM devices WHERE id = ? AND deleted_at IS NULL", (device_id,))
        if not row:
            raise RuleError("not_found", "Device not found")
        return row

    @staticmethod
    def _kid_dict(row) -> dict:
        d = {k: row[k] for k in row.keys() if k != "pin_hash"}
        d["days"] = {w: row[w] for w in WEEKDAYS}
        return d

    def _kid_actor(self, kid_id: int) -> Actor:
        row = self.db.one("SELECT name FROM kids WHERE id = ?", (kid_id,))
        return Actor("kid", kid_id, row["name"] if row else f"kid {kid_id}")

    # ------------------------------------------------------------------ expiry

    def _expire(self) -> bool:
        """Close sessions and unlocks whose planned end has passed, at their planned end."""
        now = self.now()
        changed = False
        with self.db.tx():
            for s in self.db.query("SELECT * FROM sessions WHERE ended_at IS NULL AND planned_end_at <= ?", (now,)):
                self._close_session(s, s["planned_end_at"], s["planned_end_reason"], SYSTEM)
                changed = True
            for u in self.db.query("SELECT * FROM unlocks WHERE ended_at IS NULL AND planned_end_at <= ?", (now,)):
                self._close_unlock(u, u["planned_end_at"], u["planned_end_reason"], SYSTEM)
                changed = True
        return changed

    def tick(self) -> bool:
        changed = self._expire()
        audit.purge(self.db, self.now())
        return changed

    def _close_session(self, s, at: int, reason: str, actor: Actor) -> None:
        self.db.execute("UPDATE sessions SET ended_at = ?, end_reason = ? WHERE id = ? AND ended_at IS NULL",
                        (at, reason, s["id"]))
        self._log(actor, "session_end", s["device_id"], at=at, kid=self._kid_actor(s["kid_id"]).name,
                  reason=reason, minutes=round((at - s["started_at"]) / 60, 1))

    def _close_unlock(self, u, at: int, reason: str, actor: Actor) -> None:
        self.db.execute("UPDATE unlocks SET ended_at = ?, end_reason = ? WHERE id = ? AND ended_at IS NULL",
                        (at, reason, u["id"]))
        self._log(actor, "unlock_end", u["device_id"], at=at, reason=reason,
                  minutes=round((at - u["started_at"]) / 60, 1))

    def _open_session_for_device(self, device_id: int):
        return self.db.one("SELECT * FROM sessions WHERE device_id = ? AND ended_at IS NULL", (device_id,))

    def _open_session_for_kid(self, kid_id: int):
        return self.db.one("SELECT * FROM sessions WHERE kid_id = ? AND ended_at IS NULL", (kid_id,))

    def _open_unlock(self, device_id: int):
        return self.db.one("SELECT * FROM unlocks WHERE device_id = ? AND ended_at IS NULL", (device_id,))

    # ------------------------------------------------------------------ PINs

    def verify_kid_pin(self, kid_id: int, pin: str) -> None:
        now = self.now()
        with self.db.tx():
            kid = self._kid_row(kid_id)
            if kid["pin_locked_until"] and kid["pin_locked_until"] > now:
                raise RuleError("pin_locked", until=kid["pin_locked_until"])
            if verify_secret(kid["pin_hash"], pin or ""):
                self.db.execute("UPDATE kids SET failed_pin_attempts = 0, pin_locked_until = NULL WHERE id = ?",
                                (kid_id,))
                return
            attempts = kid["failed_pin_attempts"] + 1
            if attempts >= MAX_ATTEMPTS:
                self.db.execute("UPDATE kids SET failed_pin_attempts = 0, pin_locked_until = ? WHERE id = ?",
                                (now + LOCKOUT_SECONDS, kid_id))
                self._log(self._kid_actor(kid_id), "pin_locked")
                locked = True
            else:
                self.db.execute("UPDATE kids SET failed_pin_attempts = ? WHERE id = ?", (attempts, kid_id))
                locked = False
        # Raise outside the transaction so the counter update is committed.
        if locked:
            raise RuleError("pin_locked", until=now + LOCKOUT_SECONDS)
        raise RuleError("bad_pin")

    # ------------------------------------------------------------------ kids

    @staticmethod
    def _validate_pin(pin: str) -> str:
        if not _PIN.fullmatch(pin or ""):
            raise RuleError("invalid", "PIN must be 4 to 8 digits")
        return pin

    @staticmethod
    def _days(mode: str, fields: dict) -> dict[str, int]:
        try:
            return expand_schedule(mode, **fields)
        except (ValueError, TypeError, KeyError) as e:
            raise RuleError("invalid", f"Invalid schedule: {e}") from e

    @staticmethod
    def _validate_name(name: str) -> str:
        name = (name or "").strip()
        if not 1 <= len(name) <= 40:
            raise RuleError("invalid", "Name must be 1 to 40 characters")
        return name

    @staticmethod
    def _validate_color(color: str) -> str:
        if not _COLOR.fullmatch(color or ""):
            raise RuleError("invalid", "Colour must look like #4f7cff")
        return color

    def create_kid(self, name: str, pin: str, mode: str, fields: dict, color: str, actor: Actor) -> int:
        name = self._validate_name(name)
        days = self._days(mode, fields)
        self._validate_pin(pin)
        color = self._validate_color(color)
        with self.db.tx():
            cur = self.db.execute(
                "INSERT INTO kids(name, color, pin_hash, schedule_mode, mon, tue, wed, thu, fri, sat, sun, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (name, color, hash_secret(pin), mode, *(days[w] for w in WEEKDAYS), self.now()),
            )
            self._log(actor, "kid_create", kid=name, mode=mode, days=days)
        return cur.lastrowid

    def update_kid(self, kid_id: int, *, name: str | None = None, color: str | None = None,
                   mode: str | None = None, days: dict | None = None, actor: Actor) -> None:
        with self.db.tx():
            kid = self._kid_row(kid_id)
            changes: dict = {}
            if name is not None:
                changes["name"] = self._validate_name(name)
            if color is not None:
                changes["color"] = self._validate_color(color)
            if mode is not None:
                expanded = self._days(mode, days or {})
                changes["schedule_mode"] = mode
                changes.update(expanded)
            if not changes:
                return
            sets = ", ".join(f"{k} = ?" for k in changes)
            self.db.execute(f"UPDATE kids SET {sets} WHERE id = ?", (*changes.values(), kid_id))
            self._log(actor, "kid_update", kid=changes.get("name", kid["name"]), changes=changes)
            self.replan_running(kid_id)

    def set_pin(self, kid_id: int, pin: str, actor: Actor) -> None:
        self._validate_pin(pin)
        with self.db.tx():
            kid = self._kid_row(kid_id)
            self.db.execute("UPDATE kids SET pin_hash = ?, failed_pin_attempts = 0, pin_locked_until = NULL "
                            "WHERE id = ?", (hash_secret(pin), kid_id))
            self._log(actor, "kid_pin_change", kid=kid["name"])

    def delete_kid(self, kid_id: int, actor: Actor) -> None:
        with self.db.tx():
            kid = self._kid_row(kid_id)
            s = self._open_session_for_kid(kid_id)
            if s:
                self._close_session(s, self.now(), "admin_end", actor)
            self.db.execute("UPDATE kids SET deleted_at = ? WHERE id = ?", (self.now(), kid_id))
            self._log(actor, "kid_delete", kid=kid["name"])
        self.on_change()

    def list_kids(self) -> list[dict]:
        return [self._kid_dict(r) for r in self.db.query("SELECT * FROM kids WHERE deleted_at IS NULL ORDER BY name")]

    def get_kid(self, kid_id: int) -> dict:
        return self._kid_dict(self._kid_row(kid_id))

    def set_override(self, kid_id: int, date_str: str, minutes: int | None, actor: Actor) -> None:
        try:
            d = date.fromisoformat(date_str)
        except (TypeError, ValueError) as e:
            raise RuleError("invalid", "Invalid date") from e
        if d.isoformat() < self.today():
            raise RuleError("invalid", "Date is in the past")
        with self.db.tx():
            kid = self._kid_row(kid_id)
            if minutes is None:
                self.db.execute("DELETE FROM allowance_overrides WHERE kid_id = ? AND date = ?", (kid_id, date_str))
            else:
                if not 0 <= int(minutes) <= 1440:
                    raise RuleError("invalid", "Minutes must be between 0 and 1440")
                self.db.execute(
                    "INSERT INTO allowance_overrides(kid_id, date, minutes) VALUES (?, ?, ?) "
                    "ON CONFLICT(kid_id, date) DO UPDATE SET minutes = excluded.minutes",
                    (kid_id, date_str, int(minutes)))
            self._log(actor, "override_set", kid=kid["name"], date=date_str, minutes=minutes)
            self.replan_running(kid_id)

    def list_overrides(self, kid_id: int) -> list[dict]:
        return [dict(r) for r in self.db.query(
            "SELECT date, minutes FROM allowance_overrides WHERE kid_id = ? AND date >= ? ORDER BY date",
            (kid_id, self.today()))]

    # ------------------------------------------------------------------ time accounting

    def used_seconds(self, kid_id: int, date_str: str) -> int:
        start, end = day_bounds(date_str, self.tz)
        now = self.now()
        total = 0
        for s in self.db.query("SELECT * FROM sessions WHERE kid_id = ? AND started_at >= ? AND started_at < ?",
                               (kid_id, start, end)):
            stop = s["ended_at"] if s["ended_at"] is not None else min(now, s["planned_end_at"])
            total += max(0, stop - s["started_at"])
        return total

    def _bonus_minutes(self, kid_id: int, date_str: str) -> int:
        row = self.db.one("SELECT COALESCE(SUM(minutes), 0) AS m FROM bonuses WHERE kid_id = ? AND date = ?",
                          (kid_id, date_str))
        return row["m"]

    def _base_minutes(self, kid, date_str: str) -> int:
        o = self.db.one("SELECT minutes FROM allowance_overrides WHERE kid_id = ? AND date = ?",
                        (kid["id"], date_str))
        return base_minutes({w: kid[w] for w in WEEKDAYS}, o["minutes"] if o else None, date_str)

    def remaining_seconds(self, kid_id: int) -> int:
        kid = self._kid_row(kid_id)
        today = self.today()
        allowed = (self._base_minutes(kid, today) + self._bonus_minutes(kid_id, today)) * 60
        return max(0, allowed - self.used_seconds(kid_id, today))

    def kid_status(self, kid_id: int) -> dict:
        self._expire()
        kid = self._kid_row(kid_id)
        today = self.today()
        s = self._open_session_for_kid(kid_id)
        session = None
        if s:
            dev = self.db.one("SELECT name FROM devices WHERE id = ?", (s["device_id"],))
            session = {"id": s["id"], "device_id": s["device_id"], "device": dev["name"],
                       "started_at": s["started_at"], "ends_at": s["planned_end_at"],
                       "end_reason": s["planned_end_reason"]}
        now = self.now()
        return {
            "kid": self._kid_dict(kid),
            "remaining_s": self.remaining_seconds(kid_id),
            "base_min": self._base_minutes(kid, today),
            "bonus_min": self._bonus_minutes(kid_id, today),
            "used_s": self.used_seconds(kid_id, today),
            "session": session,
            "pin_locked_until": kid["pin_locked_until"] if (kid["pin_locked_until"] or 0) > now else None,
            "bedtime_now": in_bedtime(now, self.get_bedtimes(), self.tz),
            "now": now,
        }

    def replan_running(self, kid_id: int) -> None:
        """Move a running session's end to match today's allowance, bonus and bedtime."""
        with self.db.tx():
            s = self._open_session_for_kid(kid_id)
            if not s:
                return
            now = self.now()
            bedtimes = self.get_bedtimes()
            remaining = self.remaining_seconds(kid_id)
            if remaining <= 0:
                self._close_session(s, now, "time_up", SYSTEM)
            elif in_bedtime(now, bedtimes, self.tz):
                self._close_session(s, now, "bedtime", SYSTEM)
            else:
                end, reason = plan_end(now, remaining, bedtimes, self.tz)
                self.db.execute("UPDATE sessions SET planned_end_at = ?, planned_end_reason = ? WHERE id = ?",
                                (end, reason, s["id"]))
        self.on_change()

    def add_bonus(self, kid_id: int, minutes: int, note: str, actor: Actor) -> int:
        try:
            minutes = int(minutes)
        except (TypeError, ValueError) as e:
            raise RuleError("invalid", "Bonus must be a whole number of minutes") from e
        if minutes == 0 or abs(minutes) > 1440:
            raise RuleError("invalid", "Bonus must be between -1440 and 1440 minutes, and not 0")
        with self.db.tx():
            kid = self._kid_row(kid_id)
            if minutes < 0:
                minutes = max(minutes, -math.ceil(self.remaining_seconds(kid_id) / 60))
            if minutes != 0:
                self.db.execute(
                    "INSERT INTO bonuses(kid_id, date, minutes, note, admin_id, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (kid_id, self.today(), minutes, (note or "").strip()[:200],
                     actor.id if actor.type == "admin" else None, self.now()))
                self._log(actor, "bonus", kid=kid["name"], minutes=minutes, note=(note or "").strip()[:200])
            self.replan_running(kid_id)
        return minutes

    # ------------------------------------------------------------------ sessions

    def start_session(self, kid_id: int, device_id: int, pin: str) -> int:
        self._expire()
        self.verify_kid_pin(kid_id, pin)
        now = self.now()
        with self.db.tx():
            kid = self._kid_row(kid_id)
            device = self._device_row(device_id)
            if self._open_unlock(device_id):
                raise RuleError("device_unlocked", device=device["name"])
            busy = self._open_session_for_device(device_id)
            if busy:
                raise RuleError("device_busy", device=device["name"], kid=self._kid_actor(busy["kid_id"]).name,
                                until=busy["planned_end_at"])
            if self._open_session_for_kid(kid_id):
                raise RuleError("kid_busy")
            bedtimes = self.get_bedtimes()
            if in_bedtime(now, bedtimes, self.tz):
                raise RuleError("bedtime")
            remaining = self.remaining_seconds(kid_id)
            if remaining <= 0:
                raise RuleError("no_time")
            end, reason = plan_end(now, remaining, bedtimes, self.tz)
            cur = self.db.execute(
                "INSERT INTO sessions(kid_id, device_id, started_at, planned_end_at, planned_end_reason) "
                "VALUES (?, ?, ?, ?, ?)", (kid_id, device_id, now, end, reason))
            self._log(Actor("kid", kid_id, kid["name"]), "session_start", device_id,
                      remaining_min=remaining // 60, ends_at=end)
        self.on_change()
        return cur.lastrowid

    def stop_session(self, session_id: int, *, pin: str | None = None, actor: Actor | None = None) -> None:
        self._expire()
        s = self.db.one("SELECT * FROM sessions WHERE id = ?", (session_id,))
        if not s:
            raise RuleError("not_found", "Session not found")
        if actor is None:
            self.verify_kid_pin(s["kid_id"], pin or "")
            actor = self._kid_actor(s["kid_id"])
            reason = "stopped"
        else:
            reason = "admin_end"
        with self.db.tx():
            s = self.db.one("SELECT * FROM sessions WHERE id = ?", (session_id,))
            if s["ended_at"] is not None:
                return
            self._close_session(s, self.now(), reason, actor)
        self.on_change()

    # ------------------------------------------------------------------ admin unlock / lock

    def unlock(self, device_id: int, actor: Actor, minutes: int | None) -> None:
        self._expire()
        now = self.now()
        midnight = next_midnight(now, self.tz)
        if minutes is not None:
            minutes = int(minutes)
            if not 1 <= minutes <= 1440:
                raise RuleError("invalid", "Minutes must be between 1 and 1440")
            end, reason = (now + minutes * 60, "timer")
            if end >= midnight:
                end, reason = midnight, "midnight"
        else:
            end, reason = midnight, "midnight"
        with self.db.tx():
            self._device_row(device_id)
            s = self._open_session_for_device(device_id)
            if s:
                self._close_session(s, now, "admin_unlock", actor)
            u = self._open_unlock(device_id)
            if u:
                self._close_unlock(u, now, "replaced", actor)
            self.db.execute(
                "INSERT INTO unlocks(device_id, admin_id, started_at, planned_end_at, planned_end_reason) "
                "VALUES (?, ?, ?, ?, ?)",
                (device_id, actor.id if actor.type == "admin" else None, now, end, reason))
            self._log(actor, "unlock", device_id, minutes=minutes, until=end)
        self.on_change()

    def lock(self, device_id: int, actor: Actor) -> None:
        self._expire()
        now = self.now()
        with self.db.tx():
            self._device_row(device_id)
            u = self._open_unlock(device_id)
            if u:
                self._close_unlock(u, now, "admin_lock", actor)
            s = self._open_session_for_device(device_id)
            if s:
                self._close_session(s, now, "admin_lock", actor)
            self._log(actor, "lock", device_id)
        self.on_change()

    # ------------------------------------------------------------------ devices

    def _normalize_macs(self, macs: list[str], device_id: int | None) -> list[str]:
        out: list[str] = []
        for raw in macs:
            if not (raw or "").strip():
                continue
            try:
                mac = normalize_mac(raw)
            except ValueError as e:
                raise RuleError("invalid", f"Not a MAC address: {raw}") from e
            if mac not in out:
                out.append(mac)
        if not out:
            raise RuleError("invalid", "Add at least one MAC address")
        for mac in out:
            clash = self.db.one(
                "SELECT d.name FROM device_macs m JOIN devices d ON d.id = m.device_id "
                "WHERE m.mac = ? AND m.released = 0 AND m.device_id IS NOT ?", (mac, device_id))
            if clash:
                raise RuleError("invalid", f"{mac} already belongs to {clash['name']}")
        return out

    def create_device(self, name: str, macs: list[str], actor: Actor) -> int:
        name = self._validate_name(name)
        with self.db.tx():
            macs = self._normalize_macs(macs, None)
            cur = self.db.execute("INSERT INTO devices(name, created_at) VALUES (?, ?)", (name, self.now()))
            for mac in macs:
                self.db.execute("INSERT INTO device_macs(device_id, mac) VALUES (?, ?)", (cur.lastrowid, mac))
            self._log(actor, "device_create", cur.lastrowid, name=name, macs=macs)
        self.on_change()
        return cur.lastrowid

    def update_device(self, device_id: int, name: str, macs: list[str], actor: Actor) -> None:
        name = self._validate_name(name)
        with self.db.tx():
            self._device_row(device_id)
            macs = self._normalize_macs(macs, device_id)
            current = {r["mac"]: r["id"] for r in self.db.query(
                "SELECT id, mac FROM device_macs WHERE device_id = ? AND released = 0", (device_id,))}
            for mac, mid in current.items():
                if mac not in macs:
                    self.db.execute("UPDATE device_macs SET released = 1 WHERE id = ?", (mid,))
            for mac in macs:
                if mac not in current:
                    self.db.execute("INSERT INTO device_macs(device_id, mac) VALUES (?, ?)", (device_id, mac))
            self.db.execute("UPDATE devices SET name = ? WHERE id = ?", (name, device_id))
            self._log(actor, "device_update", device_id, name=name, macs=macs)
        self.on_change()

    def delete_device(self, device_id: int, actor: Actor) -> None:
        now = self.now()
        with self.db.tx():
            dev = self._device_row(device_id)
            s = self._open_session_for_device(device_id)
            if s:
                self._close_session(s, now, "device_removed", actor)
            u = self._open_unlock(device_id)
            if u:
                self._close_unlock(u, now, "device_removed", actor)
            self.db.execute("UPDATE device_macs SET released = 1 WHERE device_id = ?", (device_id,))
            self.db.execute("UPDATE devices SET deleted_at = ? WHERE id = ?", (now, device_id))
            self._log(actor, "device_delete", device_id, name=dev["name"])
        self.on_change()

    def device_state(self, device_id: int) -> dict:
        dev = self._device_row(device_id)
        s = self._open_session_for_device(device_id)
        u = self._open_unlock(device_id)
        macs = [r["mac"] for r in self.db.query(
            "SELECT mac FROM device_macs WHERE device_id = ? AND released = 0 ORDER BY id", (device_id,))]
        state = {"id": dev["id"], "name": dev["name"], "macs": macs, "state": "blocked",
                 "session": None, "unlock": None}
        if u:
            admin = self.db.one("SELECT username FROM admins WHERE id = ?", (u["admin_id"],)) if u["admin_id"] else None
            state["state"] = "unlocked"
            state["unlock"] = {"by": audit.display_name(admin["username"]) if admin else "system",
                               "ends_at": u["planned_end_at"], "reason": u["planned_end_reason"],
                               "started_at": u["started_at"]}
        elif s:
            state["state"] = "session"
            state["session"] = {"id": s["id"], "kid_id": s["kid_id"], "kid": self._kid_actor(s["kid_id"]).name,
                                "ends_at": s["planned_end_at"], "started_at": s["started_at"]}
        return state

    def list_devices(self) -> list[dict]:
        self._expire()
        return [self.device_state(r["id"])
                for r in self.db.query("SELECT id FROM devices WHERE deleted_at IS NULL ORDER BY name")]

    def controlled_macs(self) -> dict[str, bool]:
        """MAC -> should it be on the blacklist right now."""
        self._expire()
        out: dict[str, bool] = {}
        for r in self.db.query(
            "SELECT m.mac, m.device_id FROM device_macs m JOIN devices d ON d.id = m.device_id "
            "WHERE m.released = 0 AND d.deleted_at IS NULL"
        ):
            open_ = self._open_session_for_device(r["device_id"]) or self._open_unlock(r["device_id"])
            out[r["mac"]] = not open_
        return out

    def open_window(self, device_id: int) -> Window | None:
        """The session or unlock running on a device right now, if any."""
        self._expire()
        s = self._open_session_for_device(device_id)
        if s:
            return Window("session", s["id"], self._kid_actor(s["kid_id"]).name, s["planned_end_at"])
        u = self._open_unlock(device_id)
        if u:
            return Window("unlock", u["id"], None, u["planned_end_at"])
        return None

    def last_closed_window(self, device_id: int) -> ClosedWindow | None:
        """The device's most recently ended session or unlock."""
        r = self.db.one(
            "SELECT * FROM (SELECT 'session' AS kind, id, kid_id, ended_at, end_reason, closed_at FROM sessions "
            "WHERE device_id = ? AND ended_at IS NOT NULL UNION ALL "
            "SELECT 'unlock', id, NULL, ended_at, end_reason, closed_at FROM unlocks "
            "WHERE device_id = ? AND ended_at IS NOT NULL) ORDER BY ended_at DESC, "
            "COALESCE(closed_at, ended_at) DESC, kind = 'session' DESC, id DESC LIMIT 1", (device_id, device_id))
        if not r:
            return None
        kid = self._kid_actor(r["kid_id"]).name if r["kid_id"] is not None else None
        return ClosedWindow(r["kind"], r["id"], kid, r["ended_at"], r["end_reason"], r["closed_at"])

    def end_tv_off(self, window: Window, at: int, lost: bool) -> bool:
        """End a session or unlock whose TV went off at ``at``. False if it's no longer running.

        ``lost``: the TV stopped answering without saying it was switched off.
        """
        self._expire()
        now = self.now()
        table, close = (("sessions", self._close_session) if window.kind == "session"
                        else ("unlocks", self._close_unlock))
        with self.db.tx():
            row = self.db.one(f"SELECT * FROM {table} WHERE id = ? AND ended_at IS NULL", (window.id,))
            if not row:
                return False
            close(row, min(max(at, row["started_at"]), now), "tv_lost" if lost else "tv_off", SYSTEM)
            self.db.execute(f"UPDATE {table} SET closed_at = ? WHERE id = ?", (now, window.id))
        self.on_change()
        return True

    def next_planned_end(self) -> int | None:
        """The earliest planned end of any running session or unlock."""
        row = self.db.one("SELECT MIN(t) AS t FROM (SELECT planned_end_at AS t FROM sessions WHERE ended_at IS NULL "
                          "UNION ALL SELECT planned_end_at FROM unlocks WHERE ended_at IS NULL)")
        return row["t"] if row else None

    def mac_rows(self) -> list[dict]:
        return [dict(r) for r in self.db.query(
            "SELECT m.*, d.name AS device_name FROM device_macs m JOIN devices d ON d.id = m.device_id")]

    def released_macs(self) -> list[dict]:
        return [r for r in self.mac_rows() if r["released"]]

    def mark_preexisting(self, mac_id: int, value: bool) -> None:
        self.db.execute("UPDATE device_macs SET preexisting_block = ? WHERE id = ? AND preexisting_block IS NULL",
                        (int(value), mac_id))

    def finalize_release(self, mac_id: int) -> None:
        self.db.execute("DELETE FROM device_macs WHERE id = ? AND released = 1", (mac_id,))

    # ------------------------------------------------------------------ bedtime

    def get_bedtimes(self) -> list[Bedtime]:
        return [Bedtime(r["weekday"], bool(r["enabled"]), time.fromisoformat(r["start"]), time.fromisoformat(r["end"]))
                for r in self.db.query('SELECT weekday, enabled, start, "end" FROM bedtime ORDER BY weekday')]

    def set_bedtime(self, weekday: int, enabled: bool, start: str, end: str, actor: Actor) -> None:
        if not 0 <= int(weekday) <= 6:
            raise RuleError("invalid", "Invalid weekday")
        if not (_HHMM.fullmatch(start or "") and _HHMM.fullmatch(end or "")):
            raise RuleError("invalid", "Times must look like 21:00")
        if start == end:
            raise RuleError("invalid", "Bedtime start and end must differ")
        with self.db.tx():
            self.db.execute('UPDATE bedtime SET enabled = ?, start = ?, "end" = ? WHERE weekday = ?',
                            (int(bool(enabled)), start, end, int(weekday)))
            self._log(actor, "bedtime_set", weekday=WEEKDAYS[int(weekday)], enabled=bool(enabled),
                      start=start, end=end)
            for s in self.db.query("SELECT kid_id FROM sessions WHERE ended_at IS NULL"):
                self.replan_running(s["kid_id"])

    # ------------------------------------------------------------------ admins

    @staticmethod
    def _validate_password(password: str) -> str:
        if len(password or "") < 8:
            raise RuleError("invalid", "Password must be at least 8 characters")
        return password

    def create_admin(self, username: str, password: str, actor: Actor | None) -> int:
        username = (username or "").strip()
        if not _USERNAME.fullmatch(username):
            raise RuleError("invalid", "Username: 1–32 letters, digits, dot, dash or underscore")
        self._validate_password(password)
        with self.db.tx():
            if self.db.one("SELECT 1 FROM admins WHERE username = ?", (username,)):
                raise RuleError("invalid", "That username is taken")
            cur = self.db.execute("INSERT INTO admins(username, password_hash, created_at) VALUES (?, ?, ?)",
                                  (username, hash_secret(password), self.now()))
            self._log(actor or Actor("system", None, "setup"), "admin_create", username=username)
        return cur.lastrowid

    def authenticate(self, username: str, password: str) -> dict:
        now = self.now()
        row = self.db.one("SELECT * FROM admins WHERE username = ? AND deleted_at IS NULL", ((username or "").strip(),))
        if not row:
            verify_secret(hash_secret("timing"), password or "")  # keep timing similar
            raise RuleError("bad_login")
        if row["locked_until"] and row["locked_until"] > now:
            raise RuleError("login_locked", until=row["locked_until"])
        if verify_secret(row["password_hash"], password or ""):
            self.db.execute("UPDATE admins SET failed_attempts = 0, locked_until = NULL WHERE id = ?", (row["id"],))
            return dict(self.db.one("SELECT * FROM admins WHERE id = ?", (row["id"],)))
        attempts = row["failed_attempts"] + 1
        if attempts >= MAX_ATTEMPTS:
            self.db.execute("UPDATE admins SET failed_attempts = 0, locked_until = ? WHERE id = ?",
                            (now + LOCKOUT_SECONDS, row["id"]))
            self._log(Actor("admin", row["id"], row["username"]), "login_locked")
            raise RuleError("login_locked", until=now + LOCKOUT_SECONDS)
        self.db.execute("UPDATE admins SET failed_attempts = ? WHERE id = ?", (attempts, row["id"]))
        raise RuleError("bad_login")

    def get_admin(self, admin_id: int) -> dict | None:
        row = self.db.one("SELECT id, username, session_version, created_at FROM admins "
                          "WHERE id = ? AND deleted_at IS NULL", (admin_id,))
        return dict(row) if row else None

    def list_admins(self) -> list[dict]:
        return [dict(r) for r in self.db.query(
            "SELECT id, username, created_at FROM admins WHERE deleted_at IS NULL ORDER BY username")]

    def change_password(self, admin_id: int, new_password: str, actor: Actor) -> None:
        self._validate_password(new_password)
        with self.db.tx():
            target = self.get_admin(admin_id)
            if not target:
                raise RuleError("not_found", "Admin not found")
            self.db.execute("UPDATE admins SET password_hash = ?, session_version = session_version + 1, "
                            "failed_attempts = 0, locked_until = NULL WHERE id = ?",
                            (hash_secret(new_password), admin_id))
            self._log(actor, "admin_password_change", username=target["username"])

    def delete_admin(self, admin_id: int, actor: Actor) -> None:
        with self.db.tx():
            target = self.get_admin(admin_id)
            if not target:
                raise RuleError("not_found", "Admin not found")
            if self.db.one("SELECT COUNT(*) AS n FROM admins WHERE deleted_at IS NULL")["n"] <= 1:
                raise RuleError("last_admin", "The last admin can't be removed")
            self.db.execute("UPDATE admins SET deleted_at = ?, username = username || '~' || id, "
                            "session_version = session_version + 1 WHERE id = ?", (self.now(), admin_id))
            self._log(actor, "admin_delete", username=target["username"])
