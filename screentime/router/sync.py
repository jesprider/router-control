"""Keeps the router's blacklist in line with what the database says.

One background thread, one router login at a time. Changes in the app call
``trigger()`` so the router is updated within moments; otherwise a reconcile
runs every ``interval`` seconds, and sooner (5 s, 15 s, 60 s) after failures.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import Callable

from .. import audit
from ..clock import Clock
from ..db import Database
from ..service import SYSTEM, Actor, ScreenTime
from .base import ClientInfo, RouterClient, RouterError

log = logging.getLogger(__name__)

BACKOFF = (5, 15, 60)
PAUSE_KEY = "sync_paused_until"
FORCE_KEY = "force_enable_access_control"

MESSAGES = {
    "unreachable": "Router not responding — controlled devices may be unlocked.",
    "whitelist": "The router's Access Control is in whitelist mode. The app won't change it; switch it to "
                 "blacklist in the router to let the app work.",
    "others_blocked": "Access Control is off and other devices are on its blacklist. Turning it on would block "
                      "them too, so the app is waiting for you.",
    "paused": "Router sync is paused — devices aren't being enforced.",
}


@dataclass
class Health:
    ok: bool = False
    alert: str | None = None
    message: str = "Not checked yet"
    last_ok_at: int | None = None
    last_attempt_at: int | None = None
    others: list[str] = field(default_factory=list)


class RouterSync:
    def __init__(self, service: ScreenTime, router: RouterClient, clock: Clock, db: Database,
                 interval: int = 60, held_macs: Callable[[], dict[str, int]] = dict,
                 on_clients: Callable[[list[ClientInfo]], None] = lambda clients: None) -> None:
        self.service = service
        self.held_macs = held_macs  # MAC -> until: wait for the TV to be switched off before blocking
        self.on_clients = on_clients
        self.router = router
        self.clock = clock
        self.db = db
        self.interval = interval
        self.health = Health()
        self.clients: list[ClientInfo] = []
        self._failures = 0
        self._in_error = False
        self._run_lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---------------------------------------------------------------- controls

    def paused_until(self) -> int | None:
        v = self.db.get_state(PAUSE_KEY)
        if v and int(v) > self.clock.now():
            return int(v)
        return None

    def pause(self, actor: Actor, minutes: int = 15) -> None:
        until = self.clock.now() + minutes * 60
        self.db.set_state(PAUSE_KEY, str(until))
        audit.log(self.db, self.clock.now(), actor, "sync_pause", until=until)
        self.trigger()

    def resume(self, actor: Actor) -> None:
        self.db.set_state(PAUSE_KEY, None)
        audit.log(self.db, self.clock.now(), actor, "sync_resume")
        self.trigger()

    def force_enable(self, actor: Actor) -> None:
        self.db.set_state(FORCE_KEY, "1")
        audit.log(self.db, self.clock.now(), actor, "access_control_force_enable", others=self.health.others)
        self.trigger()

    def trigger(self) -> None:
        self._wake.set()

    def next_wait(self) -> int:
        wait = self.interval if self._failures == 0 else BACKOFF[min(self._failures, len(BACKOFF)) - 1]
        upcoming = self.service.next_planned_end()
        if upcoming is not None:
            # Wake right after the next session/unlock ends so the device is locked on time.
            wait = min(wait, max(1, upcoming - self.clock.now() + 1))
        holds = self._holds()
        if holds:
            # Block a held device as soon as its hold ends.
            wait = min(wait, max(1, min(holds.values()) - self.clock.now() + 1))
        return wait

    def _holds(self) -> dict[str, int]:
        try:
            return self.held_macs()
        except Exception:  # a TV problem must never stop the router from locking
            log.exception("could not read TV holds")
            return {}

    # ---------------------------------------------------------------- reconcile

    def _set(self, ok: bool, alert: str | None, others: list[str] | None = None) -> None:
        now = self.clock.now()
        self.health.ok = ok
        self.health.alert = alert
        self.health.message = "Router in sync" if ok else MESSAGES.get(alert or "", "")
        self.health.others = others or []
        self.health.last_attempt_at = now
        if ok:
            self.health.last_ok_at = now

    def reconcile(self) -> Health:
        with self._run_lock:
            self.service.tick()
            if self.paused_until():
                self._set(False, "paused")
                return self.health
            if self.db.get_state(PAUSE_KEY):
                self.db.set_state(PAUSE_KEY, None)  # pause expired
            try:
                self._reconcile_once()
            except Exception as e:  # RouterError or anything unexpected: never report "in sync"
                detail = str(e) if isinstance(e, RouterError) else f"unexpected {type(e).__name__}"
                self._failures += 1
                self._set(False, "unreachable")
                self.health.message = f"{MESSAGES['unreachable']} ({detail})"
                if isinstance(e, RouterError):
                    log.warning("router sync failed: %s", e)
                else:
                    log.exception("unexpected error in router sync")
                if not self._in_error:
                    self._in_error = True
                    audit.log(self.db, self.clock.now(), SYSTEM, "router_error", error=detail)
                return self.health
            self._failures = 0
            if self._in_error:
                self._in_error = False
                audit.log(self.db, self.clock.now(), SYSTEM, "router_recovered")
            return self.health

    def _reconcile_once(self) -> None:
        with self.router.connect() as conn:
            ac = conn.access_control()
            blocked = conn.blocked_macs()
            rows = self.service.mac_rows()
            for r in rows:
                if r["preexisting_block"] is None:
                    self.service.mark_preexisting(r["id"], r["mac"] in blocked)
                    r["preexisting_block"] = int(r["mac"] in blocked)
            desired = self.service.controlled_macs()
            # A device added since mac_rows() has no recorded "was it already blocked?" yet:
            # leave it for the next run rather than block it and lose that information.
            known = {r["mac"] for r in rows if not r["released"]}
            desired = {mac: block for mac, block in desired.items() if mac in known}

            if ac.mode == "whitelist":
                self._set(False, "whitelist")
                return

            for r in rows:
                if not r["released"]:
                    continue
                if r["mac"] not in desired and not r["preexisting_block"] and r["mac"] in blocked:
                    conn.unblock(r["mac"])
                    blocked.discard(r["mac"])
                self.service.finalize_release(r["id"])

            names = {r["mac"]: r["device_name"] for r in rows}
            held = self._holds()
            for mac, should_block in desired.items():
                if should_block and mac not in blocked and mac in held:
                    continue  # the TV is being switched off first; blocked on a later run
                if should_block and mac not in blocked:
                    conn.block(mac, f"screentime: {names.get(mac, mac)}")
                    blocked.add(mac)
                elif not should_block and mac in blocked:
                    conn.unblock(mac)
                    blocked.discard(mac)

            if not ac.enabled:
                others = sorted(blocked - set(desired))
                if others and self.db.get_state(FORCE_KEY) != "1":
                    self._set(False, "others_blocked", others)
                    return
                conn.enable_blacklist()
                self.db.set_state(FORCE_KEY, None)

            self.clients = conn.clients()
            try:
                self.on_clients(self.clients)
            except Exception:
                log.exception("could not record TV addresses")
            self._set(True, None)

    # ---------------------------------------------------------------- thread

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="router-sync", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=10)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.reconcile()
            except Exception:  # never let the loop die
                log.exception("unexpected error in router sync")
            self._wake.wait(self.next_wait())
            self._wake.clear()
