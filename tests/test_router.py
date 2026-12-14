from unittest import mock

import pytest

from screentime.router.base import AccessControl, RouterError
from screentime.router.fake import FakeRouter
from screentime.router.sync import RouterSync
from screentime.router.tplink import TplinkC80Client

TV = "AA-BB-CC-DD-EE-01"


@pytest.fixture
def router():
    r = FakeRouter()
    r.enabled, r.mode = True, "blacklist"
    return r


@pytest.fixture
def sync(svc, router, clock, db):
    return RouterSync(svc, router, clock, db, interval=60)


def test_idle_device_blocked_session_unblocks_stop_blocks(svc, sync, router, kid1, tv):
    sync.reconcile()
    assert TV in router.blacklist
    sid = svc.start_session(kid1, tv, "1111")
    sync.reconcile()
    assert TV not in router.blacklist
    svc.stop_session(sid, pin="1111")
    sync.reconcile()
    assert TV in router.blacklist
    assert sync.health.ok


def test_manual_entry_for_other_device_survives(sync, router, tv):
    router.blacklist["11-11-11-11-11-11"] = "Neighbour laptop"
    sync.reconcile()
    assert "11-11-11-11-11-11" in router.blacklist


def test_whitelist_mode_alerts_and_changes_nothing(sync, router, tv):
    router.mode = "whitelist"
    sync.reconcile()
    assert sync.health.alert == "whitelist"
    assert router.blacklist == {}
    assert router.mode == "whitelist"


def test_whitelist_mode_while_disabled_is_never_switched(sync, router, tv):
    router.enabled, router.mode = False, "whitelist"
    sync.reconcile()
    assert (router.enabled, router.mode) == (False, "whitelist")
    assert sync.health.alert == "whitelist"


def test_disabled_with_others_is_not_enabled_until_forced(sync, router, admin, tv):
    router.enabled = False
    router.blacklist["11-11-11-11-11-11"] = "Other"
    sync.reconcile()
    assert router.enabled is False
    assert sync.health.alert == "others_blocked"
    assert sync.health.others == ["11-11-11-11-11-11"]
    sync.force_enable(admin)
    sync.reconcile()
    assert router.enabled is True and router.mode == "blacklist"
    assert sync.health.ok


def test_disabled_with_no_others_is_enabled(sync, router, tv):
    router.enabled = False
    sync.reconcile()
    assert router.enabled is True and router.mode == "blacklist"
    assert TV in router.blacklist


def test_preexisting_entry_survives_device_removal(svc, sync, router, admin, tv):
    router.blacklist[TV] = "set by hand"
    sync.reconcile()
    svc.delete_device(tv, admin)
    sync.reconcile()
    assert TV in router.blacklist
    assert svc.released_macs() == []


def test_app_added_entry_removed_on_device_removal(svc, sync, router, admin, tv):
    sync.reconcile()
    assert TV in router.blacklist
    svc.delete_device(tv, admin)
    sync.reconcile()
    assert TV not in router.blacklist


def test_released_mac_that_is_controlled_again_stays_blocked(svc, sync, router, admin, tv):
    sync.reconcile()
    svc.delete_device(tv, admin)
    svc.create_device("New TV", [TV], admin)
    sync.reconcile()
    assert TV in router.blacklist


def test_two_mac_device_blocked_on_both(svc, sync, router, admin):
    svc.create_device("Console", ["11:22:33:44:55:66", "11:22:33:44:55:67"], admin)
    sync.reconcile()
    assert {"11-22-33-44-55-66", "11-22-33-44-55-67"} <= set(router.blacklist)


def test_paused_sync_makes_no_router_calls(sync, router, admin, clock, tv):
    sync.pause(admin, minutes=15)
    before = router.logins
    sync.reconcile()
    assert router.logins == before
    assert sync.health.alert == "paused"
    clock.advance(15 * 60)
    sync.reconcile()
    assert router.logins == before + 1
    assert sync.health.ok


def test_resume_ends_pause(sync, router, admin, tv):
    sync.pause(admin)
    sync.resume(admin)
    sync.reconcile()
    assert TV in router.blacklist


def test_unreachable_router_alerts_then_recovers(svc, sync, router, kid1, tv, clock):
    router.fail = True
    sync.reconcile()
    assert sync.health.alert == "unreachable" and not sync.health.ok
    assert "password" not in sync.health.message.lower()
    router.fail = False
    sync.reconcile()
    assert sync.health.ok and TV in router.blacklist
    assert sync.health.last_ok_at == clock.now()


def test_reconcile_expires_sessions(svc, sync, router, kid1, tv, clock):
    svc.start_session(kid1, tv, "1111")
    sync.reconcile()
    assert TV not in router.blacklist
    clock.advance(3601)
    sync.reconcile()
    assert TV in router.blacklist


def test_clients_cached(sync, router):
    sync.reconcile()
    assert any(c.hostname == "Living room TV" for c in sync.clients)


def test_on_change_triggers_sync(svc, sync):
    svc.on_change = sync.trigger
    assert not sync._wake.is_set()
    svc.on_change()
    assert sync._wake.is_set()


def test_backoff_schedule(sync, router):
    router.fail = True
    waits = []
    for _ in range(5):
        sync.reconcile()
        waits.append(sync.next_wait())
    assert waits == [5, 15, 60, 60, 60]
    router.fail = False
    sync.reconcile()
    assert sync.next_wait() == 60


def test_fake_router_persists(tmp_path):
    path = tmp_path / "router.json"
    r = FakeRouter(path)
    with r.connect() as c:
        c.block("AA-BB-CC-DD-EE-01", "TV")
    assert "AA-BB-CC-DD-EE-01" in FakeRouter(path).blacklist


# ---------- TP-Link adapter, with the library mocked ----------

def test_tplink_adapter_maps_calls():
    lib = mock.MagicMock()
    lib.get_access_control.return_value = mock.Mock(enable=True, mode="blacklist")
    lib.get_blocked_devices.return_value = [mock.Mock(macaddr="AA-BB-CC-DD-EE-01")]
    lib.get_status.return_value = mock.Mock(devices=[mock.Mock(macaddr="aa-bb-cc-dd-ee-02", ipaddr="192.168.0.5",
                                                               hostname="tv")])
    with mock.patch("screentime.router.tplink.TplinkC80Router", return_value=lib) as cls:
        client = TplinkC80Client("192.168.0.1", "admin", "pw", use_https=True, verify_ssl=False)
        with client.connect() as c:
            assert c.access_control() == AccessControl(True, "blacklist")
            assert c.blocked_macs() == {"AA-BB-CC-DD-EE-01"}
            c.block("AA-BB-CC-DD-EE-03", "TV")
            c.unblock("AA-BB-CC-DD-EE-01")
            c.enable_blacklist()
            assert c.clients()[0].mac == "AA-BB-CC-DD-EE-02"
    cls.assert_called_once_with("https://192.168.0.1", "pw", "admin", verify_ssl=False, timeout=15)
    lib.authorize.assert_called_once()
    lib.logout.assert_called_once()
    lib.block_device.assert_called_once_with("AA-BB-CC-DD-EE-03", "TV")
    lib.unblock_device.assert_called_once_with("AA-BB-CC-DD-EE-01")
    lib.set_access_control.assert_called_once_with(enable=True, mode="blacklist")


def test_tplink_adapter_scrubs_password_from_errors():
    lib = mock.MagicMock()
    lib.authorize.side_effect = Exception("login failed for secretpw")
    with mock.patch("screentime.router.tplink.TplinkC80Router", return_value=lib):
        client = TplinkC80Client("192.168.0.1", "admin", "secretpw", use_https=False, verify_ssl=False)
        with pytest.raises(RouterError) as e:
            with client.connect():
                pass
    assert "secretpw" not in str(e.value)


# ---------- final review fixes ----------

def test_unexpected_error_marks_unhealthy(sync, router, tv):
    sync.reconcile()
    assert sync.health.ok

    def boom():
        raise ValueError("garbled response")
    router.blocked_macs = boom
    sync.reconcile()
    assert not sync.health.ok and sync.health.alert == "unreachable"


def test_router_errors_logged_once_and_recovery_logged(sync, router, svc, tv):
    from screentime import audit
    router.fail = True
    sync.reconcile()
    sync.reconcile()
    router.fail = False
    sync.reconcile()
    actions = [r["action"] for r in audit.query(svc.db, actor_type="system")]
    assert actions.count("router_error") == 1
    assert actions.count("router_recovered") == 1


def test_next_wait_shortened_before_session_end(svc, sync, kid1, tv, clock):
    svc.start_session(kid1, tv, "1111")
    sync.reconcile()
    assert sync.next_wait() == 60
    clock.advance(60 * 60 - 20)
    assert sync.next_wait() <= 21


def test_device_created_mid_reconcile_is_not_wrongly_marked_preexisting(svc, sync, router, admin):
    original = svc.mac_rows
    created = []

    def rows_then_create():
        rows = original()
        if not created:
            created.append(svc.create_device("Late TV", ["11:11:11:11:11:11"], admin))
        return rows
    svc.mac_rows = rows_then_create
    sync.reconcile()
    svc.mac_rows = original
    sync.reconcile()
    assert "11-11-11-11-11-11" in router.blacklist
    svc.delete_device(created[0], admin)
    sync.reconcile()
    assert "11-11-11-11-11-11" not in router.blacklist


def test_held_mac_is_not_blocked_until_hold_ends(svc, router, clock, db, admin, tv):
    holds = {}
    sync = RouterSync(svc, router, clock, db, interval=60, held_macs=lambda: dict(holds))
    svc.unlock(tv, admin, None)
    sync.reconcile()
    assert TV not in router.blacklist
    svc.lock(tv, admin)
    holds[TV] = clock.now() + 8
    sync.reconcile()
    assert TV not in router.blacklist
    assert sync.next_wait() <= 9
    holds.clear()
    sync.reconcile()
    assert TV in router.blacklist


def test_hold_never_unblocks(svc, router, clock, db, tv):
    sync = RouterSync(svc, router, clock, db, interval=60, held_macs=lambda: {TV: clock.now() + 8})
    router.blacklist[TV] = "screentime: TV"
    sync.reconcile()
    assert TV in router.blacklist


def test_on_clients_called_with_router_clients(svc, router, clock, db):
    seen = []
    sync = RouterSync(svc, router, clock, db, interval=60, on_clients=seen.append)
    sync.reconcile()
    assert seen and any(c.hostname == "Living room TV" for c in seen[0])
