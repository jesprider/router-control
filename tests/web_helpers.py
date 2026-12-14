import re
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from screentime.config import Settings
from screentime.router.fake import FakeRouter
from screentime.tv.fake import FakeTv
from screentime.web.app import create_app


def make_settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path, db_path=tmp_path / "t.db", tz=ZoneInfo("Europe/Berlin"), router_mode="fake",
        router_host="192.168.0.1", router_username="admin", router_password="", router_use_https=False,
        router_verify_ssl=False, secret_key="test-secret",
    )


def make_client(tmp_path, clock):
    router = FakeRouter()
    app = create_app(make_settings(tmp_path), clock=clock, router=router, tv_client=FakeTv(), start_sync=False)
    app.state.tv.background = False  # tests call step() and look at the result straight away
    return TestClient(app), app


def csrf(client: TestClient, path: str = "/") -> str:
    html = client.get(path).text
    m = re.search(r'name="csrf" value="([^"]+)"', html)
    assert m, f"no csrf token on {path}"
    return m.group(1)


def login(client: TestClient, username="mum", password="correct horse"):
    token = csrf(client, "/admin/login")
    return client.post("/admin/login", data={"username": username, "password": password, "csrf": token},
                       follow_redirects=False)
