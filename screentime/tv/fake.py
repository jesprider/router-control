"""A TV for tests and local runs: records what it was asked to do."""

from __future__ import annotations

import threading
import time
from typing import Callable

from .base import TvError, TvKeyRejected, TvUnreachable


class FakeTv:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.reachable = True
        self.on = True
        self.beat = 1.0  # seconds between two reports while it's watched
        self.pair_result: str | TvError = "fake-key"
        self.rejected_keys: set[str] = set()
        self.on_pause: Callable[[], object] | None = None  # runs where the real TV would pause
        self._lock = threading.Lock()

    def _check(self, key: str | None) -> None:
        if not self.reachable:
            raise TvUnreachable("Fake TV is set to be unreachable")
        if key is not None and key in self.rejected_keys:
            raise TvKeyRejected("Fake TV rejected the pairing key")

    def pair(self, host: str) -> str:
        with self._lock:
            self.calls.append(("pair", host))
            self._check(None)
            if isinstance(self.pair_result, Exception):
                raise self.pair_result
            return self.pair_result

    def show(self, host: str, key: str, text: str) -> None:
        with self._lock:
            self._check(key)
            self.calls.append(("show", host, text))

    def switch_off(self, host: str, key: str, text: str | None, pause: float,
                   still_locked: Callable[[], bool] = lambda: True) -> bool:
        with self._lock:
            self._check(key)
        if self.on_pause:
            self.on_pause()
        with self._lock:
            if not still_locked():
                self.calls.append(("cancelled", host, text))
                return False
            self.calls.append(("off", host, text))
            self.on = False
            return True

    def watch(self, host: str, key: str, seen: Callable[[bool], bool]) -> None:
        while True:
            with self._lock:
                self._check(key)
                on = self.on
            if not seen(on):
                return
            time.sleep(self.beat)
