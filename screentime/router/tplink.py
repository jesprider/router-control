"""Adapter for the TP-Link Archer C80, using the tplinkrouterc6u library.

Untested against real hardware so far. Each ``connect()`` is one short admin
login: the router allows only one at a time, so keep the block small.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from tplinkrouterc6u import TplinkC80Router

from ..macs import normalize_mac
from .base import AccessControl, ClientInfo, RouterError


class _Conn:
    def __init__(self, lib, scrub) -> None:
        self._lib = lib
        self._scrub = scrub

    def _call(self, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as e:  # the library raises many exception types
            raise RouterError(self._scrub(f"{type(e).__name__}: {e}")) from None

    def access_control(self) -> AccessControl:
        return self._call(lambda: (lambda ac: AccessControl(bool(ac.enable), ac.mode))(
            self._lib.get_access_control()))

    def blocked_macs(self) -> set[str]:
        return self._call(lambda: {normalize_mac(str(d.macaddr)) for d in self._lib.get_blocked_devices()})

    def block(self, mac: str, name: str) -> None:
        self._call(self._lib.block_device, mac, name)

    def unblock(self, mac: str) -> None:
        self._call(self._lib.unblock_device, mac)

    def enable_blacklist(self) -> None:
        self._call(self._lib.set_access_control, enable=True, mode="blacklist")

    def clients(self) -> list[ClientInfo]:
        status = self._call(self._lib.get_status)
        out = []
        for d in getattr(status, "devices", []) or []:
            try:
                out.append(ClientInfo(normalize_mac(str(d.macaddr)), str(d.ipaddr), d.hostname or ""))
            except ValueError:
                continue
        return out


class TplinkC80Client:
    def __init__(self, host: str, username: str, password: str, *, use_https: bool, verify_ssl: bool,
                 timeout: int = 15) -> None:
        if "://" not in host:
            host = f"{'https' if use_https else 'http'}://{host}"
        self._host = host
        self._username = username
        self._password = password
        self._verify_ssl = verify_ssl
        self._timeout = timeout

    def _scrub(self, text: str) -> str:
        return text.replace(self._password, "***") if self._password else text

    @contextmanager
    def connect(self) -> Iterator[_Conn]:
        lib = TplinkC80Router(self._host, self._password, self._username,
                              verify_ssl=self._verify_ssl, timeout=self._timeout)
        conn = _Conn(lib, self._scrub)
        conn._call(lib.authorize)
        try:
            yield conn
        finally:
            try:
                lib.logout()
            except Exception:
                pass
