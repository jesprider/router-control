"""Background worker that warns on the TV and switches it off when its device locks.

While a device is open it also has its TV watched (``watcher.py``), so that
switching the TV off ends the session.

It runs next to the router sync, in its own thread, so a TV that's off (and
takes seconds to time out) never slows the router down. Locks are found from
the database, not remembered in memory, so they're handled once even across a
restart, and the router sync can ask ``held_macs()`` from its own thread.
"""

from __future__ import annotations

import logging
import threading
from typing import Callable

from .. import audit
from ..clock import Clock
from ..db import Database
from ..service import SYSTEM, Actor, RuleError, ScreenTime
from . import store
from .base import TvClient, TvError, TvKeyRejected, TvPairRefused, TvPairTimeout
from .plan import WarningTracker, hold_until, lock_action, pending_lock
from .store import TvConfig
from .watcher import TvWatcher

log = logging.getLogger(__name__)

IDLE_WAIT = 60
TEST_TEXT = "Screen time test message"


class TvWorker:
    def __init__(self, service: ScreenTime, db: Database, clock: Clock, client: TvClient,
                 on_handled: Callable[[], None] = lambda: None, background: bool = True) -> None:
        self.service = service
        self.db = db
        self.clock = clock
        self.client = client
        self.on_handled = on_handled
        self.tracker = WarningTracker()
        self._run_lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._pair_thread: threading.Thread | None = None
        # Each TV's commands run in their own short-lived thread, so one slow or
        # unreachable TV never delays another one (two kids' bedtime is the same second).
        self.background = background
        self._busy: dict[int, threading.Thread | None] = {}
        self._busy_lock = threading.Lock()
        self.watcher = TvWatcher(service, db, clock, client, on_key_rejected=self._key_rejected,
                                 on_done=self.trigger)

    # ---------------------------------------------------------------- one pass

    def step(self) -> int:
        """Send due warnings and switch off TVs whose device just locked. Returns seconds until the next pass."""
        with self._run_lock:
            now = self.clock.now()
            waits = [IDLE_WAIT]
            open_keys: set[tuple[str, int]] = set()
            for tv in store.all_tvs(self.db):
                if not (tv.paired and tv.host):
                    continue
                window = self.service.open_window(tv.device_id)
                if window is None:
                    if self._is_busy(tv.device_id):
                        continue  # it's handled when the TV's current command finishes
                    lock = pending_lock(tv, True, self.service.last_closed_window(tv.device_id), now)
                    if lock is not None:
                        self._dispatch(tv.device_id, lambda tv=tv, lock=lock: self._switch_off(tv, lock))
                    continue
                open_keys.add((window.kind, window.id))
                if self.background:
                    self.watcher.ensure(tv)
                if not self._is_busy(tv.device_id):
                    texts = self.tracker.due(window, now)
                    if texts:
                        self._dispatch(tv.device_id, lambda tv=tv, texts=texts: self._show_all(tv, texts))
                nxt = self.tracker.next_moment(window, now)
                if nxt is not None:
                    waits.append(nxt - now)
                waits.append(window.ends_at - now)
            self.tracker.prune(open_keys)
            return max(1, min(waits))

    def held_macs(self) -> dict[str, int]:
        """MACs the router should leave unblocked for now, so the TV is switched off first: MAC -> until."""
        now = self.clock.now()
        out: dict[str, int] = {}
        for tv in store.all_tvs(self.db):
            if not tv.paired:
                continue
            blocked = self.service.open_window(tv.device_id) is None
            until = hold_until(tv, blocked, self.service.last_closed_window(tv.device_id), now)
            if until is None:
                continue
            for r in self.db.query("SELECT mac FROM device_macs WHERE device_id = ? AND released = 0",
                                   (tv.device_id,)):
                out[r["mac"]] = until
        return out

    def _is_busy(self, device_id: int) -> bool:
        with self._busy_lock:
            return device_id in self._busy

    def _dispatch(self, device_id: int, work: Callable[[], None]) -> None:
        if not self.background:
            work()
            return

        def run() -> None:
            try:
                work()
            except Exception:
                log.exception("unexpected error talking to the TV for device %s", device_id)
            finally:
                with self._busy_lock:
                    self._busy.pop(device_id, None)
                self.trigger()  # a lock that came in meanwhile is handled on the next pass

        t = threading.Thread(target=run, name=f"tv-{device_id}", daemon=True)
        with self._busy_lock:
            self._busy[device_id] = t
        t.start()

    def join(self, timeout: float | None = None) -> None:
        """Wait for running TV commands (for tests and shutdown)."""
        with self._busy_lock:
            threads = [t for t in self._busy.values() if t]
        for t in threads:
            t.join(timeout)

    def _show_all(self, tv: TvConfig, texts: list[str]) -> None:
        for text in texts:
            if not self._show(tv, text):
                return

    def _show(self, tv: TvConfig, text: str) -> bool:
        try:
            self.client.show(tv.host, tv.client_key, text)
            return True
        except TvKeyRejected:
            self._key_rejected(tv)
            return False
        except TvError as e:
            log.debug("TV warning for device %s not shown: %s", tv.device_id, e)
            return True

    def _switch_off(self, tv: TvConfig, lock) -> None:
        _, text, pause = lock_action(lock)
        def still_locked() -> bool:
            return self.service.open_window(tv.device_id) is None

        try:
            result = "ok" if self.client.switch_off(tv.host, tv.client_key, text, pause, still_locked) \
                else "cancelled"
        except TvKeyRejected:
            self._key_rejected(tv)
            result = "key_rejected"
        except TvError as e:
            log.info("TV for device %s not switched off: %s", tv.device_id, e)
            result = "unreachable"
        except Exception:
            log.exception("unexpected error switching off the TV for device %s", tv.device_id)
            result = "unreachable"
        now = self.clock.now()
        store.mark_handled(self.db, tv.device_id, lock.locked_at)
        if result != "cancelled":  # cancelled: a new session started during the message, the TV stays on
            store.record_off(self.db, tv.device_id, now, result)
        audit.log(self.db, now, SYSTEM, "tv_off", tv.device_id, result=result, reason=lock.reason)
        self.on_handled()

    def _key_rejected(self, tv: TvConfig) -> None:
        log.warning("The TV for device %s no longer accepts this app; it has to be paired again", tv.device_id)
        store.set_status(self.db, tv.device_id, "key_rejected", key=None)

    # ---------------------------------------------------------------- admin actions

    def start_pairing(self, device_id: int, actor: Actor) -> None:
        tv = store.get(self.db, device_id)
        if tv is None:
            raise RuleError("invalid", "Turn on TV control for this device first")
        if not tv.host:
            raise RuleError("invalid", "The TV's address isn't known yet. Turn the TV on and wait a minute, "
                                       "or enter its address.")
        store.set_status(self.db, device_id, "pairing")
        self._pair_thread = threading.Thread(target=self._pair, args=(device_id, tv.host, actor),
                                             name="tv-pair", daemon=True)
        self._pair_thread.start()

    def _pair(self, device_id: int, host: str, actor: Actor) -> None:
        try:
            key = self.client.pair(host)
        except TvPairRefused:
            status = "refused"
        except TvPairTimeout:
            status = "no_answer"
        except Exception as e:  # TvUnreachable and anything unexpected
            log.info("Pairing the TV for device %s failed: %s: %s", device_id, type(e).__name__, e)
            status = "unreachable"
        else:
            if store.get(self.db, device_id) is None:
                return  # TV control was switched off meanwhile
            now = self.clock.now()
            store.set_status(self.db, device_id, "paired", key=key)
            store.mark_handled(self.db, device_id, now)  # never act on a lock from before pairing
            audit.log(self.db, now, actor, "tv_pair", device_id, host=host)
            return
        if store.get(self.db, device_id) is not None:
            store.set_status(self.db, device_id, status, key=None)

    def test_message(self, device_id: int) -> str:
        tv = store.get(self.db, device_id)
        if tv is None or not (tv.paired and tv.host):
            return "not_paired"
        try:
            self.client.show(tv.host, tv.client_key, TEST_TEXT)
            return "ok"
        except TvKeyRejected:
            self._key_rejected(tv)
            return "key_rejected"
        except TvError:
            return "unreachable"

    def unpair(self, device_id: int, actor: Actor) -> None:
        if store.get(self.db, device_id) is None:
            return
        store.set_status(self.db, device_id, "unpaired", key=None)
        audit.log(self.db, self.clock.now(), actor, "tv_unpair", device_id)

    # ---------------------------------------------------------------- thread

    def trigger(self) -> None:
        self._wake.set()

    def recover(self) -> None:
        """A pairing can't outlive the app: reset any status a restart left on 'pairing'."""
        for tv in store.all_tvs(self.db):
            if tv.status == "pairing":
                store.set_status(self.db, tv.device_id, "paired" if tv.client_key else "unpaired")

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self.recover()
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="tv-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=15)
        self.watcher.stop(timeout=10)
        self.join(timeout=10)

    def _run(self) -> None:
        while not self._stop.is_set():
            wait = IDLE_WAIT
            try:
                wait = self.step()
            except Exception:  # never let the loop die
                log.exception("unexpected error in TV worker")
            self._wake.wait(wait)
            self._wake.clear()
