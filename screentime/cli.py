"""Command line: ``screentime create-admin NAME``, ``reset-password NAME``, ``serve``, ``seed-demo``,
``router-check``."""

from __future__ import annotations

import argparse
import getpass
import sys

from .clock import SystemClock
from .config import Settings
from .db import Database
from .router.base import RouterError
from .service import ScreenTime, RuleError, Actor


def _service() -> ScreenTime:
    settings = Settings.from_env()
    return ScreenTime(Database(settings.db_path), SystemClock(), settings.tz)


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\n")
    first = getpass.getpass("Password (at least 8 characters): ")
    if getpass.getpass("Repeat password: ") != first:
        raise RuleError("invalid", "Passwords don't match")
    return first


def router_check(router) -> int:
    """Log in, show what the router has, log out. Read-only: changes nothing on the router."""
    try:
        with router.connect() as conn:
            print("Logged in to the router.")
            ac = conn.access_control()
            blocked = sorted(conn.blocked_macs())
            clients = conn.clients()
    except RouterError as e:
        print(f"Couldn't talk to the router: {e}", file=sys.stderr)
        return 1
    print(f"Access Control: {'on' if ac.enabled else 'off'} ({ac.mode} mode)")
    print(f"Blacklist ({len(blocked)}):")
    for mac in blocked:
        print(f"  {mac}")
    print(f"Connected devices ({len(clients)}):")
    for c in clients:
        print(f"  {c.mac}  {c.ip}  {c.hostname}")
    if ac.mode == "whitelist":
        print("Note: Access Control is in whitelist mode. The app won't change anything until you switch "
              "it to blacklist in the router.")
    elif not ac.enabled and blocked:
        print("Note: Access Control is off and devices are already on the blacklist. The app won't turn "
              "Access Control on (that would block them) until you choose 'Turn on anyway' in the app.")
    elif not ac.enabled:
        print("Note: Access Control is off. On its first sync the app will turn it on in blacklist mode; "
              "with an empty blacklist nothing gets blocked.")
    print("Logged out. Nothing was changed.")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="screentime")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, help_ in (("create-admin", "create an admin account"), ("reset-password", "reset an admin's password")):
        sp = sub.add_parser(name, help=help_)
        sp.add_argument("username")
        sp.add_argument("--password-stdin", action="store_true", help="read the password from standard input")
    sv = sub.add_parser("serve", help="run the web app")
    sv.add_argument("--host", default="0.0.0.0")
    sv.add_argument("--port", type=int, default=None)
    sv.add_argument("--reload", action="store_true")
    sub.add_parser("seed-demo", help="add demo kids and a TV (for trying the app with the fake router)")
    sub.add_parser("router-check", help="log in to the router and show its state, changing nothing")
    args = p.parse_args(argv)

    if args.cmd == "router-check":
        from .router import make_router

        return router_check(make_router(Settings.from_env()))

    if args.cmd == "serve":
        import uvicorn

        port = args.port or Settings.from_env().app_port
        uvicorn.run("screentime.web.app:build", factory=True, host=args.host, port=port, reload=args.reload)
        return 0

    try:
        svc = _service()
        setup = Actor("system", None, "command line")
        if args.cmd == "create-admin":
            svc.create_admin(args.username, _read_password(args.password_stdin), setup)
            print(f"Admin '{args.username}' created.")
        elif args.cmd == "reset-password":
            admin = next((a for a in svc.list_admins() if a["username"].lower() == args.username.lower()), None)
            if not admin:
                raise RuleError("not_found", f"No admin called '{args.username}'")
            svc.change_password(admin["id"], _read_password(args.password_stdin), setup)
            print(f"Password for '{admin['username']}' changed. They've been logged out everywhere.")
        elif args.cmd == "seed-demo":
            if svc.list_kids():
                print("There are kids already; not adding demo data.")
                return 0
            svc.create_kid("Anna", "1111", "weekday_weekend", {"weekday": 60, "weekend": 120}, "#4f7cff", setup)
            svc.create_kid("Ben", "2222", "daily", {"daily": 45}, "#f0803c", setup)
            svc.create_device("Living room TV", ["AA-BB-CC-DD-EE-01"], setup)
            print("Added kids Anna (PIN 1111) and Ben (PIN 2222), and a Living room TV.")
    except RuleError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
