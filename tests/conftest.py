from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from screentime.clock import FakeClock
from screentime.db import Database
from screentime.service import ScreenTime, Actor

TZ = ZoneInfo("Europe/Berlin")


def ts(s: str) -> int:
    return int(datetime.fromisoformat(s).replace(tzinfo=TZ).timestamp())


@pytest.fixture
def clock():
    return FakeClock(ts("2026-12-14T10:00"))  # a Monday


@pytest.fixture
def db():
    return Database(":memory:")


@pytest.fixture
def svc(db, clock):
    return ScreenTime(db, clock, TZ)


@pytest.fixture
def admin(svc):
    aid = svc.create_admin("mum", "correct horse", None)
    return Actor("admin", aid, "mum")


@pytest.fixture
def tv(svc, admin):
    return svc.create_device("Living room TV", ["aa:bb:cc:dd:ee:01"], admin)


@pytest.fixture
def kid1(svc, admin):
    return svc.create_kid("Kid 1", "1111", "daily", {"daily": 60}, "#4f7cff", admin)


@pytest.fixture
def kid2(svc, admin):
    return svc.create_kid("Kid 2", "2222", "daily", {"daily": 60}, "#ff7c4f", admin)


from screentime.security import use_fast_hashing  # noqa: E402

use_fast_hashing()
