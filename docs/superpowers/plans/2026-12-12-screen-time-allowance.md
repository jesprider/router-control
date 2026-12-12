# Screen-time Allowance Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A LAN web app that gives each kid a daily screen-time allowance on shared devices, enforced by putting devices on the TP-Link Archer C80 Access Control blacklist, with an admin area for parents.

**Architecture:** One Python process. Pure domain logic (allowance and session rules, with an injected clock) sits over a SQLite store. A single background router-sync thread reconciles the desired blocked/unblocked state to a `RouterClient` (fake for now, real `TplinkC80Router` adapter included but untested on hardware). FastAPI serves server-rendered Jinja2 pages for kids and admins.

**Tech Stack:** Python 3.12, FastAPI, Uvicorn, Jinja2, stdlib `sqlite3`, argon2-cffi, itsdangerous (Starlette sessions), python-multipart, tplinkrouterc6u 5.45.0, pytest + httpx. Managed with `uv`. Docker for deployment.

**Spec:** `docs/superpowers/specs/2026-12-12-screen-time-allowance-design.md`

## Global Constraints

- The app only ever touches Access Control: enable flag, blacklist mode, and blacklist entries whose MAC belongs to a controlled device. It never switches to or from whitelist mode.
- Never log or render `ROUTER_PASSWORD`, password hashes or PIN hashes.
- All times are stored as integer Unix seconds (UTC). Local dates (`YYYY-MM-DD`) and wall-clock times use `TZ` (default `Europe/Berlin`).
- Allowance resets at local midnight. No carry-over. Bonus is today only. Remaining never goes below 0.
- One running session per device and per kid. Sessions and admin unlocks end at local midnight.
- Reconcile interval is 60 s. Retry backoff is 5 s, 15 s, 60 s. Sync pause lasts 15 min.
- PIN and admin login: 5 wrong attempts lock for 5 minutes. Admin login cookie lasts 30 days.
- Bonus quick buttons are +15, +30 and +60. The audit log is kept for 365 days.
- `ROUTER_MODE=fake|tplink`, default `fake`.

## Review Focus

1. **Bedtime windows that cross midnight** (21:00–07:00). Start must be refused at 06:30 because of the previous day's window. A session started at 20:00 must end at 21:00. Tested in Task 2.
2. **Restart after a long downtime.** Sessions and unlocks whose planned end time passed while the server was down must close at the planned end time, so the kid isn't charged extra, and the device must end up blocked. Tested in Task 3.
3. **MAC formats.** `aa:bb:cc:dd:ee:ff`, `AA-BB-CC-DD-EE-FF` and `aabbccddeeff` all match the same device, and duplicates across devices are rejected. Tested in Task 2.
4. **Deleting a kid with history.** The stats and the log must still show the kid's name, so kids are soft-deleted. Tested in Task 3.
5. **Two admins acting at once** (both press Unlock). There must be no duplicate active unlocks and no exception. Tested in Task 3.

---

## File structure

```
pyproject.toml
screentime/
  __init__.py
  config.py          Settings from env
  clock.py           Clock protocol, SystemClock, FakeClock, local-time helpers
  db.py              Database (one connection + RLock), migrations, schema
  macs.py            normalize_mac
  schedule.py        allowance schedule + bedtime pure functions
  security.py        hash/verify password & PIN, lockout helpers
  service.py         ScreenTime service: kids, devices, sessions, unlocks, bonuses, admins
  audit.py           audit log writes, queries, stats
  router/
    __init__.py      make_router(settings)
    base.py          RouterClient protocol, RouterError, AccessControl, Client dataclasses
    fake.py          FakeRouter (in-memory, optional JSON persistence)
    tplink.py        TplinkC80Client adapter
    sync.py          RouterSync: reconcile, background thread, pause, health
  web/
    __init__.py
    app.py           create_app(settings, clock=None, router=None)
    deps.py          csrf, current admin, flash
    kids.py          kid routes
    admin.py         admin routes
    templates/*.html
    static/style.css, static/app.js
  cli.py             create-admin, reset-password
tests/
Dockerfile, docker-compose.yml, .env.example
docs/install-omv8.md, README.md
```

## Schema (migration 1)

```sql
admins(id INTEGER PK, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL,
       session_version INTEGER NOT NULL DEFAULT 1, failed_attempts INTEGER NOT NULL DEFAULT 0,
       locked_until INTEGER, created_at INTEGER NOT NULL, deleted_at INTEGER)
kids(id INTEGER PK, name TEXT NOT NULL, color TEXT NOT NULL DEFAULT '#4f7cff', pin_hash TEXT NOT NULL,
     schedule_mode TEXT NOT NULL CHECK(schedule_mode IN ('daily','weekday_weekend','per_day')),
     mon INT, tue INT, wed INT, thu INT, fri INT, sat INT, sun INT,   -- minutes, always all 7 filled
     failed_pin_attempts INTEGER NOT NULL DEFAULT 0, pin_locked_until INTEGER,
     created_at INTEGER NOT NULL, deleted_at INTEGER)
allowance_overrides(kid_id INT, date TEXT, minutes INT NOT NULL, PRIMARY KEY(kid_id, date))
bonuses(id PK, kid_id INT, date TEXT, minutes INT, note TEXT, admin_id INT, created_at INT)
devices(id PK, name TEXT NOT NULL, created_at INT, deleted_at INT)
device_macs(id PK, device_id INT NOT NULL, mac TEXT NOT NULL, preexisting_block INT NULL,  -- NULL = not yet checked
            released INT NOT NULL DEFAULT 0)
  -- unique index on mac WHERE released = 0
sessions(id PK, kid_id INT, device_id INT, started_at INT, planned_end_at INT, planned_end_reason TEXT,
         ended_at INT NULL, end_reason TEXT NULL)
unlocks(id PK, device_id INT, admin_id INT, started_at INT, planned_end_at INT, planned_end_reason TEXT,
        ended_at INT NULL, end_reason TEXT NULL)
bedtime(weekday INT PK CHECK(weekday BETWEEN 0 AND 6), enabled INT NOT NULL DEFAULT 0,
        start TEXT NOT NULL DEFAULT '20:30', end TEXT NOT NULL DEFAULT '07:00')
audit_log(id PK, at INT, actor_type TEXT CHECK(actor_type IN ('kid','admin','system')),
          actor_id INT NULL, actor_name TEXT, device_id INT NULL, action TEXT, details TEXT)  -- details JSON
app_state(key TEXT PK, value TEXT)   -- sync_paused_until, force_enable_access_control
```

End reasons are `stopped`, `time_up`, `bedtime`, `midnight`, `admin_end`, `admin_lock`, `admin_unlock` (the session was ended by an unlock), `timer` (an unlock reached its N minutes) and `restart_recovered` (not used, since natural reasons are kept).

---

### Task 1: Project skeleton, config, clock, database

**Files:** `pyproject.toml`, `screentime/{__init__,config,clock,db,macs}.py`, `tests/conftest.py`, `tests/test_db.py`, `tests/test_clock.py`

**Produces:**
- `Settings` (frozen dataclass): `data_dir: Path`, `db_path: Path`, `tz: ZoneInfo`, `router_mode: str`, `router_host`, `router_username='admin'`, `router_password`, `router_use_https: bool`, `router_verify_ssl: bool`, `secret_key: str`, `app_port=8080`, `reconcile_interval=60`. `Settings.from_env(env=os.environ)`. `secret_key` is generated and stored in `data_dir/secret_key` if unset.
- `Clock` protocol: `now() -> int`. `SystemClock`, `FakeClock(start: int)` with `.advance(seconds)` and `.set(ts)`.
- `local_dt(ts, tz) -> datetime`, `local_date(ts, tz) -> str`, `next_midnight(ts, tz) -> int`, `day_bounds(date_str, tz) -> (int, int)`.
- `Database(path)`: `.execute(sql, params)`, `.query(sql, params) -> list[sqlite3.Row]`, `.one(...)`, `.tx()` context manager (a re-entrant lock and BEGIN IMMEDIATE / COMMIT). Runs migrations on open. WAL, foreign keys on. `":memory:"` is supported.
- `normalize_mac(s) -> str` returns `AA-BB-CC-DD-EE-FF` or raises `ValueError`.

- [ ] Tests: migrations create all tables and `user_version == 1`. Running them twice is a no-op. `next_midnight` across DST (2026-03-29 in Europe/Berlin is a 23 h day). `normalize_mac` accepts the three formats and rejects `zz-..` and short input.
- [ ] Implement, run `uv run pytest`, then commit.

### Task 2: Pure rules: schedules, bedtime, session end

**Files:** `screentime/schedule.py`, `tests/test_schedule.py`

**Produces:**
- `WEEKDAYS = ('mon','tue','wed','thu','fri','sat','sun')`
- `base_minutes(days: dict[str,int], override: int|None, date_str) -> int`
- `expand_schedule(mode, *, daily=None, weekday=None, weekend=None, per_day=None) -> dict[str,int]` (validates 0..1440)
- `infer_mode_fields(mode, days) -> dict`. Pre-fills the form when switching modes. Daily uses `mon`. Weekday/weekend uses `mon` and `sat`.
- `Bedtime(weekday:int, enabled:bool, start:time, end:time)`
- `in_bedtime(ts, bedtimes: list[Bedtime], tz) -> bool`. If `end <= start`, the window runs over midnight into the next day.
- `next_bedtime_start(ts, bedtimes, tz) -> int|None` (looks 8 days ahead)
- `bedtime_ends_at(ts, bedtimes, tz) -> int|None` (when the current window ends)
- `plan_end(now, remaining_s, bedtimes, tz) -> (int, str)`. The minimum of `now+remaining`→`time_up`, the next bedtime start→`bedtime`, and the next midnight→`midnight`.

- [ ] Tests: each mode expands correctly. An override wins, and an override of 0 gives 0. Bedtime 21:00–07:00 on Mon: Mon 22:00 is True, Tue 06:30 is True, Tue 07:00 is False. A disabled weekday is ignored. `plan_end` at 20:00 with 120 min left and bedtime 21:00 gives (21:00, `bedtime`). At 23:30 with 60 min left and no bedtime it gives (midnight, `midnight`).
- [ ] Implement, test, commit.

### Task 3: Service: kids, devices, sessions, unlocks, bonuses, audit, stats

**Files:** `screentime/security.py`, `screentime/service.py`, `screentime/audit.py`, `tests/test_service_*.py`

**Produces** `ScreenTime(db: Database, clock: Clock, tz: ZoneInfo, on_change: Callable[[], None] = lambda: None)`. `on_change` is called after every change that affects router state.

- Errors: `class RuleError(Exception)` with a `.code` from `pin_locked`, `bad_pin`, `no_time`, `device_busy`, `kid_busy`, `bedtime`, `device_unlocked`, `not_found`, `last_admin`, `invalid`, `login_locked`.
- `Actor(type: str, id: int|None, name: str)`, plus `SYSTEM = Actor('system', None, 'system')`.
- Kids:
  - `create_kid(name, pin, mode, days: dict, color, actor) -> int`
  - `update_kid(kid_id, *, name=None, color=None, mode=None, days=None, actor)`
  - `set_pin(kid_id, pin, actor)` (PIN is 4–8 digits)
  - `delete_kid(kid_id, actor)` (soft delete, and ends a running session)
  - `list_kids() -> list[dict]`, `get_kid(id)`
  - `set_override(kid_id, date_str, minutes|None, actor)`
  - `list_overrides(kid_id) -> list[dict]` (future and today only)
- `verify_kid_pin(kid_id, pin) -> None`. Raises `pin_locked` or `bad_pin`, and handles the lockout counter.
- Time: `used_seconds(kid_id, date_str)`, `remaining_seconds(kid_id) -> int`, `kid_status(kid_id) -> dict` with `remaining_s, base_min, bonus_min, used_s, session` (dict or None).
- Devices:
  - `create_device(name, macs: list[str], actor) -> int`
  - `update_device(id, name, macs, actor)` (removed MACs are marked `released=1`)
  - `delete_device(id, actor)` (soft delete, all MACs released, sessions and unlocks ended)
  - `list_devices() -> list[dict]` (each with `state` in `blocked|session|unlocked`, `session`, `unlock`)
- Sessions:
  - `start_session(kid_id, device_id, pin) -> int`. Rules 5.3.1, the device must not be admin-unlocked, and no bedtime.
  - `stop_session(session_id, *, pin=None, actor)`. A kid stop needs the PIN, an admin stop doesn't.
- Unlocks:
  - `unlock(device_id, actor, minutes: int|None)`. Ends a running session with `admin_unlock`. If an unlock is already active, it is replaced and the new end time applies.
  - `lock(device_id, actor)`. Ends the unlock and the session with `admin_lock`.
- `add_bonus(kid_id, minutes, note, actor) -> int`. Clamped so remaining stays ≥ 0. The stored amount is the clamped one, and it is re-planned.
- `replan_running(kid_id)`. Recomputes the running session's `planned_end`, and ends it now (`time_up`) if remaining is ≤ 0.
- `tick() -> bool`. Closes expired sessions and unlocks at their planned end time, with their planned reason. Purges audit entries older than 365 days. Returns True if anything changed.
- Desired state: `controlled_macs() -> dict[str, bool]` (mac → should_block, active MACs only), `released_macs() -> list[dict]`, `mark_preexisting(mac_id, bool)`, `finalize_release(mac_id)`.
- Bedtime: `get_bedtimes() -> list[Bedtime]`, `set_bedtime(weekday, enabled, start, end, actor)`.
- Admins:
  - `create_admin(username, password, actor) -> int` (password ≥ 8 chars)
  - `authenticate(username, password) -> dict`. Raises `login_locked` or `bad_pin` (reused as bad credentials).
  - `change_password(admin_id, new, actor)`, which bumps `session_version`
  - `delete_admin(admin_id, actor)`. Raises `last_admin`, and bumps `session_version`.
  - `list_admins()`, `get_admin(id)`
- `audit.log(db, clock, actor, action, device_id=None, **details)`, `audit.query(db, *, actor_type=None, actor_id=None, start=None, end=None, limit=200)`.
- `audit.stats(db, start_ts, end_ts, now) -> dict` returns `kids: [{id,name,used_s,bonus_min,per_day:{date:used_s}}]` and `admins: [{id,name,unlocked_s,bonus_given_min}]`. Overlap with the range is clipped. Running items count up to `now`.

- [ ] Tests (fake clock, in-memory DB):
  - start, then stop, keeps the unused time
  - start refused for no time, device busy, kid busy, bad PIN ×5 then locked, bedtime, and device unlocked
  - the session ends at the planned time on `tick`
  - a bonus mid-session extends `planned_end`, and a negative bonus beyond remaining clamps and ends the session
  - unlock ends the running session and keeps the kid's time
  - lock clears the unlock
  - unlock without minutes ends at midnight with reason `midnight`
  - restart recovery: advance the clock 5 h past `planned_end`, `tick`, and `ended_at == planned_end`
  - two `unlock` calls leave one active unlock
  - a deleted kid still appears in stats by name
  - the last admin can't be deleted
  - stats for a week: per-kid used time, per-admin unlocked time, bonus given
  - a schedule change re-plans the running session
- [ ] Implement, test, commit.

### Task 4: Router layer: protocol, fake, TP-Link adapter, sync

**Files:** `screentime/router/{__init__,base,fake,tplink,sync}.py`, `tests/test_router_sync.py`, `tests/test_fake_router.py`

**Produces:**
- `RouterError(Exception)`, `AccessControl(enabled: bool, mode: str)`, `ClientInfo(mac, ip, hostname)`.
- `RouterClient` protocol. Each method is one logged-in "visit", via `with router.connect() as conn:`. `conn` has `access_control()`, `blocked_macs() -> set[str]`, `block(mac, name)`, `unblock(mac)`, `enable_blacklist()` and `clients() -> list[ClientInfo]`.
- `FakeRouter(state_path: Path|None=None)` with `.enabled`, `.mode`, `.blacklist: dict[mac,name]`, `.clients_list`, `.fail: bool` (raises `RouterError` on connect), `.logins: int`. It persists to JSON when `state_path` is given. It is seeded with 3 sample clients (Living room TV, Tablet, Laptop).
- `TplinkC80Client(host, username, password, use_https, verify_ssl)`. It wraps `TplinkC80Router`: `authorize()`/`logout()` in `connect()`, `get_access_control()`, `get_blocked_devices()`, `block_device`, `unblock_device`, `set_access_control(enable=True, mode='blacklist')`, and `get_status().devices`. Library exceptions are mapped to `RouterError`, with the password scrubbed.
- `make_router(settings) -> RouterClient`.
- `RouterSync(service: ScreenTime, router: RouterClient, clock, db, interval=60)`:
  - `reconcile() -> Health`
  - `trigger()` (wakes the thread)
  - `start()`, `stop()`
  - `pause(minutes=15, actor)`, `resume(actor)`, `paused_until() -> int|None`
  - `force_enable(actor)`
  - `health: Health(ok: bool, alert: str|None, message: str, last_ok_at: int|None, last_attempt_at: int|None)`. `alert` is one of `unreachable`, `whitelist`, `others_blocked`, `paused`.
  - `clients: list[ClientInfo]` (cached from the last reconcile)
- Reconcile algorithm, in one connection:
  1. Call `service.tick()`. If paused, set the alert to `paused` and return.
  2. Read `ac` and `blocked`. Fill in `preexisting_block` where it is NULL.
  3. Handle released MACs: unblock if `preexisting_block` is 0 and the MAC is in `blocked`, then `finalize_release`.
  4. If `ac.mode == 'whitelist'`, set the alert to `whitelist` and return. Make no block changes.
  5. For each controlled MAC, block or unblock to match.
  6. If `not ac.enabled`: work out `others = blocked − controlled`. If there are others and `force_enable` isn't set, set the alert to `others_blocked` (with the list) and return. Otherwise call `enable_blacklist()`.
  7. Fetch the client list.
  8. Set health to ok.
- On `RouterError`, the alert is `unreachable`. The thread waits `interval`, or 5/15/60 s after a failure, or until `trigger()`.

- [ ] Tests:
  - an idle device is blocked, a session unblocks it, a stop blocks it again
  - a manual blacklist entry for another MAC survives
  - whitelist mode gets the alert and the blacklist is unchanged
  - when disabled with others present, it isn't enabled until `force_enable`
  - a preexisting entry survives device deletion, and an app-added one is removed
  - a 2-MAC device is blocked on both
  - while paused, `router.logins` doesn't change
  - when `fail=True` the alert is `unreachable`, and after recovery it is ok and the state is fixed
  - the TP-Link adapter maps library calls (with a mocked `TplinkC80Router`)
- [ ] Implement, test, commit.

### Task 5: Web: kids' screen

**Files:** `screentime/web/{__init__,app,deps,kids}.py`, `templates/{base,kids_index,kid}.html`, `static/{style.css,app.js}`, `tests/test_web_kids.py`

**Produces:**
- `create_app(settings, *, clock=None, router=None, start_sync=True) -> FastAPI`. It puts `app.state.service`, `app.state.sync` and `app.state.settings` on the app.
- Routes:
  - `GET /` (kid tiles)
  - `GET /kid/{id}` (status, device picker, PIN pad, Start/Stop)
  - `POST /kid/{id}/start` (`device_id`, `pin`, `csrf`)
  - `POST /kid/{id}/stop` (`pin`, `csrf`)
  - `GET /api/kid/{id}/status` (JSON with `remaining_s`, `session: {device, ends_at}|null`, `now`)
  - `GET /healthz`
- CSRF uses a token in the Starlette session, checked on every POST.
- The messages for each `RuleError` code are fixed in `kids.py` (for example `device_busy` → "{device} is in use by {kid} until {HH:MM}").

- [ ] Tests (TestClient, fake clock and router, sync not started): the index lists kids. A POST without CSRF gets 400. Start with the correct PIN redirects and the status shows the session. A wrong PIN shows the message. The status JSON counts down after `clock.advance`. Bedtime is shown. Pages don't contain any `/admin` action forms.
- [ ] Implement, test, commit.

### Task 6: Web: admin area and CLI

**Files:** `screentime/web/admin.py`, `templates/admin_*.html`, `screentime/cli.py`, `tests/test_web_admin.py`, `tests/test_cli.py`

**Routes** (everything except login needs an admin whose session holds `admin_id` and a matching `session_version`):
- `GET/POST /admin/login`, `POST /admin/logout`
- `GET /admin`: the Now page (devices with Lock / Unlock / Unlock N / End session, kids with +15/+30/+60/custom bonus, health banner, pause/resume sync, "Turn on anyway"). When `router_mode == 'fake'`, a fake-router panel shows the blacklist.
- `POST /admin/device/{id}/lock|unlock|end`, `POST /admin/kid/{id}/bonus`
- `GET/POST /admin/kids`, `/admin/kids/new`, `/admin/kids/{id}` (edit name, color, PIN, schedule mode with JS show/hide of fields, overrides list plus add/remove, delete)
- `GET/POST /admin/devices`, `/admin/devices/new`, `/admin/devices/{id}`. The MACs field takes one per line. Clients from `sync.clients` are offered as checkboxes.
- `GET/POST /admin/bedtime` (7 rows)
- `GET /admin/history` (stats for `period=today|week|month|custom&start=&end=`, plus the log filtered by `actor=kid:ID|admin:ID|system`)
- `GET/POST /admin/admins` (add, reset password, delete), `GET/POST /admin/account` (change own password)
- `POST /admin/sync/pause|resume|force-enable`
- The session cookie has `max_age=30*24*3600`, `same_site='strict'` and `https_only=False`.
- CLI: `screentime create-admin USERNAME [--password-stdin]` and `screentime reset-password USERNAME`, using `getpass` when the password isn't given on stdin. Exits 1 if the user exists or is missing.

- [ ] Tests:
  - unauthenticated `/admin` redirects to login
  - login works, and 5 failures lock the account
  - unlock and lock change the device state
  - a bonus button changes remaining time
  - creating a kid in `weekday_weekend` mode stores the 7 days
  - adding an admin, then deleting yourself as the last admin, is refused
  - after `change_password`, the old cookie is rejected
  - the history page shows the stats numbers
  - the CLI creates an admin
- [ ] Implement, test, commit.

### Task 7: Packaging, Docker, OMV8 docs

**Files:** `Dockerfile`, `docker-compose.yml`, `.env.example`, `README.md`, `docs/install-omv8.md`, `screentime/__main__.py`

- The Dockerfile uses `python:3.12-slim`, installs with `uv`, runs as a non-root user (uid 1000 by default, configurable), `EXPOSE 8080`, has a `HEALTHCHECK` on `/healthz`, and its CMD is `uvicorn screentime.web.app:build --factory --host 0.0.0.0 --port 8080`.
- Compose: the service `screentime`, `env_file: .env`, volume `${DATA_DIR:-./data}:/data`, `restart: unless-stopped`, ports `8080:8080`.
- The OMV8 doc covers:
  - installing omv-extras and the compose plugin
  - picking a shared folder for appdata
  - the compose file in the OMV UI
  - the `.env`
  - `create-admin` via `docker compose exec`
  - giving the server a fixed IP address on the router
  - adding the TV's MACs
  - switching to `ROUTER_MODE=tplink` later, and enabling HTTPS local management
  - backups (copy the SQLite file), updates and troubleshooting
- The README covers what it is, a screenshot list, a dev quickstart (`uv run screentime dev` or uvicorn), tests, and a link to the design.

- [ ] Verify: `uv run pytest` is green, then `uv run uvicorn ... --factory` and `curl /healthz` returns `{"ok":true}`. Docker isn't available on the build machine, so the Dockerfile is reviewed by reading it.
- [ ] Commit.

### Task 8: End-to-end check in the browser

- [ ] Start the dev server with the fake router and seed data (`screentime seed-demo`, dev only). Click through the kid start/stop, admin login, unlock/lock, bonus, kid edit, history, and pause sync. Fix any problems found and commit them.
