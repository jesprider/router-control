"""The small interface the app needs from a TV.

Every call opens its own connection and closes it again. Error messages never
contain the TV's pairing key.
"""

from __future__ import annotations

from typing import Callable, Protocol


class TvError(Exception):
    """Anything that went wrong talking to the TV."""


class TvUnreachable(TvError):
    """The TV didn't answer: it's off, not on the network, or LG Connect Apps is disabled."""


class TvKeyRejected(TvError):
    """The TV no longer accepts the stored pairing key; it has to be paired again."""


class TvPairRefused(TvError):
    """Someone declined the pairing prompt on the TV."""


class TvPairTimeout(TvError):
    """Nobody answered the pairing prompt on the TV in time."""


class TvClient(Protocol):
    def pair(self, host: str) -> str:
        """Show the pairing prompt on the TV, wait for the answer and return the new key."""
        ...

    def show(self, host: str, key: str, text: str) -> None:
        """Show a pop-up message."""
        ...

    def switch_off(self, host: str, key: str, text: str | None, pause: float,
                   still_locked: Callable[[], bool] = lambda: True) -> bool:
        """Show ``text`` if given, wait ``pause`` seconds, then switch the TV to standby.

        ``still_locked`` is asked again after the pause; if the device was opened meanwhile
        (a kid started a session) the TV is left on and this returns False.
        """
        ...
