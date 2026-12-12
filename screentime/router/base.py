"""The small interface the app needs from a router."""

from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol


class RouterError(Exception):
    """Anything that went wrong talking to the router. Messages never contain secrets."""


@dataclass(frozen=True)
class AccessControl:
    enabled: bool
    mode: str  # 'blacklist' | 'whitelist'


@dataclass(frozen=True)
class ClientInfo:
    mac: str  # AA-BB-CC-DD-EE-FF
    ip: str
    hostname: str


class RouterConnection(Protocol):
    def access_control(self) -> AccessControl: ...
    def blocked_macs(self) -> set[str]: ...
    def block(self, mac: str, name: str) -> None: ...
    def unblock(self, mac: str) -> None: ...
    def enable_blacklist(self) -> None: ...
    def clients(self) -> list[ClientInfo]: ...


class RouterClient(Protocol):
    def connect(self) -> AbstractContextManager[RouterConnection]:
        """Log in, yield a connection, and always log out afterwards."""
        ...
