# Switching the TV off at lock (LG webOS): design

Date: 2026-12-14
Status: approved 2026-12-14, merged 2026-12-15. Updated to match what was built.

## 1. Intent and why

The router's Access Control blocks only **new** connections. When a session ends, bedtime starts or a parent presses Lock, a stream that is already playing on the TV keeps playing, sometimes for hours (confirmed on the real Archer C80, see README "Known limitation"). So "time's up" doesn't actually stop the screen.

The fix is to have the app tell the TV itself to stop, over the home network, at the moment the device locks. While it's at it, the app warns on the TV before time runs out, so the stop doesn't come out of nowhere.

This first version targets **LG smart TVs running webOS** (the reference device is a 2018 model on webOS 4.x). webOS has a local remote-control API (SSAP over WebSocket, ports 3000/3001), the same one the LG ThinQ app and Home Assistant use. After a one-time pairing accepted on the TV, it can show a pop-up message, switch the TV off and more.

Success: when a kid's time is up, they see it coming on the TV, and then the TV switches off, whatever was playing.

## 2. Goals, non-goals, anti-goals

### Goals
- **Warnings on the TV** before a known end: 5 min, 60 s, 30 s and 10 s left.
- **At lock, the TV switches off** (standby), after a short "time's up" message when there's a reason to show one.
- **One-time pairing** from the admin area. No prompt on the TV after that.
- The router block stays exactly as it is, as the safety net. The TV control is an addition.
- Clear status: the admin can see whether the TV is paired and whether the last switch-off worked.

### Non-goals
- Other TV brands (Samsung, Android TV, Fire TV, Roku, Apple TV). The design keeps the TV part behind a small interface so one can be added later, but only LG webOS is built now.
- Switching the TV **on** (Wake-on-LAN) when a session starts.
- A live per-second countdown on the TV. webOS pop-ups can't be updated in place. A final 5-4-3-2-1 may be added only if the real TV shows pop-ups fast enough (see section 6, item 6).
- Stopping offline use (antenna, HDMI console, USB) while the device stays locked. The app only acts at the moment of locking. A kid who switches the TV back on can watch antenna TV, as today.
- Installing anything on the TV.

### Anti-goals
- **Switching off a TV that isn't locking.** No command at app start-up, on a router sync, when a parent unlocks, or every minute while locked. A parent watching antenna TV on a locked TV must not be switched off by a timer.
- **TV trouble weakening the router lock.** An unreachable, slow or unpaired TV must never delay the router block by more than a few seconds, or stop it.
- **Leaking the TV's pairing key.** It never appears in the UI, logs, audit log details or API responses (it's a credential, like the router password).
- **Noise for a TV that's simply off.** A TV in standby has its network off. Failing to reach it at a warning or at lock is normal and must not raise an alarm.

## 3. Constraints

- **Library:** [`aiowebostv`](https://github.com/home-assistant-libs/aiowebostv) 2.0.3 (Home Assistant's LG client; Python ≥3.12; depends on aiohttp and wakeonlan). It's asyncio-only, while the app's background work runs in threads, so each command runs its own short event loop in a background thread. Relevant API:
  - `WebOsClient(host, client_key=None, connect_timeout=2)`, `await connect()`; after a successful first pairing, `client.client_key` holds the key to store.
  - Pairing: `connect()` without a key makes the TV show its prompt and waits up to 130 s for the answer. A refusal raises `WebOsTvPairError`. Other failures raise `WebOsTvConnectionError`. A key the TV no longer accepts (after a factory reset, or if the app is removed on the TV) shows up as `WebOsTvPairError` or a new prompt.
  - `await send_message(text)` shows a pop-up (`system.notifications/createToast`).
  - `await power_off()` switches to standby (it does nothing if the TV reports it's already off).
  - `await disconnect()`.
  - It tries `wss://:3001` first and falls back to `ws://:3000`, which covers both older and current firmware.
- **TV setting:** *LG Connect Apps* must be on where the TV has that switch (webOS 4: Settings → All Settings → Network → LG Connect Apps). The reference TV doesn't show it and accepts remote control anyway.
- **The TV's IP address is needed.** The router already reports connected clients (MAC, IP, hostname) on every sync (`RouterSync.clients`). The device already has its MACs.
- **Checked on the real TV and router:** the C80's Access Control blacklist cuts the TV off from the home network too. A blocked TV doesn't even get an address (it falls back to 169.254.x.x), so a command sent after the block would fail. Hence the switch-off goes out **before** the block, and the TV needs a reserved address.
- **Checked on the real TV:** pop-ups show over full-screen video. The final 5-4-3-2-1 (section 6, item 6) is not built.

## 4. Approaches considered

### Talking to the TV
1. **aiowebostv (chosen).** Maintained by Home Assistant, handles pairing, the signed and unsigned manifest, and ws/wss across firmware versions. Cost: one more dependency (aiohttp).
2. pywebostv. Older and updated rarely.
3. Our own ~150-line WebSocket client. No library, but we'd own every firmware quirk.

### Where it runs
1. **A separate TV worker thread next to the router sync (chosen).** It wakes up for warnings and locks on its own schedule. A TV that's off takes seconds to time out, and none of that sits in the router loop.
2. Inside the router-sync loop. It's simpler and gives the order for free, but a slow TV would hold up the router lock, and the loop would have to wake much more often for warnings.

Chosen: 1 and 1.

### What the TV does at lock
- **Switch off (chosen).** Unmistakable, and stops everything including antenna TV and HDMI.
- Go to the Home screen. Softer, keeps antenna/HDMI usable, easier to ignore.

## 5. Behaviour

### 5.1 Which devices
A device gets an optional **TV control** setting: *None* (default) or *LG webOS TV*. Only devices set to LG webOS get messages and switch-offs. Everything else in the app is unchanged.

### 5.2 Pairing (admin, once)
On the device's edit page, under **TV control**:

```
TV control:  [ LG webOS TV ▾ ]
TV address:  <address>  (found through the router)   [ change ]
Status:      Not paired                                  [ Pair ]
```

1. The parent makes sure the TV is on and unlocked (a locked TV has no address), with *LG Connect Apps* enabled if the TV has that switch.
2. **Pair** starts the pairing in the background and the page shows *"Accept the prompt on the TV with the remote…"*. It refreshes on its own until the result is in. Pairing can take up to about two minutes while the TV waits for an answer, so it must not hold an HTTP request open.
3. When it works: the key is stored and the status becomes **Paired**, and a test pop-up "Screen time is connected" appears on the TV. When it fails, the status is one of: *Refused on the TV*, *TV not reachable — is it on, with an address on the home network?*, *No answer on the TV*. In practice an unanswered prompt shows as one of the first two, because the library doesn't report it separately. A failed attempt forgets any earlier key.
4. **Test** (once paired) shows a pop-up on the TV: a quick check any time.
5. **Unpair** forgets the key.

**TV address:** found automatically from the router's client list by the device's MACs, and remembered (the last address seen is kept, since a locked or off TV may drop off the list). The parent can type an address instead, which then wins over the automatic one.

### 5.3 Warnings
For a device that's unlocked with a known end, the TV worker shows pop-ups at these times before the end:

| Time left | Pop-up |
|---|---|
| 5 min | `<kid>: 5 minutes left` |
| 60 s | `1 minute left` |
| 30 s | `30 seconds left` |
| 10 s | `10 seconds left` |

- **Known end** means: a kid's session (end is the allowance running out or bedtime), a parent's timed unlock ("Unlock for N min"), and an all-day unlock ending at midnight.
- For a parent unlock, the 5-minute line has no name: `5 minutes left`.
- Each warning is shown at most once per session or unlock. A warning whose moment already passed when the session started, or that's more than 15 s late (app was busy or restarting), is skipped, not sent late.
- If the end moves (a bonus, a parent unlocking over a session), warnings follow the new end. A warning already shown for the old end isn't repeated unless the new end is at least 5 min later than the old one; then the warnings that apply to the new end are shown again.

### 5.4 At lock
"Lock" means the device goes from open (a session or unlock running) to blocked. What happens depends on why:

| Why it locked | On the TV |
|---|---|
| Kid's time ran out | `Time's up, <kid>`, then switch off ~5 s later |
| Bedtime started | `Bedtime, <kid>`, then switch off ~5 s later |
| Parent's timed unlock or the midnight unlock ended | `Time's up`, then switch off ~5 s later |
| Parent pressed **Lock** or **End session** | `Locked by a parent`, then switch off ~5 s later |
| Kid pressed **Stop** | switch off right away, no message |

- The ~5 s pause is so the message can be read before the screen goes dark. After it, the app checks again that the device is still locked: if a kid started a session meanwhile, the TV stays on.
- Each TV's commands run in their own short-lived thread, so TVs that lock at the same moment (a shared bedtime) are switched off in parallel.
- **Order with the router (decided after review):** the switch-off is sent before the router blocks the device, for every kind of lock. A paired TV-controlled device that just locked is held open at the router until the TV worker has finished its at-lock step (message, ~5 s pause, switch-off) or **12 s** have passed, whichever comes first (8 s at first; raised after the real TV took ~7 s from Lock to standby). Only that device is held back; every other device, and the rest of the sync, goes on as normal. This works the same for planned ends and pressed locks, and costs at most a few extra seconds of internet. `RouterSync.next_wait` wakes again when the hold ends.
- **Other ways a device locks (decided after review):** the TV worker reacts to the device going from open to blocked, whatever caused it, so locks that nobody can predict are covered too:
  - a parent changes bedtime or a one-off allowance so a running session ends now → `Bedtime, <kid>` or `Time's up, <kid>`, by the session's end reason
  - a kid is deleted while their session runs → `Locked by a parent`
  - the device is deleted, its TV control is set to None, or it's unpaired → nothing (the app no longer controls that TV)
- No lock means no command: a parent unlocking over a running session, a session replacing nothing, or a device that's already locked.
- If the TV can't be reached, the router block still happens. This is recorded but not treated as an error (the TV may simply be off).

- **Router paused, unreachable or in whitelist mode (decided after review):** the TV worker runs on its own and still sends warnings and switch-offs. When the router is down, the TV switch-off is the only thing that stops viewing; the pause is meant for working on the router's web page, not for switching the screen-time rules off. The hold in the first bullet simply has nothing to hold back then.

### 5.5 Start-up and restarts
On start-up the TV worker takes the current state as its starting point and sends nothing. Exception: if a device's session or unlock **ended within the last 2 minutes** (for example the app restarted right around the end), the worker still does the at-lock step for it once. It never switches off a TV for a lock that's older than that.

### 5.6 What the admin sees
- **Devices page / edit page:** TV control kind, address, *Paired* / *Not paired* / the last pairing error, and Pair / Test / Unpair.
- **Now page:** a short line under a TV-controlled device after its last lock, e.g. *"TV switched off <time>"* or *"TV didn't respond at <time> (it may have been off)"*. No red alert for an unreachable TV.
- **History (audit log):** `tv_pair`, `tv_unpair` (by the admin), `tv_off` (system; detail: `ok`, `unreachable`, `key_rejected` or `cancelled`, and the reason for the lock). Warnings are not logged (too noisy); their failures go to the app log at debug level.
- **A key the TV refused** at a warning or a lock (the TV was reset, or the app removed on the TV): the device's status changes to *Not paired — pair again* and the Now page shows that. Nothing else changes; the router lock works as before. A TV that answers an old key with a new prompt instead of a refusal is given up on after 6 s and shows as not reachable.

## 6. Parts left to the builder

1. **Storage.** New columns on `devices` or a small `tvs` table (kind, manual address, last seen address, client key, pairing status, last error, last switch-off result and time), via a new migration. The key is stored in the database like other app secrets. It stays in backups, which already live only in the data folder.
2. **Interface.** A small `TvClient` protocol (connect with a key, show a message, power off, pair) with the aiowebostv implementation and a **fake TV** for tests and for local runs, mirroring `router/fake.py`. Tests use the fake and a fake clock. No test talks to a real TV.
3. **Connection.** Connect per command and disconnect afterwards, or keep one connection open per paired TV. The builder's call; the requirement is that a warning or switch-off goes out within about 2 s when the TV is reachable.
4. **How the per-device hold is built** (5.4): any mechanism, as long as it's per device, bounded at 12 s, and the router sync never waits on the TV otherwise.
5. **Timing of the TV worker's wake-ups**: it should wake right before each warning moment and each planned end, and on `on_change`.
6. **The final 5-4-3-2-1.** Only after trying it on the real TV. If pop-ups queue up and fall behind, leave it out.

## 7. Verification on the real TV (manual, before merging)

- Pair; accept on the TV; test pop-up appears.
- Start a short session (a parent unlock for 6 min is the quickest), play a stream; see the 5 min, 60 s, 30 s, 10 s pop-ups over the video; TV shows "Time's up" and switches off; switching it on again, streaming apps don't load.
- Parent Lock while streaming: "Locked by a parent", TV off.
- With the TV off at lock: no error shown, router still blocks.
- Check whether the router block cuts the app off from the TV (send Test while locked).

## 7a. Results on the reference TV (2026-12-15)

A 2018 LG TV on webOS 4, wired, with the app on a laptop and the simulated router:

| Check | Result |
|---|---|
| Pairing | Worked on the second attempt; the first failed as "not reachable" (cause now logged) |
| Test message | Shown |
| Warnings 5 min / 1 min / 30 s / 10 s | All shown over a playing video |
| Unlock ran out | *Time's up*, standby 5 s after the end |
| Parent Lock during video | *Locked by a parent*, standby 7 s after Lock |
| Lock with the TV off | Gave up after 4 s; Now page shows *TV didn't respond* |
| Router block vs. home network | A blocked TV gets no address (169.254.x.x) |

Afterwards the owner confirmed it working with the app on the server and the real Archer C80 (2026-12-17).

## 8. Docs

README: how the TV control works and what it needs. Install guide: the "LG TV" section (reserved address, pairing) and troubleshooting.
