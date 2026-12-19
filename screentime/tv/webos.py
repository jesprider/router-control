"""LG webOS TVs, through aiowebostv (the library Home Assistant uses).

aiowebostv is asyncio-only; each call here runs its own short event loop, so
it can be used from the app's background threads.
"""

from __future__ import annotations

import asyncio
from typing import Awaitable, Callable

from aiowebostv import WebOsClient
from aiowebostv.exceptions import WebOsTvError, WebOsTvPairError

from .base import TvError, TvKeyRejected, TvNoAnswer, TvPairRefused, TvPairTimeout, TvUnreachable

PAIRED_TEXT = "Screen time is connected"
# A paired TV answers within a second or two. One that forgot the key may show a new
# pairing prompt and keep the connection waiting for minutes: give up instead.
CONNECT_BUDGET = 6
WATCH_BEAT = 5  # seconds between two looks at a watched TV that reports no change


async def _connect_paired(client: WebOsClient) -> None:
    async with asyncio.timeout(CONNECT_BUDGET):
        await client.connect()


class WebOsTvClient:
    def pair(self, host: str) -> str:
        async def run(client: WebOsClient) -> str:
            await client.connect()
            if not client.client_key:
                raise TvPairRefused("The TV didn't hand out a pairing key")
            await client.send_message(PAIRED_TEXT)
            return client.client_key

        return self._run(host, None, run)

    def show(self, host: str, key: str, text: str) -> None:
        async def run(client: WebOsClient) -> None:
            await _connect_paired(client)
            await client.send_message(text)

        self._run(host, key, run)

    def switch_off(self, host: str, key: str, text: str | None, pause: float,
                   still_locked: Callable[[], bool] = lambda: True) -> bool:
        async def run(client: WebOsClient) -> bool:
            await _connect_paired(client)
            if text:
                await client.send_message(text)
                if pause > 0:
                    await asyncio.sleep(pause)
            if not still_locked():
                return False
            await client.power_off()
            return True

        return self._run(host, key, run)

    def watch(self, host: str, key: str, seen: Callable[[bool], bool]) -> None:
        async def run(client: WebOsClient) -> None:
            await _connect_paired(client)
            reports: asyncio.Queue[bool | None] = asyncio.Queue()

            def on_update(state) -> Awaitable[None]:
                # On a disconnect the library clears its state and reports that as "off", which
                # doesn't mean the TV was switched off. A real report can also arrive together with
                # the close; it still has its power state, but only until this returns. So read it
                # right away: an async function would run too late.
                reports.put_nowait(state.is_on if client.is_connected() or state.power_state else None)
                return asyncio.sleep(0)

            await client.register_state_update_callback(on_update)
            while True:
                try:
                    on = await asyncio.wait_for(reports.get(), WATCH_BEAT)
                except TimeoutError:
                    if not reports.empty():  # arrived at the last moment
                        on = reports.get_nowait()
                    else:
                        on = client.tv_state.is_on if client.is_connected() else None
                if on is None:
                    raise TvUnreachable(f"Lost the connection to the TV at {host}")
                if not seen(on):
                    return

        self._run(host, key, run)

    @staticmethod
    def _run(host: str, key: str | None, work: Callable[[WebOsClient], Awaitable]):
        async def main():
            client = WebOsClient(host, client_key=key)
            try:
                return await work(client)
            finally:
                try:
                    await client.disconnect()
                except Exception:  # closing a half-open connection must not hide the real error
                    pass

        try:
            return asyncio.run(main())
        except TvError:
            raise
        except WebOsTvPairError as e:
            # Never pass the library's message on: it could quote the handshake.
            if key:
                raise TvKeyRejected("The TV no longer accepts this app; pair it again") from e
            raise TvPairRefused("Pairing was refused on the TV") from e
        except TimeoutError as e:
            if key:
                raise TvNoAnswer(f"No answer from the TV at {host}") from e
            raise TvPairTimeout("Nobody answered the pairing prompt on the TV") from e
        except (WebOsTvError, OSError) as e:
            raise TvUnreachable(f"Can't reach the TV at {host} ({type(e).__name__})") from e
