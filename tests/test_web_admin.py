import re

import pytest

from screentime.service import Actor
from screentime.web import admin as admin_routes, kids as kids_routes

from .web_helpers import csrf, login, make_client


@pytest.fixture
def env(tmp_path, clock):
    client, app = make_client(tmp_path, clock)
    svc = app.state.service
    aid = svc.create_admin("mum", "correct horse", None)
    admin = Actor("admin", aid, "mum")
    tv = svc.create_device("Living room TV", ["aa:bb:cc:dd:ee:01"], admin)
    k1 = svc.create_kid("Anna", "1111", "daily", {"daily": 60}, "#4f7cff", admin)
    return client, app, svc, admin, tv, k1


def post(client, path, data, page="/admin"):
    data = {**data, "csrf": csrf(client, page)}
    return client.post(path, data=data, follow_redirects=False)


def test_admin_requires_login(env):
    client, *_ = env
    r = client.get("/admin", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin/login"


def test_login_and_logout(env):
    client, *_ = env
    assert login(client).headers["location"] == "/admin"
    assert "Living room TV" in client.get("/admin").text
    post(client, "/admin/logout", {})
    assert client.get("/admin", follow_redirects=False).status_code == 303


def test_wrong_password_and_lockout(env):
    client, *_ = env
    for _ in range(4):
        assert "Wrong username or password" in login(client, password="nope").text
    assert "Too many attempts" in login(client, password="nope").text
    assert "Too many attempts" in login(client).text


def test_session_cookie_lasts_30_days(env):
    client, *_ = env
    r = login(client)
    cookie = r.headers["set-cookie"]
    assert "Max-Age=2592000" in cookie and "httponly" in cookie.lower()


def test_session_cookie_is_sent_when_arriving_from_another_app_or_site(env):
    # Strict would be withheld on such a visit, and the reply's blank session would then replace the login.
    client, *_ = env
    assert "samesite=lax" in login(client).headers["set-cookie"].lower()


def test_every_form_rejects_a_post_without_its_csrf_token(env):
    client, *_ = env
    login(client)
    paths = [r.path for r in [*admin_routes.router.routes, *kids_routes.router.routes] if "POST" in r.methods]
    assert "/admin/logout" in paths and "/kid/{kid_id}/start" in paths
    accepted = [p for p in paths if client.post(re.sub(r"{\w+}", "1", p), follow_redirects=False).status_code != 400]
    assert accepted == []


def test_unlock_and_lock_buttons(env):
    client, app, svc, admin, tv, k1 = env
    login(client)
    post(client, f"/admin/device/{tv}/unlock", {})
    assert svc.device_state(tv)["state"] == "unlocked"
    assert "Unlocked by mum" in client.get("/admin").text
    post(client, f"/admin/device/{tv}/lock", {})
    assert svc.device_state(tv)["state"] == "blocked"


def test_unlock_for_minutes(env):
    client, app, svc, admin, tv, k1 = env
    login(client)
    post(client, f"/admin/device/{tv}/unlock", {"minutes": "30"})
    assert svc.device_state(tv)["unlock"]["reason"] == "timer"


def test_end_session_button(env):
    client, app, svc, admin, tv, k1 = env
    login(client)
    svc.start_session(k1, tv, "1111")
    post(client, f"/admin/device/{tv}/end", {})
    assert svc.device_state(tv)["state"] == "blocked"


def test_bonus_buttons_change_remaining(env):
    client, app, svc, admin, tv, k1 = env
    login(client)
    post(client, f"/admin/kid/{k1}/bonus", {"minutes": "15"})
    post(client, f"/admin/kid/{k1}/bonus", {"minutes": "-5", "note": "rude"})
    assert svc.remaining_seconds(k1) == 70 * 60


def test_create_kid_weekday_weekend(env):
    client, app, svc, *_ = env
    login(client)
    r = post(client, "/admin/kids/new", {"name": "Cleo", "pin": "4321", "color": "#22aa66",
                                          "mode": "weekday_weekend", "weekday": "45", "weekend": "120",
                                          "daily": "60"}, page="/admin/kids/new")
    assert r.status_code == 303
    cleo = [k for k in svc.list_kids() if k["name"] == "Cleo"][0]
    assert cleo["days"] == {"mon": 45, "tue": 45, "wed": 45, "thu": 45, "fri": 45, "sat": 120, "sun": 120}


def test_edit_kid_per_day_and_pin(env):
    client, app, svc, admin, tv, k1 = env
    login(client)
    data = {"name": "Anna", "color": "#4f7cff", "mode": "per_day", "pin": "5555"}
    data.update({d: str(i * 10) for i, d in enumerate(("mon", "tue", "wed", "thu", "fri", "sat", "sun"), 1)})
    post(client, f"/admin/kids/{k1}", data, page=f"/admin/kids/{k1}")
    assert svc.get_kid(k1)["days"]["sun"] == 70
    svc.verify_kid_pin(k1, "5555")


def test_invalid_kid_form_shows_error(env):
    client, *_ = env
    login(client)
    r = post(client, "/admin/kids/new", {"name": "", "pin": "12", "color": "#22aa66", "mode": "daily",
                                          "daily": "60"}, page="/admin/kids/new")
    assert r.status_code == 422 and "Name must be" in r.text


def test_override_add_and_remove(env):
    client, app, svc, admin, tv, k1 = env
    login(client)
    post(client, f"/admin/kids/{k1}/override", {"date": "2026-12-14", "minutes": "10"}, page=f"/admin/kids/{k1}")
    assert svc.remaining_seconds(k1) == 600
    post(client, f"/admin/kids/{k1}/override", {"date": "2026-12-14", "minutes": ""}, page=f"/admin/kids/{k1}")
    assert svc.remaining_seconds(k1) == 3600


def test_devices_add_with_two_macs(env):
    client, app, svc, *_ = env
    login(client)
    post(client, "/admin/devices/new", {"name": "Console", "macs": "11:22:33:44:55:66\n11-22-33-44-55-67"},
         page="/admin/devices/new")
    console = [d for d in svc.list_devices() if d["name"] == "Console"][0]
    assert console["macs"] == ["11-22-33-44-55-66", "11-22-33-44-55-67"]


def test_devices_page_offers_router_clients(env):
    client, app, *_ = env
    app.state.sync.reconcile()
    login(client)
    assert "Kids tablet" in client.get("/admin/devices/new").text


def test_bedtime_form(env):
    client, app, svc, *_ = env
    login(client)
    data = {}
    for d in range(7):
        data[f"start_{d}"], data[f"end_{d}"] = "20:30", "07:00"
    data["enabled_0"] = "on"
    post(client, "/admin/bedtime", data, page="/admin/bedtime")
    bts = svc.get_bedtimes()
    assert bts[0].enabled and not bts[1].enabled


def test_add_admin_and_last_admin_refused(env):
    client, app, svc, admin, *_ = env
    login(client)
    post(client, "/admin/admins", {"action": "create", "username": "dad", "password": "dad password"},
         page="/admin/admins")
    assert [a["username"] for a in svc.list_admins()] == ["dad", "mum"]
    dad = [a for a in svc.list_admins() if a["username"] == "dad"][0]
    post(client, "/admin/admins", {"action": "delete", "admin_id": str(dad["id"])}, page="/admin/admins")
    r = post(client, "/admin/admins", {"action": "delete", "admin_id": str(admin.id)}, page="/admin/admins")
    assert len(svc.list_admins()) == 1
    assert "last admin" in client.get(r.headers["location"]).text


def test_old_cookie_rejected_after_password_change(env):
    client, app, svc, admin, *_ = env
    login(client)
    svc.change_password(admin.id, "brand new pass", admin)
    assert client.get("/admin", follow_redirects=False).status_code == 303


def test_change_own_password(env):
    client, app, svc, *_ = env
    login(client)
    r = post(client, "/admin/account", {"current": "correct horse", "new": "even better pass",
                                         "confirm": "even better pass"}, page="/admin/account")
    assert r.status_code == 303
    # still logged in after changing own password
    assert client.get("/admin", follow_redirects=False).status_code == 200
    svc.authenticate("mum", "even better pass")


def test_history_shows_stats(env, clock):
    client, app, svc, admin, tv, k1 = env
    sid = svc.start_session(k1, tv, "1111")
    clock.advance(25 * 60)
    svc.stop_session(sid, pin="1111")
    login(client)
    html = client.get("/admin/history?period=today").text
    assert re.search(r"Anna.*?25 min", html, re.S)
    assert "session_start" not in html  # actions are shown in words
    assert "Started watching" in html


def test_sync_pause_and_resume(env):
    client, app, svc, *_ = env
    login(client)
    r = post(client, "/admin/sync/pause", {}, page="/admin/router")
    assert r.headers["location"] == "/admin/router"
    assert app.state.sync.paused_until() is not None
    assert "Router sync is paused" in client.get("/admin").text
    post(client, "/admin/sync/resume", {})
    assert app.state.sync.paused_until() is None


def test_force_enable(env):
    client, app, svc, *_ = env
    router = app.state.router
    router.blacklist["11-11-11-11-11-11"] = "other"
    app.state.sync.reconcile()
    login(client)
    assert "/admin/router" in client.get("/admin").text  # banner points to the Router page
    assert "Turn on anyway" in client.get("/admin/router").text
    post(client, "/admin/sync/force-enable", {}, page="/admin/router")
    app.state.sync.reconcile()
    assert router.enabled


def test_fake_router_panel_shown(env):
    client, app, *_ = env
    app.state.sync.reconcile()
    login(client)
    html = client.get("/admin/router").text
    assert "Fake router" in html and "AA-BB-CC-DD-EE-01" in html
    assert "Fake router" not in client.get("/admin").text


def test_admin_post_without_csrf_rejected(env):
    client, app, svc, admin, tv, k1 = env
    login(client)
    r = client.post(f"/admin/device/{tv}/unlock", data={})
    assert r.status_code == 400
    assert svc.device_state(tv)["state"] == "blocked"


def test_router_page_shows_status_and_pause(env):
    client, app, *_ = env
    app.state.sync.reconcile()
    login(client)
    html = client.get("/admin/router").text
    assert "Router in sync" in html and "Pause router sync" in html
    assert "Living room TV" in html  # devices the router sees
    assert "Pause router sync" not in client.get("/admin").text


def test_now_page_device_controls(env):
    client, app, svc, admin, tv, k1 = env
    svc.start_session(k1, tv, "1111")
    login(client)
    html = client.get("/admin").text
    # End session sits in the status line, next to the kid watching
    status = html.split('class="dev-status"', 1)[1].split("</div>", 1)[0]
    assert "Anna" in status and "End session" in status
    # quick Lock / Unlock, and Unlock for… offers durations
    actions = html.split('class="dev-actions"', 1)[1]
    assert "Lock" in actions and "Unlock for" in actions
    for m in ("30", "60", "120"):
        assert f'name="minutes" value="{m}"' in actions


def test_unlock_for_preset(env, clock):
    client, app, svc, admin, tv, k1 = env
    login(client)
    post(client, f"/admin/device/{tv}/unlock", {"minutes": "30"})
    st = svc.device_state(tv)
    assert st["unlock"]["ends_at"] == clock.now() + 30 * 60


# ------------------------------------------------------------------ TV control

from screentime.tv import store as tv_store  # noqa: E402


def _tv_form(client, tv, **extra):
    data = {"name": "Living room TV", "macs": "AA-BB-CC-DD-EE-01", **extra}
    return post(client, f"/admin/devices/{tv}", data, page=f"/admin/devices/{tv}")


def test_device_tv_settings_saved(env):
    client, app, svc, admin, tv, _ = env
    login(client)
    assert "TV control" in client.get(f"/admin/devices/{tv}").text
    r = _tv_form(client, tv, tv_kind="lgwebos", tv_host="10.0.0.5")
    assert r.status_code == 303
    cfg = tv_store.get(app.state.service.db, tv)
    assert cfg.kind == "lgwebos" and cfg.host == "10.0.0.5"
    page = client.get(f"/admin/devices/{tv}").text
    assert "Not paired" in page and "LG Connect Apps" in page
    _tv_form(client, tv, tv_kind="", tv_host="")
    assert tv_store.get(app.state.service.db, tv) is None


def test_new_device_with_tv(env):
    client, app, *_ = env
    login(client)
    r = post(client, "/admin/devices/new", {"name": "Bedroom TV", "macs": "AA-BB-CC-DD-EE-09",
                                            "tv_kind": "lgwebos", "tv_host": ""}, page="/admin/devices/new")
    assert r.status_code == 303
    dev = [d for d in app.state.service.list_devices() if d["name"] == "Bedroom TV"][0]
    assert tv_store.get(app.state.service.db, dev["id"]).kind == "lgwebos"


def test_device_tv_bad_host_rejected(env):
    client, app, svc, admin, tv, _ = env
    login(client)
    r = _tv_form(client, tv, tv_kind="lgwebos", tv_host="not-an-ip")
    assert r.status_code == 422 and "Not an IP address" in r.text
    assert tv_store.get(app.state.service.db, tv) is None


def test_pair_flow_shows_pairing_then_paired(env):
    client, app, svc, admin, tv, _ = env
    login(client)
    _tv_form(client, tv, tv_kind="lgwebos", tv_host="10.0.0.5")
    worker = app.state.tv
    real_start = worker._pair
    worker._pair = lambda *a: None  # hold the background pairing to see the waiting page
    r = post(client, f"/admin/devices/{tv}/tv/pair", {}, page=f"/admin/devices/{tv}")
    assert r.status_code == 303
    page = client.get(f"/admin/devices/{tv}").text
    assert "Accept the prompt on the TV" in page and 'http-equiv="refresh"' in page
    worker._pair = real_start
    worker._pair(tv, "10.0.0.5", admin)
    page = client.get(f"/admin/devices/{tv}").text
    assert "Paired" in page and 'http-equiv="refresh"' not in page


def test_pair_without_address_flashes_error(env):
    client, app, svc, admin, tv, _ = env
    login(client)
    _tv_form(client, tv, tv_kind="lgwebos", tv_host="")
    post(client, f"/admin/devices/{tv}/tv/pair", {}, page=f"/admin/devices/{tv}")
    assert "address isn" in client.get(f"/admin/devices/{tv}").text


def _pair_now(app, tv, key="secret-key-xyz"):
    tv_store.configure(app.state.service.db, tv, "lgwebos", "10.0.0.5")
    tv_store.set_status(app.state.service.db, tv, "paired", key=key)


def test_test_button_flash_messages(env):
    client, app, svc, admin, tv, _ = env
    login(client)
    _pair_now(app, tv)
    post(client, f"/admin/devices/{tv}/tv/test", {}, page=f"/admin/devices/{tv}")
    assert "Sent. Check the TV." in client.get(f"/admin/devices/{tv}").text
    app.state.tv.client.reachable = False
    post(client, f"/admin/devices/{tv}/tv/test", {}, page=f"/admin/devices/{tv}")
    assert "TV not reachable" in client.get(f"/admin/devices/{tv}").text


def test_unpair(env):
    client, app, svc, admin, tv, _ = env
    login(client)
    _pair_now(app, tv)
    post(client, f"/admin/devices/{tv}/tv/unpair", {}, page=f"/admin/devices/{tv}")
    assert tv_store.get(app.state.service.db, tv).status == "unpaired"


def test_now_page_shows_tv_off_line(env, clock):
    client, app, svc, admin, tv, _ = env
    login(client)
    _pair_now(app, tv)
    svc.unlock(tv, admin, None)
    app.state.tv.step()
    svc.lock(tv, admin)
    app.state.tv.step()
    assert "TV switched off" in client.get("/admin").text
    clock.advance(1)
    svc.unlock(tv, admin, None)
    svc.lock(tv, admin)
    app.state.tv.client.reachable = False
    app.state.tv.step()
    assert "didn" in client.get("/admin").text and "it may have been off" in client.get("/admin").text


def test_now_page_shows_pair_again(env):
    client, app, svc, admin, tv, _ = env
    login(client)
    _pair_now(app, tv)
    tv_store.set_status(app.state.service.db, tv, "key_rejected", key=None)
    assert "pair again" in client.get("/admin").text


def test_key_not_in_any_page(env):
    client, app, svc, admin, tv, _ = env
    login(client)
    _pair_now(app, tv)
    app.state.tv._pair(tv, "10.0.0.5", admin)  # writes a tv_pair audit row
    for path in ("/admin", "/admin/devices", f"/admin/devices/{tv}", "/admin/history"):
        assert "secret-key-xyz" not in client.get(path).text
        assert "fake-key" not in client.get(path).text


@pytest.mark.parametrize("lost", [False, True])
def test_history_shows_tv_switched_off(env, clock, lost):
    client, app, svc, admin, tv, _ = env
    login(client)
    svc.unlock(tv, admin, None)
    clock.advance(600)
    svc.end_tv_off(svc.open_window(tv), clock.now() - 60, lost=lost)
    assert "9 min, TV switched off" in client.get("/admin/history?period=today").text
