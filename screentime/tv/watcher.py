"""Watches paired TVs while their device is open, and ends the session or unlock when one is switched off.

One thread and one connection per TV. The worker calls ``ensure()`` on every
pass; a thread stops by itself once there's nothing left to watch. The rules
are in ``watch.py``.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable

from ..clock import Clock
from ..db import Database
from ..service import ScreenTime
from . import store
from .base import TvClient, TvKeyRejected, TvNoAnswer, TvUnreachable
from .store import TvConfig
from .watch import Seen, Watch, observe, restored, should_end

log = logging.getLogger(__name__)

RETRY = 5            # seconds between attempts to reach a TV
SAVE_EVERY = 15      # how often the last moment a TV was on is stored, for a restart
NO_ANSWER_LIMIT = 3  # a TV that forgot the app may show a pairing prompt on every attempt


class TvWatcher:
    def __init__(self, service: ScreenTime, db: Database, clock: Clock, client: TvClient,
                 on_key_rejected: Callable[[TvConfig], None], on_done: Callable[[], None]) -> None:
        self.service = service
        self.db = db
        self.clock = clock
        self.client = client
        self.on_key_rejected = on_key_rejected
        self.on_done = on_done
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._threads: dict[int, threading.Thread] = {}
        # The window, address and key it gave up with. Holds the key: never log it.
        self._gave_up: dict[int, tuple] = {}
        # Only touched by the TV's own thread
        self._watches: dict[int, Watch] = {}

    # ---------------------------------------------------------------- one observation

    def observe(self, tv: TvConfig, seen: Seen) -> bool:
        """Take in what was seen of the TV; end the window when due. Returns whether to keep watching."""
        cfg = store.get(self.db, tv.device_id)
        if cfg is None or not cfg.paired or (cfg.host, cfg.client_key) != (tv.host, tv.client_key):
            return False
        window = self.service.open_window(tv.device_id)
        if window is None:
            return False
        now = self.clock.now()
        saved_at = cfg.watch_last_on_at if (cfg.watch_kind, cfg.watch_id) == (window.kind, window.id) else None
        before = self._watches.get(tv.device_id)
        if before is None or (before.kind, before.window_id) != (window.kind, window.id):
            before = (Watch(window.kind, window.id) if saved_at is None
                      else restored(window.kind, window.id, saved_at, now))
        w = self._watches[tv.device_id] = observe(before, seen, now)
        if w.last_on_at is not None and w.last_on_at != saved_at and (
                saved_at is None or now - saved_at >= SAVE_EVERY or (w.off and not before.off)):
            store.save_watch(self.db, tv.device_id, w.kind, w.window_id, w.last_on_at)
        if should_end(w, now):
            self.service.end_tv_off(window, w.last_on_at, lost=w.off == "lost")
            return False
        return True

    # ---------------------------------------------------------------- threads

    def ensure(self, tv: TvConfig) -> None:
        """Watch this TV, unless it's already watched or the app gave up on its current window."""
        window = self.service.open_window(tv.device_id)
        if window is None:
            return
        with self._lock:
            if (self._stop.is_set() or tv.device_id in self._threads
                    or self._gave_up.get(tv.device_id) == (window.kind, window.id, tv.host, tv.client_key)):
                return
            t = threading.Thread(target=self._run, args=(tv,), name=f"tv-watch-{tv.device_id}", daemon=True)
            self._threads[tv.device_id] = t
            t.start()

    def stop(self, timeout: float) -> None:
        self._stop.set()
        with self._lock:
            threads = list(self._threads.values())
        deadline = time.monotonic() + timeout
        for t in threads:
            t.join(max(0, deadline - time.monotonic()))

    def _run(self, tv: TvConfig) -> None:
        try:
            self._watch(tv)
        except Exception:
            log.exception("unexpected error watching the TV for device %s", tv.device_id)
            self._stop.wait(RETRY)
        finally:
            with self._lock:
                self._threads.pop(tv.device_id, None)
            self.on_done()  # there may be something new to watch

    def _watch(self, tv: TvConfig) -> None:
        # What an earlier thread knew may be long out of date (the TV was unpaired in between):
        # start from the stored moment, with a fresh wait.
        self._watches.pop(tv.device_id, None)
        unanswered, unanswered_in = 0, None
        while not self._stop.is_set():
            try:
                self.client.watch(tv.host, tv.client_key, lambda on: (
                    not self._stop.is_set() and self.observe(tv, "on" if on else "off")))
                return
            except TvKeyRejected:
                self.on_key_rejected(tv)
                return
            except TvUnreachable as e:
                log.debug("TV for device %s can't be watched right now: %s", tv.device_id, e)
                if not self.observe(tv, "lost"):
                    return
                w = self._watches[tv.device_id]
                current = (w.kind, w.window_id)
                if current != unanswered_in:
                    unanswered, unanswered_in = 0, current
                unanswered = unanswered + 1 if isinstance(e, TvNoAnswer) else 0
                if unanswered >= NO_ANSWER_LIMIT and w.last_on_at is None:
                    log.warning("The TV for device %s doesn't let the app in; not watching it until the next "
                                "session or unlock. It may need to be paired again.", tv.device_id)
                    with self._lock:
                        self._gave_up[tv.device_id] = (*current, tv.host, tv.client_key)
                    return
            self._stop.wait(RETRY)
