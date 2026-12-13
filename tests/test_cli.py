import io

from screentime import cli
from screentime.db import Database
from screentime.service import Actor, ScreenTime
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


# ---------------------------------------------------------------- router-check

from screentime.router.base import ClientInfo, RouterError
from screentime.router.fake import FakeRouter


def test_router_check_reports_and_changes_nothing(capsys):
    r = FakeRouter()
    r.blacklist = {"11-22-33-44-55-66": "old block"}
    assert cli.router_check(r) == 0
    out = capsys.readouterr().out
    assert "Logged in" in out
    assert "Access Control: off (blacklist mode)" in out
    assert "11-22-33-44-55-66" in out
    assert "AA-BB-CC-DD-EE-01  192.168.0.101  Living room TV" in out
    assert "won't turn Access Control on" in out  # others already blocked
    assert r.enabled is False and r.blacklist == {"11-22-33-44-55-66": "old block"}


def test_router_check_whitelist_warns(capsys):
    r = FakeRouter()
    r.enabled, r.mode = True, "whitelist"
    assert cli.router_check(r) == 0
    assert "whitelist" in capsys.readouterr().out.lower()


def test_router_check_failure_exit_code(capsys):
    r = FakeRouter()
    r.fail = True
    assert cli.router_check(r) == 1
    assert "Couldn't talk to the router" in capsys.readouterr().err


def test_router_check_command_uses_settings(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ROUTER_MODE", "fake")
    assert run(tmp_path, monkeypatch, ["router-check"]) == 0
    assert "Access Control: off" in capsys.readouterr().out


# ---------------------------------------------------------------- backup / restore

def test_backup_list_and_restore(tmp_path, monkeypatch, capsys):
    run(tmp_path, monkeypatch, ["seed-demo"])
    assert run(tmp_path, monkeypatch, ["backup"]) == 0
    out = capsys.readouterr().out
    name = out.split("Backup written: ")[1].split()[0]
    assert (tmp_path / "backups" / name).is_file()

    s = svc(tmp_path)
    s.delete_kid(s.list_kids()[0]["id"], Actor("system", None, "test"))
    s.db.close()
    check = svc(tmp_path)
    assert len(check.list_kids()) == 1
    check.db.close()

    assert run(tmp_path, monkeypatch, ["backup", "--list"]) == 0
    assert name in capsys.readouterr().out

    assert run(tmp_path, monkeypatch, ["restore", name]) == 0
    out = capsys.readouterr().out
    assert "Restored" in out and "before-restore-" in out
    assert len(svc(tmp_path).list_kids()) == 2


def test_restore_unknown_backup(tmp_path, monkeypatch, capsys):
    assert run(tmp_path, monkeypatch, ["restore", "nope"]) == 1
    assert "No backup called" in capsys.readouterr().err
