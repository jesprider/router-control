from __future__ import annotations

from typing import TYPE_CHECKING

from .base import TvClient

if TYPE_CHECKING:
    from ..config import Settings


def make_tv_client(settings: "Settings") -> TvClient:
    if getattr(settings, "tv_mode", "webos") == "fake":
        from .fake import FakeTv

        return FakeTv()
    from .webos import WebOsTvClient

    return WebOsTvClient()
