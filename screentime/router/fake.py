"""An in-memory router for development and tests.

When given a file path it keeps its state there, so a demo survives restarts
and you can inspect what the "router" would look like.
"""

from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .base import AccessControl, ClientInfo, RouterError

SAMPLE_CLIENTS = [
    ClientInfo("AA-BB-CC-DD-EE-01", "192.168.0.101", "Living room TV"),
    ClientInfo("AA-BB-CC-DD-EE-02", "192.168.0.102", "Kids tablet"),
    ClientInfo("AA-BB-CC-DD-EE-03", "192.168.0.103", "Laptop"),
]


class FakeRouter:
    def __init__(self, state_path: Path | None = None) -> None:
        self.state_path = Path(state_path) if state_path else None
        self.enabled = False
        self.mode = "blacklist"
        self.blacklist: dict[str, str] = {}
        self.clients_list: list[ClientInfo] = list(SAMPLE_CLIENTS)
        self.fail = False
        self.logins = 0
        self._lock = threading.Lock()
        self._load()

    # persistence -------------------------------------------------------
    def _load(self) -> None:
        if self.state_path and self.state_path.exists():
            data = json.loads(self.state_path.read_text())
            self.enabled = data.get("enabled", False)
            self.mode = data.get("mode", "blacklist")
            self.blacklist = dict(data.get("blacklist", {}))

    def _save(self) -> None:
        if self.state_path:
            self.state_path.write_text(json.dumps(
                {"enabled": self.enabled, "mode": self.mode, "blacklist": self.blacklist}, indent=2))

    # RouterClient ------------------------------------------------------
    @contextmanager
    def connect(self) -> Iterator["FakeRouter"]:
        with self._lock:
            if self.fail:
                raise RouterError("Fake router is set to fail (simulated outage)")
            self.logins += 1
            try:
                yield self
            finally:
                self._save()

    # RouterConnection --------------------------------------------------
    def access_control(self) -> AccessControl:
        return AccessControl(self.enabled, self.mode)

    def blocked_macs(self) -> set[str]:
        return set(self.blacklist)

    def block(self, mac: str, name: str) -> None:
        self.blacklist.setdefault(mac, name)

    def unblock(self, mac: str) -> None:
        self.blacklist.pop(mac, None)

    def enable_blacklist(self) -> None:
        self.enabled, self.mode = True, "blacklist"

    def clients(self) -> list[ClientInfo]:
        return list(self.clients_list)
