import re

import pytest

from screentime.service import Actor

from .web_helpers import csrf, make_client


@pytest.fixture
def env(tmp_path, clock):
    client, app = make_client(tmp_path, clock)
    svc = app.state.service
    aid = svc.create_admin("mum", "correct horse", None)
    admin = Actor("admin", aid, "mum")
    tv = svc.create_device("Living room TV", ["aa:bb:cc:dd:ee:01"], admin)
    k1 = svc.create_kid("Anna", "1111", "daily", {"daily": 60}, "#4f7cff", admin)
    k2 = svc.create_kid("Ben", "2222", "daily", {"daily": 45}, "#ff7c4f", admin)
    return client, app, svc, admin, tv, k1, k2


def test_index_lists_kids(env):
    client, *_ = env
    html = client.get("/").text
    assert "Anna" in html and "Ben" in html and "60 min" in html


def test_pages_link_icons_that_exist(env):
    client, *_ = env
    for path in ("/", "/admin/login"):
        icons = re.findall(r'<link rel="(?:icon|apple-touch-icon)" href="([^"]+)"', client.get(path).text)
        assert len(icons) == 3
        for href in icons:
            r = client.get(href)
            assert r.status_code == 200 and r.headers["content-type"].startswith("image/")


def test_post_without_csrf_is_rejected(env):
    client, app, svc, admin, tv, k1, k2 = env
    r = client.post(f"/kid/{k1}/start", data={"device_id": tv, "pin": "1111"})
    assert r.status_code == 400
    assert svc.device_state(tv)["state"] == "blocked"


def test_start_with_correct_pin_starts_session(env):
    client, app, svc, admin, tv, k1, k2 = env
    token = csrf(client, f"/kid/{k1}")
    r = client.post(f"/kid/{k1}/start", data={"device_id": tv, "pin": "1111", "csrf": token},
                    follow_redirects=False)
    assert r.status_code == 303
    assert svc.device_state(tv)["state"] == "session"
    page = client.get(f"/kid/{k1}").text
    assert "Stop" in page and "Living room TV" in page


def test_wrong_pin_shows_message(env):
    client, app, svc, admin, tv, k1, k2 = env
    token = csrf(client, f"/kid/{k1}")
    page = client.post(f"/kid/{k1}/start", data={"device_id": tv, "pin": "9999", "csrf": token}).text
    assert "Wrong PIN" in page


def test_busy_device_message_names_the_other_kid(env):
    client, app, svc, admin, tv, k1, k2 = env
    svc.start_session(k1, tv, "1111")
    token = csrf(client, f"/kid/{k2}")
    page = client.post(f"/kid/{k2}/start", data={"device_id": tv, "pin": "2222", "csrf": token}).text
    assert "Anna is watching" in page


def test_stop_returns_to_ready(env):
    client, app, svc, admin, tv, k1, k2 = env
    svc.start_session(k1, tv, "1111")
    token = csrf(client, f"/kid/{k1}")
    client.post(f"/kid/{k1}/stop", data={"pin": "1111", "csrf": token})
    assert svc.device_state(tv)["state"] == "blocked"


def test_status_json_counts_down(env, clock):
    client, app, svc, admin, tv, k1, k2 = env
    svc.start_session(k1, tv, "1111")
    a = client.get(f"/api/kid/{k1}/status").json()
    clock.advance(120)
    b = client.get(f"/api/kid/{k1}/status").json()
    assert a["remaining_s"] - b["remaining_s"] == 120
    assert b["session"]["device"] == "Living room TV"


def test_bedtime_shown(env):
    client, app, svc, admin, tv, k1, k2 = env
    svc.set_bedtime(0, True, "09:00", "11:00", admin)
    assert "Bedtime until 11:00" in client.get(f"/kid/{k1}").text


def test_admin_unlocked_device_shown(env):
    client, app, svc, admin, tv, k1, k2 = env
    svc.unlock(tv, admin, None)
    assert "Unlocked by a parent" in client.get(f"/kid/{k1}").text


def test_kid_pages_have_no_admin_forms(env):
    client, app, svc, admin, tv, k1, k2 = env
    for path in ("/", f"/kid/{k1}"):
        assert 'action="/admin' not in client.get(path).text


def test_unknown_kid_404(env):
    client, *_ = env
    assert client.get("/kid/999").status_code == 404


def test_healthz(env):
    client, *_ = env
    assert client.get("/healthz").json()["ok"] is True
