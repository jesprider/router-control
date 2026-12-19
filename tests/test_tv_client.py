import asyncio
from unittest import mock

import pytest
from aiowebostv.exceptions import WebOsTvConnectionError, WebOsTvPairError

from screentime.tv.base import TvKeyRejected, TvNoAnswer, TvPairRefused, TvPairTimeout, TvUnreachable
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
    inst.is_connected.return_value = True
    inst.tv_state.is_on = True
    inst.tv_state.power_state = {"state": "Active"}

    async def register(callback):  # the library calls a new callback with the current state
        inst.callback = callback
        await callback(inst.tv_state)

    inst.register_state_update_callback = register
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


# ---------- watching ----------

def test_fake_watch_reports_state_until_told_to_stop():
    tv = FakeTv()
    tv.beat = 0.01
    states = []

    def seen(on):
        states.append(on)
        tv.on = False
        return on

    tv.watch(HOST, "k", seen)
    assert states == [True, False]
    assert tv.calls == []

    def unplug(on):
        tv.reachable = False
        return True

    with pytest.raises(TvUnreachable):
        tv.watch(HOST, "k", unplug)
    tv.reachable = True
    tv.rejected_keys.add("old")
    with pytest.raises(TvKeyRejected):
        tv.watch(HOST, "old", unplug)


def test_fake_tv_is_off_after_switch_off():
    tv = FakeTv()
    assert tv.on is True
    tv.switch_off(HOST, "k", None, 0)
    assert tv.on is False


def _watch(inst, seen, beat=0.01):
    with mock.patch("screentime.tv.webos.WebOsClient", return_value=inst), \
            mock.patch("screentime.tv.webos.WATCH_BEAT", beat):
        WebOsTvClient().watch(HOST, "k", seen)


def _report(inst, on):
    """The TV reports a power change; the library runs the callback as a task."""
    inst.tv_state.is_on = on
    inst.tasks = [asyncio.get_running_loop().create_task(inst.callback(inst.tv_state))]


def test_watch_reports_first_state_and_changes():
    inst = _mock_client()
    states = []

    def seen(on):
        states.append(on)
        if on:
            _report(inst, False)
        return on

    _watch(inst, seen, beat=30)  # a change arrives right away, not with the next beat
    assert states == [True, False]
    inst.disconnect.assert_awaited_once()
    inst.send_message.assert_not_awaited()
    inst.power_off.assert_not_awaited()


def test_watch_repeats_state_on_every_beat():
    states = []

    def seen(on):
        states.append(on)
        return len(states) < 3

    _watch(_mock_client(), seen)
    assert states == [True, True, True]


def test_watch_raises_when_connection_is_lost():
    inst = _mock_client()
    states = []

    def seen(on):
        states.append(on)
        inst.is_connected.return_value = False
        return True

    with pytest.raises(TvUnreachable):
        _watch(inst, seen)
    assert states == [True]


def test_watch_ignores_off_from_a_closing_connection():
    inst = _mock_client()
    states = []

    def seen(on):
        states.append(on)
        inst.is_connected.return_value = False
        inst.tv_state.power_state = {}
        _report(inst, False)  # the library clears its state on every disconnect
        return True

    with pytest.raises(TvUnreachable):
        _watch(inst, seen, beat=30)
    assert states == [True]


def test_watch_delivers_off_reported_just_before_disconnect():
    inst = _mock_client()
    states = []

    async def off_then_disconnect():
        inst.tv_state.is_on = False
        await inst.callback(inst.tv_state)
        inst.is_connected.return_value = False

    def seen(on):
        states.append(on)
        if on:
            inst.tasks = [asyncio.get_running_loop().create_task(off_then_disconnect())]
        return True

    with pytest.raises(TvUnreachable):
        _watch(inst, seen)
    assert states == [True, False]


def test_watch_gives_up_on_connect_budget():
    inst = _mock_client()

    async def hang():
        await asyncio.sleep(30)

    inst.connect.side_effect = hang
    with mock.patch("screentime.tv.webos.CONNECT_BUDGET", 0.05), pytest.raises(TvNoAnswer):
        _watch(inst, lambda on: True)


def test_watch_delivers_off_when_the_tv_closes_the_connection_with_it():
    """The library can handle the report after it noticed the close, and clears its state before the callback runs."""
    inst = _mock_client()
    states = []

    def seen(on):
        states.append(on)
        if on:
            inst.is_connected.return_value = False
            inst.tv_state.is_on, inst.tv_state.power_state = False, {"state": "Active Standby"}
            callback = inst.callback(inst.tv_state)
            inst.tv_state.power_state = {}
            inst.tasks = [asyncio.ensure_future(callback)]
        return on

    _watch(inst, seen)
    assert states == [True, False]


def test_watch_delivers_off_that_arrives_on_the_beat():
    inst = _mock_client()
    states = []
    real_wait_for = asyncio.wait_for

    async def wait_for(aw, timeout):
        if not states:
            return await real_wait_for(aw, timeout)
        aw.close()
        inst.tv_state.is_on = False
        await inst.callback(inst.tv_state)
        inst.is_connected.return_value = False
        raise TimeoutError

    def seen(on):
        states.append(on)
        return on

    with mock.patch("screentime.tv.webos.asyncio.wait_for", wait_for):
        _watch(inst, seen)
    assert states == [True, False]
