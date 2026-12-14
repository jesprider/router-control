from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from screentime.clock import FakeClock, day_bounds, local_date, next_midnight
from screentime.db import SCHEMA_VERSION, Database
from screentime.macs import normalize_mac

TZ = ZoneInfo("Europe/Berlin")


def ts(s: str) -> int:
    return int(datetime.fromisoformat(s).replace(tzinfo=TZ).timestamp())


def test_migrations_create_all_tables():
    db = Database(":memory:")
    names = {r["name"] for r in db.query("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {
        "admins", "kids", "allowance_overrides", "bonuses", "devices", "device_macs",
        "sessions", "unlocks", "bedtime", "audit_log", "app_state",
    } <= names
    assert db.one("PRAGMA user_version")[0] == SCHEMA_VERSION == 2


def test_migrations_are_idempotent(tmp_path):
    path = tmp_path / "x.db"
    Database(path).execute("INSERT INTO app_state(key, value) VALUES ('a', 'b')")
    db = Database(path)
    assert db.one("SELECT value FROM app_state WHERE key='a'")["value"] == "b"


def test_bedtime_rows_seeded_for_every_weekday():
    db = Database(":memory:")
    assert [r["weekday"] for r in db.query("SELECT weekday FROM bedtime ORDER BY weekday")] == list(range(7))


def test_tx_rolls_back_on_error():
    db = Database(":memory:")
    with pytest.raises(RuntimeError):
        with db.tx():
            db.execute("INSERT INTO app_state(key, value) VALUES ('k', 'v')")
            raise RuntimeError
    assert db.one("SELECT * FROM app_state WHERE key='k'") is None


def test_next_midnight_normal_day():
    assert next_midnight(ts("2026-12-12T15:00"), TZ) == ts("2026-12-13T00:00")


def test_next_midnight_on_dst_day_is_23_hours_after_previous():
    start = ts("2026-03-29T00:00")
    assert next_midnight(start, TZ) - start == 23 * 3600


def test_local_date_and_day_bounds():
    t = ts("2026-12-12T23:59")
    assert local_date(t, TZ) == "2026-12-12"
    assert day_bounds("2026-12-12", TZ) == (ts("2026-12-12T00:00"), ts("2026-12-13T00:00"))


def test_fake_clock_advances():
    c = FakeClock(100)
    c.advance(50)
    assert c.now() == 150
    c.set(10)
    assert c.now() == 10


@pytest.mark.parametrize("raw", ["aa:bb:cc:dd:ee:ff", "AA-BB-CC-DD-EE-FF", "aabbccddeeff", " Aa:bB:cc:DD:ee:FF "])
def test_normalize_mac_accepts_common_formats(raw):
    assert normalize_mac(raw) == "AA-BB-CC-DD-EE-FF"


@pytest.mark.parametrize("raw", ["zz-bb-cc-dd-ee-ff", "aa:bb:cc", "", "aa:bb:cc:dd:ee:ff:00"])
def test_normalize_mac_rejects_garbage(raw):
    with pytest.raises(ValueError):
        normalize_mac(raw)


def test_tv_mode_setting(tmp_path):
    import pytest

    from screentime.config import Settings

    env = {"DATA_DIR": str(tmp_path)}
    assert Settings.from_env(env).tv_mode == "webos"
    assert Settings.from_env({**env, "TV_MODE": "fake"}).tv_mode == "fake"
    with pytest.raises(ValueError):
        Settings.from_env({**env, "TV_MODE": "other"})
