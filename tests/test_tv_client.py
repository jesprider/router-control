from unittest import mock

import pytest
from aiowebostv.exceptions import WebOsTvConnectionError, WebOsTvPairError

from screentime.tv.base import TvKeyRejected, TvPairRefused, TvPairTimeout, TvUnreachable
from screentime.tv.fake import FakeTv
from screentime.tv.webos import WebOsTvClient

HOST = "10.0.0.5"


def test_fake_tv_records_calls():
    tv = FakeTv()
    tv.show(HOST, "k", "hello")
    tv.switch_off(HOST, "k", "bye", 5)
    assert tv.calls == [("show", HOST, "hello"), ("off", HOST, "bye")]
    assert tv.pair(HOST) == "fake-key"
    assert tv.calls[-1] == ("pair", HOST)

    tv.reachable = False
    with pytest.raises(TvUnreachable):
        tv.show(HOST, "k", "x")
    tv.reachable = True
    tv.rejected_keys.add("old")
    with pytest.raises(TvKeyRejected):
        tv.switch_off(HOST, "old", None, 0)
    tv.pair_result = TvPairRefused("refused")
    with pytest.raises(TvPairRefused):
        tv.pair(HOST)


def _mock_client(**connect_kw):
    inst = mock.MagicMock()
    inst.connect = mock.AsyncMock(**connect_kw)
    inst.send_message = mock.AsyncMock()
    inst.power_off = mock.AsyncMock()
    inst.disconnect = mock.AsyncMock()
    return inst


def test_webos_switch_off_sends_message_then_powers_off():
    inst = _mock_client()
    order = []
    inst.send_message.side_effect = lambda text: order.append(("msg", text))
    inst.power_off.side_effect = lambda: order.append(("off",))
    sleep = mock.AsyncMock(side_effect=lambda s: order.append(("sleep", s)))
    with mock.patch("screentime.tv.webos.WebOsClient", return_value=inst) as cls, \
            mock.patch("screentime.tv.webos.asyncio.sleep", sleep):
        WebOsTvClient().switch_off(HOST, "k", "Time's up", 5)
    cls.assert_called_once_with(HOST, client_key="k")
    assert order == [("msg", "Time's up"), ("sleep", 5), ("off",)]
    inst.disconnect.assert_awaited_once()


def test_webos_switch_off_without_text_skips_message_and_pause():
    inst = _mock_client()
    with mock.patch("screentime.tv.webos.WebOsClient", return_value=inst):
        WebOsTvClient().switch_off(HOST, "k", None, 0)
    inst.send_message.assert_not_awaited()
    inst.power_off.assert_awaited_once()


def test_webos_maps_errors():
    secret = "very-secret-key"
    inst = _mock_client(side_effect=WebOsTvConnectionError("no route"))
    with mock.patch("screentime.tv.webos.WebOsClient", return_value=inst):
        with pytest.raises(TvUnreachable) as e:
            WebOsTvClient().show(HOST, secret, "x")
    assert secret not in str(e.value)
    inst.disconnect.assert_awaited_once()

    inst = _mock_client(side_effect=WebOsTvPairError(f"bad key {secret}"))
    with mock.patch("screentime.tv.webos.WebOsClient", return_value=inst):
        with pytest.raises(TvKeyRejected) as e:
            WebOsTvClient().switch_off(HOST, secret, "x", 0)
    assert secret not in str(e.value)

    inst = _mock_client(side_effect=WebOsTvPairError("User rejected"))
    with mock.patch("screentime.tv.webos.WebOsClient", return_value=inst):
        with pytest.raises(TvPairRefused):
            WebOsTvClient().pair(HOST)

    inst = _mock_client(side_effect=TimeoutError())
    with mock.patch("screentime.tv.webos.WebOsClient", return_value=inst):
        with pytest.raises(TvPairTimeout):
            WebOsTvClient().pair(HOST)

    inst = _mock_client(side_effect=WebOsTvConnectionError("refused"))
    with mock.patch("screentime.tv.webos.WebOsClient", return_value=inst):
        with pytest.raises(TvUnreachable):
            WebOsTvClient().pair(HOST)


def test_webos_pair_returns_key():
    inst = _mock_client()

    async def connect():
        inst.client_key = "new-key"
        return True

    inst.connect.side_effect = connect
    with mock.patch("screentime.tv.webos.WebOsClient", return_value=inst) as cls:
        key = WebOsTvClient().pair(HOST)
    assert key == "new-key"
    cls.assert_called_once_with(HOST, client_key=None)
    inst.send_message.assert_awaited_once_with("Screen time is connected")


def test_webos_keyed_call_gives_up_quickly_when_tv_prompts_again():
    import asyncio as aio

    inst = _mock_client()

    async def hang():
        await aio.sleep(30)  # a TV that forgot the key shows a new prompt and waits

    inst.connect.side_effect = hang
    with mock.patch("screentime.tv.webos.WebOsClient", return_value=inst), \
            mock.patch("screentime.tv.webos.CONNECT_BUDGET", 0.05):
        with pytest.raises(TvUnreachable):
            WebOsTvClient().switch_off(HOST, "k", "x", 0)


def test_webos_switch_off_skips_power_off_when_no_longer_locked():
    inst = _mock_client()
    with mock.patch("screentime.tv.webos.WebOsClient", return_value=inst), \
            mock.patch("screentime.tv.webos.asyncio.sleep", mock.AsyncMock()):
        done = WebOsTvClient().switch_off(HOST, "k", "Time's up", 5, still_locked=lambda: False)
    assert done is False
    inst.power_off.assert_not_awaited()
