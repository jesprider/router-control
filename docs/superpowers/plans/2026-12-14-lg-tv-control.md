# LG TV control Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Warn on an LG webOS TV before a session or unlock ends, and switch the TV off when its device locks, before the router block.

**Architecture:** A new `screentime/tv/` package: a small `TvClient` interface (aiowebostv adapter and a fake), a SQLite-backed store for per-device TV settings, pure functions that decide warnings and lock messages, and a `TvWorker` background thread. Lock detection is derived from the database (latest closed window vs. a stored `handled_end_at`), so the router sync can compute the same per-device hold without talking to the worker.

**Tech Stack:** Python 3.12, FastAPI + Jinja, SQLite, threads, `aiowebostv==2.0.3` (asyncio, run with `asyncio.run` inside the worker's threads), pytest with `FakeClock`.

**Spec:** `docs/superpowers/specs/2026-12-14-lg-tv-control-design.md`

## Global Constraints

- Warning thresholds before a known end: 300, 60, 30, 10 seconds. A warning more than 15 s late is skipped.
- Warning texts: `<kid>: 5 minutes left` (session) / `5 minutes left` (unlock); `1 minute left`; `30 seconds left`; `10 seconds left`.
- At-lock texts: time ran out → `Time's up, <kid>`; bedtime → `Bedtime, <kid>`; unlock timer or midnight → `Time's up`; parent Lock / End session / kid deleted → `Locked by a parent`; kid Stop → no text, switch off at once.
- Pause between the at-lock text and the switch-off: 5 s.
- Router hold for a TV that just locked: per device, at most 8 s after the lock.
- Restart rule: a lock older than 120 s is never acted on.
- Warnings re-arm only if the end moves at least 300 s later than when they were shown.
- Pair test pop-up: `Screen time is connected`. Test button pop-up: `Screen time test message`.
- The client key never appears in UI, logs, audit details or API responses.
- No TV command at start-up, on unlock, on router sync, or while a device stays locked.
- Tests never talk to a real TV.

## Review Focus

1. **A TV that's off at lock** (connect fails): the router must still block within 8 s, and the Now page shows "didn't respond", not an error. → Task 4 `test_unreachable_tv_records_and_releases_hold`.
2. **A kid stops and another kid starts on the same TV within seconds:** no switch-off for the second kid's session after it started. → Task 4 `test_no_off_when_device_reopened_before_step`.
3. **The TV forgets the pairing** (key rejected): status becomes key_rejected, key is cleared, no more commands, router unaffected. → Task 4 `test_rejected_key_clears_pairing`.
4. **Pairing a TV right after a lock** must not switch it off. → Task 4 `test_pairing_marks_existing_lock_handled`.
5. **A bonus given after the 5-minute warning** moves the end by ≥5 min: the warnings come again for the new end; a 2-minute bonus doesn't re-send the 5-minute one. → Task 3 `test_warnings_rearm_only_after_big_extension`.

---

### Task 1: TV client interface, fake TV, webOS adapter, dependency

**Files:**
- Create: `screentime/tv/__init__.py`, `screentime/tv/base.py`, `screentime/tv/fake.py`, `screentime/tv/webos.py`
- Modify: `pyproject.toml` (add `"aiowebostv==2.0.3"`), `uv.lock` (`uv lock`)
- Test: `tests/test_tv_client.py`

**Interfaces:**
- Produces (`tv/base.py`):
  - `class TvError(Exception)`; `class TvUnreachable(TvError)`; `class TvKeyRejected(TvError)`; `class TvPairRefused(TvError)`; `class TvPairTimeout(TvError)`. Messages never contain the key.
  - `class TvClient(Protocol)`:
    - `pair(self, host: str) -> str` — blocks until the prompt is answered (up to ~130 s), returns the client key.
    - `show(self, host: str, key: str, text: str) -> None`
    - `switch_off(self, host: str, key: str, text: str | None, pause: float) -> None` — one connection: show `text` if given, wait `pause` seconds, power off.
- Produces (`tv/fake.py`): `class FakeTv` implementing `TvClient`, recording `calls: list[tuple]` (`("show", host, text)`, `("off", host, text)`, `("pair", host)`); attributes `reachable: bool = True`, `pair_result: str | Exception = "fake-key"`, `rejected_keys: set[str]`; `switch_off` does not actually sleep.
- Produces (`tv/__init__.py`): `make_tv_client(settings) -> TvClient` — `FakeTv()` when `settings.tv_mode == "fake"`, else `WebOsTvClient()`.

- [ ] **Step 1: Write failing tests**
  - `test_fake_tv_records_calls`: `show` and `switch_off` append to `calls`; `reachable=False` raises `TvUnreachable`; a key in `rejected_keys` raises `TvKeyRejected`; `pair` returns `pair_result` or raises it.
  - `test_webos_switch_off_sends_message_then_powers_off`: patch `screentime.tv.webos.WebOsClient` with a mock whose async methods are `AsyncMock`; patch `asyncio.sleep`; call `WebOsTvClient().switch_off("10.0.0.5", "k", "Time's up", 5)`; assert constructor got `("10.0.0.5", client_key="k")`, `send_message("Time's up")` before `power_off()`, sleep awaited with 5, `disconnect()` always called.
  - `test_webos_maps_errors`: `connect` raising `WebOsTvConnectionError` → `TvUnreachable`; `WebOsTvPairError` while a key was given → `TvKeyRejected`; in `pair`, `WebOsTvPairError` → `TvPairRefused`, `TimeoutError` → `TvPairTimeout`; `str(exc)` never contains the key.
  - `test_webos_pair_returns_key`: mock sets `client_key = "new-key"` after `connect()`; `pair` returns `"new-key"` and sends `Screen time is connected`.
- [ ] **Step 2:** `uv run pytest tests/test_tv_client.py` → FAIL (module missing).
- [ ] **Step 3:** Add the dependency (`uv add aiowebostv==2.0.3`), implement `base.py`, `fake.py`, `webos.py`. `WebOsTvClient` wraps each call in `asyncio.run(...)`, builds `WebOsClient(host, client_key=key)`, `connect()`, does the work, and `disconnect()` in `finally`. `pair` uses no key.
- [ ] **Step 4:** `uv run pytest tests/test_tv_client.py` → PASS.
- [ ] **Step 5:** Commit `Add TV client interface, fake TV and LG webOS adapter`.

### Task 2: TV settings storage

**Files:**
- Modify: `screentime/db.py` (migration 2, `SCHEMA_VERSION = 2`)
- Create: `screentime/tv/store.py`
- Test: `tests/test_tv_store.py`

**Interfaces:**
- Migration 2:
  ```sql
  CREATE TABLE tvs (
      device_id INTEGER PRIMARY KEY REFERENCES devices(id),
      kind TEXT NOT NULL,              -- 'lgwebos'
      host_manual TEXT,
      host_seen TEXT,
      client_key TEXT,
      status TEXT NOT NULL DEFAULT 'unpaired',  -- unpaired|pairing|paired|refused|unreachable|no_answer|key_rejected
      handled_end_at INTEGER,
      last_off_at INTEGER,
      last_off_result TEXT             -- ok|unreachable
  );
  ```
- Produces (`tv/store.py`), all taking `db: Database` first:
  - `@dataclass(frozen=True) class TvConfig: device_id: int; kind: str; host_manual: str | None; host_seen: str | None; client_key: str | None; status: str; handled_end_at: int | None; last_off_at: int | None; last_off_result: str | None` with property `host -> str | None` (manual wins) and `paired -> bool` (`status == "paired" and client_key`). `__repr__` omits the key.
  - `get(db, device_id) -> TvConfig | None`; `all_tvs(db) -> list[TvConfig]` (only devices not deleted).
  - `configure(db, device_id, kind: str | None, host_manual: str | None) -> None` — `kind=None` deletes the row (forgets the key); a changed kind or manual host keeps the key.
  - `record_seen_hosts(db, clients: list[ClientInfo]) -> None` — for each TV, set `host_seen` to the IP of a client whose MAC is one of the device's active MACs; never clears it.
  - `set_status(db, device_id, status, key: str | None = ...)` — `key` given sets/clears it.
  - `mark_handled(db, device_id, end_at: int)`; `record_off(db, device_id, at: int, result: str)`.

- [ ] **Step 1: Write failing tests:** `test_configure_and_get`, `test_kind_none_forgets_key`, `test_manual_host_wins_over_seen`, `test_record_seen_hosts_matches_device_macs` (uses `FakeRouter` sample clients; a non-TV device's MAC is ignored), `test_repr_hides_key`, `test_migration_from_v1` (create a v1 database file, open it with the new code, `tvs` exists and old rows remain).
- [ ] **Step 2:** run → FAIL.
- [ ] **Step 3:** Implement the migration and store.
- [ ] **Step 4:** `uv run pytest` (whole suite: the migration must not break existing tests) → PASS.
- [ ] **Step 5:** Commit `Store per-device TV settings`.

### Task 3: Deciding warnings and lock messages (pure)

**Files:**
- Create: `screentime/tv/plan.py`
- Modify: `screentime/service.py` (two read methods)
- Test: `tests/test_tv_plan.py`

**Interfaces:**
- Consumes: service internals.
- Produces (`service.py`):
  - `open_window(self, device_id: int) -> Window | None` — runs `_expire()`; the open session or unlock.
  - `last_closed_window(self, device_id: int) -> ClosedWindow | None` — the session or unlock with the latest `ended_at`.
- Produces (`tv/plan.py`):
  - `@dataclass(frozen=True) class Window: kind: str ('session'|'unlock'); id: int; kid: str | None; ends_at: int`
  - `@dataclass(frozen=True) class ClosedWindow: kind: str; id: int; kid: str | None; ended_at: int; reason: str`
  - `WARNINGS = (300, 60, 30, 10)`, `LATE_LIMIT = 15`, `REARM_AFTER = 300`, `OFF_PAUSE = 5`, `HOLD_SECONDS = 8`, `RESTART_WINDOW = 120`
  - `warning_text(window: Window, seconds: int) -> str`
  - `class WarningTracker`: `due(self, window: Window, now: int) -> list[str]` — texts to send now, each threshold at most once per window, skipping any more than `LATE_LIMIT` late, re-arming when `ends_at` moved ≥ `REARM_AFTER` later than when last shown; `next_moment(self, window, now) -> int | None`.
  - `lock_action(closed: ClosedWindow) -> tuple[bool, str | None, float]` — `(act, text, pause)`; mapping (session reasons): `time_up`/`midnight` → `Time's up, <kid>`; `bedtime` → `Bedtime, <kid>`; `admin_end`/`admin_lock` → `Locked by a parent`; `stopped` → `(True, None, 0)`; `device_removed`/`admin_unlock` → `(False, None, 0)`. Unlock reasons: `timer`/`midnight` → `Time's up`; `admin_lock` → `Locked by a parent`; `replaced`/`device_removed` → no act. Unknown reason → `Locked by a parent`.
  - `pending_lock(tv: TvConfig, blocked: bool, closed: ClosedWindow | None, now: int) -> ClosedWindow | None` — the lock to act on: `tv.paired`, `blocked`, `closed` exists, `closed.ended_at > (tv.handled_end_at or 0)`, `now - closed.ended_at <= RESTART_WINDOW`, and `lock_action(closed)[0]`.
  - `hold_until(tv, blocked, closed, now) -> int | None` — `closed.ended_at + HOLD_SECONDS` when `pending_lock(...)` and `now < that`, else None.

- [ ] **Step 1: Write failing tests:**
  - `test_warning_texts`: session 300 → `"Kid 1: 5 minutes left"` for kid `Kid 1`; unlock 300 → `"5 minutes left"`; 60/30/10 as in Global Constraints.
  - `test_warnings_fire_once_each_in_order`: step a fake clock across a 6-minute window; collected texts are exactly the four, in order, once.
  - `test_warning_skipped_when_late`: first `due` call at 40 s before end returns only the 30 s one once reached; the 60 s and 300 s ones never come.
  - `test_warnings_rearm_only_after_big_extension` (Review Focus 5).
  - `test_lock_action_mapping`: every reason in the table above.
  - `test_pending_lock_rules`: unpaired → None; not blocked → None; already handled → None; 121 s old → None; `admin_unlock` → None; otherwise the window.
  - `test_hold_until_bounded`: `ended_at + 8` while pending, None after.
  - `test_service_windows` (uses `svc`): `open_window` for a running session and an unlock; `last_closed_window` returns the latest with its reason after `stop_session` and after `lock`.
- [ ] **Step 2:** run → FAIL.
- [ ] **Step 3:** Implement `plan.py` and the two service methods.
- [ ] **Step 4:** `uv run pytest tests/test_tv_plan.py` → PASS.
- [ ] **Step 5:** Commit `Decide TV warnings and lock actions`.

### Task 4: TV worker

**Files:**
- Create: `screentime/tv/worker.py`
- Test: `tests/test_tv_worker.py`

**Interfaces:**
- Consumes: Tasks 1–3.
- Produces: `class TvWorker(service: ScreenTime, db: Database, clock: Clock, client: TvClient, on_handled: Callable[[], None] = lambda: None)`:
  - `step(self) -> int` — one pass; returns seconds until the next wake (≤ 60, ≥ 1).
  - `held_macs(self) -> dict[str, int]` — MAC → hold-until for every device with `hold_until(...)` not None. Pure DB read; safe from the sync thread.
  - `start_pairing(self, device_id: int, actor: Actor) -> None` — sets status `pairing` and runs the pairing in a daemon thread; raises `RuleError("invalid", ...)` when the TV has no address.
  - `test_message(self, device_id: int) -> str` — sends `Screen time test message`; returns `"ok"`, `"unreachable"` or `"key_rejected"`.
  - `unpair(self, device_id: int, actor: Actor) -> None`
  - `trigger()`, `start()`, `stop()` — same thread pattern as `RouterSync`.
- Behaviour of `step()`, per TV in `store.all_tvs` that is paired and has a host:
  1. If `pending_lock(...)` → `client.switch_off(host, key, text, pause)`; then `mark_handled(ended_at)`, `record_off(now, "ok"|"unreachable")`, audit `tv_off` (system, device, `result`, `reason`), call `on_handled()`.
  2. Else if a window is open → send `WarningTracker.due(...)` texts with `show`; failures logged at debug.
  3. `TvKeyRejected` anywhere → `set_status(..., "key_rejected", key=None)`.
- Pairing thread: `pair(host)` → `set_status("paired", key)`, `mark_handled(now)` (Review Focus 4), audit `tv_pair` (no key in details). `TvPairRefused` → `refused`, `TvPairTimeout` → `no_answer`, `TvUnreachable`/other `TvError` → `unreachable`.

- [ ] **Step 1: Write failing tests** (with `svc`, `clock`, `FakeTv`, a paired TV via `store.configure` + `set_status`):
  - `test_session_time_up_warns_then_switches_off`: session with 6 min left; step the clock and call `step()` at each returned wait; `FakeTv.calls` shows the four warnings then `("off", host, "Time's up, Kid 1")`; audit has `tv_off` with `result="ok"`.
  - `test_kid_stop_switches_off_without_text`: `("off", host, None)`.
  - `test_parent_lock_message`: `Locked by a parent`.
  - `test_unlock_over_session_sends_nothing`.
  - `test_no_command_on_first_step_for_old_lock`: lock 3 min before the worker's first step → no calls.
  - `test_restart_within_window_acts_once`: lock 60 s ago, new worker → one `off`; a second `step()` → none.
  - `test_no_off_when_device_reopened_before_step` (Review Focus 2).
  - `test_unreachable_tv_records_and_releases_hold` (Review Focus 1): `reachable=False`; `held_macs()` has the MAC before `step()`, empty after; `last_off_result == "unreachable"`; no exception.
  - `test_rejected_key_clears_pairing` (Review Focus 3).
  - `test_pairing_marks_existing_lock_handled` (Review Focus 4): run the pairing thread body synchronously.
  - `test_pairing_errors_map_to_status`: refused / no_answer / unreachable.
  - `test_unpaired_or_none_kind_is_ignored`.
  - `test_key_never_logged`: after pairing and an `off`, no audit row's details and no captured log record contains the key.
- [ ] **Step 2:** run → FAIL.
- [ ] **Step 3:** Implement `worker.py`. The worker sleeps on an `Event` for `step()`'s result; `trigger()` sets it.
- [ ] **Step 4:** `uv run pytest tests/test_tv_worker.py` → PASS.
- [ ] **Step 5:** Commit `Add TV worker: warnings, switch-off at lock, pairing`.

### Task 5: Router hold, address discovery and app wiring

**Files:**
- Modify: `screentime/router/sync.py`, `screentime/web/app.py`, `screentime/config.py`, `tests/web_helpers.py`
- Test: `tests/test_router.py` (new tests), `tests/test_foundation.py` (config)

**Interfaces:**
- `RouterSync.__init__(..., held_macs: Callable[[], dict[str, int]] = dict, on_clients: Callable[[list[ClientInfo]], None] = lambda c: None)`.
  - In `_reconcile_once`, a MAC in `held_macs()` that should be blocked is left as it is (not blocked now); `on_clients(self.clients)` after reading clients.
  - `next_wait()` also wakes at `min(hold_until) - now + 1`.
- `Settings.tv_mode: str = "webos"` from `TV_MODE` (`webos` | `fake`, else `ValueError`).
- `create_app(..., tv_client: TvClient | None = None)`: builds `TvWorker`; `service.on_change` calls both `tv.trigger()` and `sync.trigger()`; `TvWorker(on_handled=sync.trigger)`; `RouterSync(held_macs=tv.held_macs, on_clients=lambda c: store.record_seen_hosts(db, c))`; starts/stops the worker with `start_sync`; `app.state.tv = tv`. `make_client` in `tests/web_helpers.py` passes a `FakeTv`.

- [ ] **Step 1: Write failing tests:**
  - `test_held_mac_is_not_blocked_until_hold_ends`: `held_macs` returns `{TV: now + 8}`; after Lock, `reconcile()` leaves TV unblocked; `next_wait() <= 9`; with an empty hold the next `reconcile()` blocks it.
  - `test_hold_never_unblocks`: a held MAC that's already blocked stays blocked.
  - `test_on_clients_called_with_router_clients`.
  - `test_tv_mode_setting`: default `webos`; `fake` accepted; `other` raises.
- [ ] **Step 2:** run → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** `uv run pytest` (whole suite) → PASS.
- [ ] **Step 5:** Commit `Hold the router block until the TV is switched off; wire the TV worker`.

### Task 6: Admin pages

**Files:**
- Modify: `screentime/web/admin.py`, `screentime/web/templates/admin_device_edit.html`, `screentime/web/templates/admin_now.html`, `screentime/web/templates/admin_devices.html`
- Test: `tests/test_web_admin.py`

**Interfaces:**
- Device edit form gains `tv_kind` (`""` | `lgwebos`) and `tv_host` (optional manual address; validated with `ipaddress.ip_address`, error "Not an IP address"). Saved through `store.configure` in both create and edit routes.
- New routes (CSRF-checked, admin only), each redirecting to `/admin/devices/{id}`:
  - `POST /admin/devices/{id}/tv/pair` → `tv.start_pairing`
  - `POST /admin/devices/{id}/tv/test` → `tv.test_message`, flash `Sent. Check the TV.` / `TV not reachable — is it on, and is LG Connect Apps enabled?` / `The TV no longer accepts this app. Pair again.`
  - `POST /admin/devices/{id}/tv/unpair` → `tv.unpair`
- Edit page "TV control" section as in spec 5.2: kind, address (manual or "found through the router", or "not found yet"), status text per status, Pair / Test / Unpair buttons, a hint "Turn the TV on and enable Settings → Network → LG Connect Apps". While `status == "pairing"` the page has `<meta http-equiv="refresh" content="3">` and "Accept the prompt on the TV with the remote…".
- Status texts: `paired` "Paired"; `unpaired` "Not paired"; `refused` "Refused on the TV"; `unreachable` "TV not reachable — is it on, and is LG Connect Apps enabled?"; `no_answer` "No answer on the TV"; `key_rejected` "Not paired — pair again".
- Now page, under a device with a TV row: `TV switched off <hh:mm>` or `TV didn't respond at <hh:mm> (it may have been off)` from `last_off_*`; `Not paired — pair again` when `key_rejected`.
- `ACTION_LABELS`: `tv_pair` "Paired TV", `tv_unpair` "Unpaired TV", `tv_off` "TV switched off".

- [ ] **Step 1: Write failing tests:** `test_device_tv_settings_saved`, `test_device_tv_bad_host_rejected`, `test_pair_flow_shows_pairing_then_paired` (FakeTv; call the worker's pairing synchronously or wait for the thread), `test_test_button_flash_messages` (ok / unreachable), `test_unpair`, `test_now_page_shows_tv_off_line`, `test_key_not_in_any_page` (GET edit, devices, now, history; key string absent).
- [ ] **Step 2:** run → FAIL.
- [ ] **Step 3:** Implement routes and templates in the existing style.
- [ ] **Step 4:** `uv run pytest` → PASS; run the app locally with `TV_MODE=fake` and check the pages in the browser.
- [ ] **Step 5:** Commit `Admin: TV control on the device page, status on the Now page`.

### Task 7: Docs

**Files:**
- Modify: `README.md`, `docs/install.md`, `.env.example`

- [ ] **Step 1:** README: replace "Planned fix" with a short "Switching the TV off" section (what happens, warnings, needs LG webOS + pairing, router stays the safety net); keep the limitation accurate for TVs without TV control. Mention `screentime/tv/` in Layout and `TV_MODE` in Development.
- [ ] **Step 2:** install guide: "LG TV" section — enable LG Connect Apps, give the TV a fixed address in the router (DHCP reservation) recommended, pair from the device page, what "not reachable" means.
- [ ] **Step 3:** `.env.example`: `TV_MODE` (commented, default `webos`, `fake` for trying the app).
- [ ] **Step 4:** Commit `Docs: TV control`.

### After the tasks: real-TV check (with the owner)

Run spec section 7 on the real TV, note the results in the PR, and adjust pause/hold values or drop/add the final 5-4-3-2-1 only on what's observed.
