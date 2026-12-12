from __future__ import annotations

from typing import TYPE_CHECKING

from .base import RouterClient

if TYPE_CHECKING:
    from ..config import Settings


def make_router(settings: "Settings") -> RouterClient:
    if settings.router_mode == "tplink":
        from .tplink import TplinkC80Client

        return TplinkC80Client(settings.router_host, settings.router_username, settings.router_password,
                               use_https=settings.router_use_https, verify_ssl=settings.router_verify_ssl)
    from .fake import FakeRouter

    return FakeRouter(settings.data_dir / "fake_router.json")
