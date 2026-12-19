# TV switched off ends the session: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When a paired LG TV is switched off while a session or unlock is running, end it at the moment the TV went off and lock the device.

**Architecture:** A `TvWatcher` keeps one connection per open, paired TV, in its own thread, started by the existing `TvWorker`. Pure rules in `tv/watch.py` turn what it sees (on / off / lost) into "carry on" or "end now". Ending goes through a new `ScreenTime` method with two end reasons, which the existing at-lock rules use to decide whether a switch-off is still needed.

**Tech Stack:** Python 3.12, SQLite, threads, `aiowebostv==2.0.3`, pytest with `FakeClock`.

**Spec:** `docs/superpowers/specs/2026-12-19-tv-off-ends-session-design.md`

## Global Constraints

- Waits: 60 s if the TV reported it's off, 180 s if the connection was lost.
- Nothing ends unless the TV was seen on during this window.
- End time: the last moment the TV was known to be on, accurate to about 15 s, never before the window's start.
- Retries while the TV can't be reached: at most about 15 s apart.
- Reported off: no TV command and no router hold. Lost: one switch-off without text, router held for at most 12 s from when the app ended the window.
- History label for both reasons: `TV switched off`.
- Watching never shows a message, and a failed watch never unpairs the TV except on a refused key (as today).
- The client key never appears in UI, logs, audit details or API responses.
- Tests never talk to a real TV. No new dependencies.

## Review Focus

1. **The connection drops and the library reports "off" by itself** (`aiowebostv` clears its state and calls the callbacks on every disconnect): must count as lost, not reported. → Task 3 `test_watch_ignores_off_from_a_closing_connection`.
2. **A TV that forgot the app shows a pairing prompt on every attempt:** give up after 3 for that window. → Task 4 `test_gives_up_when_tv_never_answers`.
3. **A lost TV's end time is over 2 minutes old:** the switch-off and the hold must still happen. → Task 1 `test_lost_tv_is_still_acted_on_after_backdating`.
4. **Time runs out during the wait:** it ends once, as `time_up`. → Task 4 `test_planned_end_during_wait_wins`.
5. **The TV is unpaired or its address changes while it's watched:** the old connection stops and can't end anything. → Task 4 `test_observe_stops_when_tv_settings_change`.

---

### Task 1: End reasons, storage and at-lock rules

**Files:**
- Modify: `screentime/db.py`, `screentime/service.py`, `screentime/tv/plan.py`, `screentime/tv/store.py`, `screentime/tv/worker.py`, `screentime/web/admin.py` (`END_REASONS`)
- Test: `tests/test_foundation.py`, `tests/test_service.py`, `tests/test_tv_plan.py`, `tests/test_tv_store.py`, `tests/test_tv_worker.py`, `tests/test_web_admin.py`

**Interfaces:**
- Produces:
  - Schema 3: `sessions.closed_at INTEGER`, `unlocks.closed_at INTEGER` (when the app ended it, set only if that differs from `ended_at`); `tvs.watch_kind TEXT`, `tvs.watch_id INTEGER`, `tvs.watch_last_on_at INTEGER`. All nullable.
  - `ScreenTime.end_tv_off(self, window: Window, at: int, lost: bool) -> bool`: end reason `tv_lost` if `lost`, else `tv_off`.
  - `ClosedWindow.closed_at: int | None = None` and property `ClosedWindow.locked_at -> int` (`closed_at` or else `ended_at`).
  - `TvConfig.watch_kind`, `.watch_id`, `.watch_last_on_at`; `store.save_watch(db, device_id: int, kind: str, window_id: int, last_on_at: int) -> None`.

- [ ] **Step 1: Write the failing tests**

In `test_foundation.py` change the expected schema version to 3. In `test_service.py`:

```python
def test_end_tv_off_charges_only_until_off(svc, clock, kid1, tv):
    svc.start_session(kid1, tv, "1111")
    w = svc.open_window(tv)
    clock.advance(660)
    assert svc.end_tv_off(w, clock.now() - 60, lost=False) is True
    assert svc.used_seconds(kid1, svc.today()) == 600
    assert svc.remaining_seconds(kid1) == 3000
    closed = svc.last_closed_window(tv)
    assert (closed.reason, closed.ended_at, closed.locked_at) == ("tv_off", clock.now() - 60, clock.now())

def test_end_tv_off_ends_unlock(svc, clock, admin, tv):
    svc.unlock(tv, admin, None)
    w = svc.open_window(tv)
    clock.advance(300)
    assert svc.end_tv_off(w, clock.now() - 180, lost=True) is True
    assert svc.open_window(tv) is None
    assert svc.last_closed_window(tv).reason == "tv_lost"

def test_end_tv_off_leaves_a_replaced_window_alone(svc, clock, kid1, admin, tv):
    svc.start_session(kid1, tv, "1111")
    old = svc.open_window(tv)
    svc.unlock(tv, admin, None)
    assert svc.end_tv_off(old, clock.now(), lost=False) is False
    assert svc.open_window(tv).kind == "unlock"

def test_end_tv_off_never_before_start(svc, clock, kid1, tv):
    svc.start_session(kid1, tv, "1111")
    start = clock.now()
    clock.advance(60)
    svc.end_tv_off(svc.open_window(tv), start - 500, lost=False)
    assert svc.last_closed_window(tv).ended_at == start
```

Also `test_end_tv_off_calls_on_change_once`: set `svc.on_change` to a counter, assert 1 after a successful end and no change after a `False` one.

In `test_tv_plan.py`, with `ClosedWindow("session", 1, "Kid 1", ended_at, reason, closed_at)`:

```python
def test_tv_off_needs_no_action():
    assert lock_action(ClosedWindow("session", 1, "Kid 1", END, "tv_off", END + 60))[0] is False

def test_tv_lost_switches_off_without_text():
    assert lock_action(ClosedWindow("unlock", 1, None, END, "tv_lost", END + 180)) == (True, None, 0)
```

In `test_tv_worker.py`:

```python
def test_lost_tv_is_still_acted_on_after_backdating(svc, worker, fake_tv, admin, paired, clock):
    svc.unlock(paired, admin, None)
    w = svc.open_window(paired)
    clock.advance(400)
    svc.end_tv_off(w, clock.now() - 185, lost=True)
    assert worker.held_macs() == {MAC: clock.now() + 12}
    worker.step()
    worker.step()
    assert offs(fake_tv) == [("off", HOST, None)]
    assert worker.held_macs() == {}

def test_reported_off_sends_nothing_and_holds_nothing(svc, worker, fake_tv, admin, paired, clock):
    svc.unlock(paired, admin, None)
    w = svc.open_window(paired)
    clock.advance(400)
    svc.end_tv_off(w, clock.now() - 60, lost=False)
    assert worker.held_macs() == {}
    worker.step()
    assert fake_tv.calls == []
```

In `test_tv_store.py`: `test_save_watch` (round trip through `store.get`), and extend `test_migration_from_v1` to insert a session before migrating and assert its `closed_at` is `None` afterwards. In `test_web_admin.py`: `test_history_shows_tv_switched_off`, for both reasons, asserts `TV switched off` is in `/admin/history?period=today` and neither `tv_off` nor `tv_lost` is.

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest -q tests/test_foundation.py tests/test_service.py tests/test_tv_plan.py tests/test_tv_store.py tests/test_tv_worker.py tests/test_web_admin.py`
Expected: FAIL (schema version 2, missing `end_tv_off`)

- [ ] **Step 3: Implement**

- `db.py`: migration 3 with `ALTER TABLE ... ADD COLUMN`; `SCHEMA_VERSION = 3`.
- `end_tv_off`: call `_expire()` first, then in one transaction look up the row by `window.kind` and `window.id` with `ended_at IS NULL` (return `False` if there's none), clamp `at` to `started_at..now`, close it through `_close_session` / `_close_unlock` as `SYSTEM`, and set `closed_at` to now. Call `on_change` after the transaction.
- `last_closed_window`: read `closed_at` too. The order stays by `ended_at`.
- `plan.py`: in `lock_action`, `tv_off` joins the no-action reasons and `tv_lost` gives `(True, None, 0)`. `pending_lock` and `hold_until` use `closed.locked_at` wherever they use `closed.ended_at`.
- `worker.py` `_switch_off`: `mark_handled` with `lock.locked_at`.

- [ ] **Step 4: Run the full suite**

Run: `uv run pytest -q`
Expected: all pass

- [ ] **Step 5: Commit** with message `End a session or unlock when its TV went off`

---

### Task 2: Watch rules

**Files:**
- Create: `screentime/tv/watch.py`
- Test: `tests/test_tv_watch.py`

**Interfaces:**
- Consumes: `plan.Window`.
- Produces, all pure:
  - `REPORTED_WAIT = 60`, `LOST_WAIT = 180`
  - `Seen = Literal["on", "off", "lost"]`
  - frozen dataclass `Watch(kind: str, window_id: int, last_on_at: int | None = None, off: Literal["reported", "lost"] | None = None, off_since: int | None = None)`
  - `restored(kind: str, window_id: int, last_on_at: int, now: int) -> Watch`: `off="lost"`, `off_since=now`, so the wait starts at the restart.
  - `observe(w: Watch, seen: Seen, now: int) -> Watch`
  - `should_end(w: Watch, now: int) -> bool`

`observe` rules:

| Seen | Not seen on yet | On | Lost | Reported |
|---|---|---|---|---|
| `on` | on, `last_on_at=now` | `last_on_at=now` | on, `last_on_at=now`, off cleared | same as Lost |
| `off` | unchanged | reported, `last_on_at=now`, `off_since=now` | reported; `last_on_at` and `off_since` kept | unchanged |
| `lost` | unchanged | lost, `off_since=now`, `last_on_at` kept | unchanged | unchanged |

- [ ] **Step 1: Write the failing tests**

```python
W = Watch("session", 1)

def run(w, *events):
    for seen, now in events:
        w = observe(w, seen, now)
    return w

def test_never_on_never_ends():
    w = run(W, ("lost", 0), ("off", 10), ("lost", 1000))
    assert w == W and not should_end(w, 100_000)

def test_reported_off_ends_after_60s_at_the_report():
    w = run(W, ("on", 100), ("off", 103), ("lost", 110), ("lost", 160))
    assert w.last_on_at == 103
    assert not should_end(w, 162) and should_end(w, 163)

def test_lost_ends_after_180s_at_last_known_on():
    w = run(W, ("on", 100), ("lost", 112))
    assert w.last_on_at == 100
    assert not should_end(w, 291) and should_end(w, 292)

def test_back_on_within_the_wait_carries_on():
    for off in ("off", "lost"):
        w = run(W, ("on", 100), (off, 105), ("on", 150))
        assert w == Watch("session", 1, last_on_at=150) and not should_end(w, 10_000)

def test_lost_then_reported_off_keeps_the_first_moment():
    w = run(W, ("on", 100), ("lost", 110), ("off", 140))
    assert (w.last_on_at, w.off) == (100, "reported")
    assert not should_end(w, 169) and should_end(w, 170)

def test_restored_waits_from_the_restart():
    w = restored("unlock", 7, 100, 5000)
    assert not should_end(w, 5179) and should_end(w, 5180) and w.last_on_at == 100
    assert should_end(observe(w, "off", 5010), 5060)
    assert not should_end(observe(w, "on", 5010), 9000)
```

- [ ] **Step 2: Run** `uv run pytest -q tests/test_tv_watch.py`. Expected: FAIL, no module `screentime.tv.watch`
- [ ] **Step 3: Implement** the interface and table above
- [ ] **Step 4: Run** the same command. Expected: PASS
- [ ] **Step 5: Commit** with message `Decide when a switched-off TV ends the session`

---

### Task 3: Watching a TV through its client

**Files:**
- Modify: `screentime/tv/base.py`, `screentime/tv/fake.py`, `screentime/tv/webos.py`
- Test: `tests/test_tv_client.py`

**Interfaces:**
- Produces:
  - `class TvNoAnswer(TvUnreachable)`: a keyed call ran into `CONNECT_BUDGET`. `_run` raises it where it raises `TvUnreachable` for a `TimeoutError` today.
  - `TvClient.watch(self, host: str, key: str, seen: Callable[[bool], bool]) -> None`: connects once, then calls `seen(is_on)` right away, on every power change, and at least every `WATCH_BEAT = 5` s while connected. Returns when `seen` returns `False`. Raises `TvUnreachable` when it can't connect or the connection is lost, `TvKeyRejected` on a refused key.
  - `FakeTv.on: bool = True`, `FakeTv.beat: float = 1.0`. `FakeTv.watch` runs `_check`, then `seen(self.on)`, then waits `beat`, repeating. It doesn't add to `calls`. `FakeTv.switch_off` sets `on = False` when it switches off.

- [ ] **Step 1: Write the failing tests**

Extend `_mock_client` with `is_connected` (returns `True`), `tv_state.is_on = True`, and an async `register_state_update_callback` that stores the callback and calls it once, like the library does.

- `test_fake_watch_reports_state_until_told_to_stop`: states collected with `on` flipped to `False` in the first call are `[True, False]`; `calls == []`; `reachable = False` during the watch raises `TvUnreachable`; a rejected key raises `TvKeyRejected`.
- `test_watch_reports_first_state_and_changes`: the stored callback is fired with `is_on = False`; `seen` got `True` first and then `False`; returning `False` ends the call and `disconnect` is awaited once; `send_message` and `power_off` are never awaited.
- `test_watch_repeats_state_on_every_beat`: `WATCH_BEAT` patched to 0.01, no callbacks fired: `seen` is called at least 3 times with `True`.
- `test_watch_raises_when_connection_is_lost`: `is_connected` turns `False` after the first `seen`: raises `TvUnreachable`, and `seen` only ever got `True`.
- `test_watch_ignores_off_from_a_closing_connection`: `is_connected` turns `False`, then the callback fires with `is_on = False`: raises `TvUnreachable`, and `seen` never got `False`.
- `test_watch_delivers_off_reported_just_before_disconnect`: the callback fires with `is_on = False` while connected, then `is_connected` turns `False` before the loop wakes: `seen` gets `False` as its last value.
- `test_watch_gives_up_on_connect_budget`: a hanging `connect` with `CONNECT_BUDGET` patched to 0.05 raises `TvNoAnswer`.

- [ ] **Step 2: Run** `uv run pytest -q tests/test_tv_client.py`. Expected: FAIL, no `watch`
- [ ] **Step 3: Implement**

In `webos.py` the callback only queues `tv_state.is_on`, and only if `client.is_connected()` at that moment. The loop waits on the queue with a `WATCH_BEAT` timeout. It first delivers everything queued, then raises `TvUnreachable` if the client isn't connected, and on a timeout delivers the current `tv_state.is_on`. Connect through `_connect_paired`. The beat's timeout must be caught inside the loop, so `_run` doesn't turn it into `TvNoAnswer`.

- [ ] **Step 4: Run** the same command. Expected: PASS
- [ ] **Step 5: Commit** with message `Watch an LG TV's power state`

---

### Task 4: Watcher threads

**Files:**
- Create: `screentime/tv/watcher.py`
- Modify: `screentime/tv/worker.py`
- Test: `tests/test_tv_watcher.py`

**Interfaces:**
- Consumes: `end_tv_off`, `store.save_watch` (Task 1); `Watch`, `observe`, `restored`, `should_end` (Task 2); `TvClient.watch`, `TvNoAnswer` (Task 3).
- Produces: `class TvWatcher(service, db, clock, client, on_key_rejected: Callable[[TvConfig], None], on_done: Callable[[], None])` with
  - `ensure(self, tv: TvConfig) -> None`: start this TV's thread unless one is running or the app gave up on its current window.
  - `observe(self, tv: TvConfig, seen: Seen) -> bool`: one observation; ends the window when due; returns whether to keep watching.
  - `stop(self, timeout: float) -> None`
  - Constants `RETRY = 5`, `SAVE_EVERY = 15`, `NO_ANSWER_LIMIT = 3`.

Behaviour the signatures don't show:
- `observe` re-reads the TV's settings and `service.open_window`. It returns `False` if there's no open window, or if the TV is no longer paired or its host or key differs from `tv`. If the open window isn't the one being watched, it starts a new `Watch`, using `restored(...)` if the saved `watch_kind`/`watch_id` match the window. So one connection can carry over from a session to the unlock that replaces it.
- It saves `last_on_at` the first time the TV is seen on in a window, whenever it was last saved at least `SAVE_EVERY` s ago, and when the TV goes off or is lost.
- When `should_end`, it calls `end_tv_off(window, last_on_at, lost=w.off == "lost")` and returns `False`.
- A thread loops: `client.watch(...)`; on `TvUnreachable`, `observe(tv, "lost")`, then wait `RETRY` s on the stop event. On `TvKeyRejected`, call `on_key_rejected` and stop.
- `NO_ANSWER_LIMIT` `TvNoAnswer`s in a row, in a window where the TV hasn't been seen on: log a warning and give up on that window, because the TV may be showing a pairing prompt each time. A window it was seen on in is never given up on.
- An unexpected exception is logged and the thread ends. When a thread ends, it removes itself and calls `on_done`, so the worker's next pass can start a new one. After an unexpected exception it waits `RETRY` s first, so a bug can't cause a tight loop.

- [ ] **Step 1: Write the failing tests**

Fixtures `fake_tv` and `paired` as in `test_tv_worker.py`. Most tests drive `observe` directly with the fake clock:

```python
def test_off_for_a_minute_ends_the_session(svc, watcher, clock, kid1, paired, cfg):
    svc.start_session(kid1, paired, "1111")
    clock.advance(600)
    assert watcher.observe(cfg, "on") is True
    assert watcher.observe(cfg, "off") is True
    clock.advance(59)
    assert watcher.observe(cfg, "off") is True
    clock.advance(1)
    assert watcher.observe(cfg, "off") is False
    assert svc.open_window(paired) is None
    assert svc.used_seconds(kid1, svc.today()) == 600
```

- `test_lost_for_three_minutes_ends_the_unlock`: reason `tv_lost`, `ended_at` is the last `on`.
- `test_tv_not_switched_on_yet_changes_nothing`: 30 minutes of `lost`, then `on`: the session is still open.
- `test_new_window_starts_afresh`: on and off in a session, then `svc.unlock`: 10 minutes of `off` leave the unlock open.
- `test_tv_already_on_counts_for_the_unlock_that_replaces_a_session`: `on`, `svc.unlock`, `on`, then `off` for 60 s ends the unlock.
- `test_planned_end_during_wait_wins`: a 1-minute unlock, `on`, then `off` at 30 s; at 90 s `observe` returns `False`, the reason is `timer` and there's one `unlock_end` in the audit log.
- `test_observe_stops_when_tv_settings_change`: after unpairing, after a new host and after a new key: returns `False` and the window stays open, also when the wait is over.
- `test_restart_remembers_the_last_on_moment`: `on`, a second `TvWatcher` on the same database 10 minutes later sees `lost` for 180 s: ends at the first watcher's `on`. With `on` instead, it carries on.
- `test_last_on_is_saved_at_most_every_15_s`: `on` at 0, 5, 10 and 15 s: the saved value is 0 until 15 s.

With real threads, `fake_tv.beat = 0.01` and `RETRY` patched to 0.01, waiting on conditions with a 2 s limit and never on fixed sleeps:

- `test_thread_ends_session_after_switch_off`: started by `TvWorker(..., background=True).step()`; set `fake_tv.on = False`, wait until the saved state shows the off, advance the clock 60 s: the window closes and no `off` command is sent.
- `test_thread_reconnects`: unreachable, then reachable again: the session stays open and the TV is seen on again.
- `test_only_one_thread_per_tv`: three `step()`s, one `watch` running at a time.
- `test_gives_up_when_tv_never_answers`: a fake whose `watch` raises `TvNoAnswer`: exactly 3 calls over several `step()`s; the window stays open and the TV stays paired; a new window tries again.
- `test_rejected_key_stops_watching`: status `key_rejected`, the window stays open, no more `watch` calls.
- `test_stop_ends_the_threads`: `worker.stop()` leaves no `tv-watch-*` thread alive.

- [ ] **Step 2: Run** `uv run pytest -q tests/test_tv_watcher.py`. Expected: FAIL, no module `screentime.tv.watcher`
- [ ] **Step 3: Implement** `TvWatcher` (daemon threads named `tv-watch-<device_id>`). In `TvWorker`: create it with `on_key_rejected=self._key_rejected` and `on_done=self.trigger`; call `ensure(tv)` in `step()` for every paired TV with a host and an open window, only when `background` is true; stop it in `stop()`.
- [ ] **Step 4: Run the full suite** 3 times to catch timing problems: `for i in 1 2 3; do uv run pytest -q || break; done`. Expected: all pass each time
- [ ] **Step 5: Commit** with message `End the session when the TV is switched off`

---

### Task 5: Docs and the real TV

**Files:**
- Modify: `README.md`, `docs/install.md`, and the spec (add a results section)

- [ ] **Step 1: README.** In "Switching the TV off (LG webOS)": switching the TV off ends the session or unlock after about a minute (3 if the connection just drops), minutes are counted only up to the switch-off, and a short off/on changes nothing. Say that an unlock ends too, so a parent has to unlock again. Add `tv/watcher.py`'s role to "How enforcement works".
- [ ] **Step 2: Install guide.** In the LG TV section's table, add: switch the TV off with the remote during a session → after about a minute the session ends and the TV is locked.
- [ ] **Step 3: Run** `uv run pytest -q`, expected all pass, then commit with message `Docs: switching the TV off ends the session`
- [ ] **Step 4: Check on the real TV, with the owner.** Every item under "On the real TV, before merging" in the spec. Write the results into the spec, including how the TV reports the switch-off and how often the connection dropped. Don't merge before this is done.
