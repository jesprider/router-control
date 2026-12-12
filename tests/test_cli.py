import io

from screentime import cli
from screentime.db import Database
from screentime.service import ScreenTime
from screentime.clock import SystemClock

from .conftest import TZ


def run(tmp_path, monkeypatch, argv, stdin=""):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    return cli.main(argv)


def svc(tmp_path):
    return ScreenTime(Database(tmp_path / "screentime.db"), SystemClock(), TZ)


def test_create_admin(tmp_path, monkeypatch, capsys):
    assert run(tmp_path, monkeypatch, ["create-admin", "mum", "--password-stdin"], "correct horse\n") == 0
    assert svc(tmp_path).authenticate("mum", "correct horse")["username"] == "mum"
    assert "secret" not in capsys.readouterr().out.lower()


def test_create_admin_duplicate_fails(tmp_path, monkeypatch):
    run(tmp_path, monkeypatch, ["create-admin", "mum", "--password-stdin"], "correct horse\n")
    assert run(tmp_path, monkeypatch, ["create-admin", "mum", "--password-stdin"], "correct horse\n") == 1


def test_reset_password(tmp_path, monkeypatch):
    run(tmp_path, monkeypatch, ["create-admin", "mum", "--password-stdin"], "correct horse\n")
    assert run(tmp_path, monkeypatch, ["reset-password", "mum", "--password-stdin"], "new password 1\n") == 0
    svc(tmp_path).authenticate("mum", "new password 1")


def test_reset_password_unknown_user(tmp_path, monkeypatch):
    assert run(tmp_path, monkeypatch, ["reset-password", "ghost", "--password-stdin"], "new password 1\n") == 1
