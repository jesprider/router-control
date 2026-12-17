# Screen-time allowance for shared devices: design

Date: 2026-12-12
Status: approved 2026-12-12

## 1. Intent and why

The household has one shared TV (and possibly other shared devices later) and two kids. The TP-Link Archer C80's built-in parental controls work per device: a profile groups devices and gives them a time limit, a bedtime and URL blocking. Because the router sees devices, not people, it cannot give each kid their own allowance on a device they share.

The goal is a small app on the home network that turns the router's per-device control into **per-kid allowances**:

- Each kid has a daily allowance of screen time.
- Controlled devices (the TV) have no internet by default.
- A kid opens the app, picks themselves, enters a PIN and presses **Start**. The TV gets internet, and that kid's allowance starts counting down.
- When the kid presses **Stop**, or their allowance runs out, the TV loses internet again. Unused minutes stay with the kid for the rest of the day.

Success means the kids can manage their own time fairly on the shared TV without a parent stepping in each time, and the parent can trust the TV doesn't quietly stay open.

## 2. Goals, non-goals, anti-goals

### Goals
- Per-kid daily allowances on shared devices, enforced at the router.
- Self-service for kids: start and stop a session from a phone or tablet.
- An admin area, for one or more parent accounts, to set allowances (every day, weekdays/weekend, or per day) and bedtime, give bonus time, end a session, unlock or lock a device by hand, and see history.
- Enforcement that recovers after restarts and router hiccups. The system tends back toward "blocked unless a session is running".
- Runs on the existing OMV8 home server and is reachable only on the home network.

### Non-goals (v1)
- Content filtering or website blocking. The router's own URL blocking stays available for that.
- Limits per app or per streaming service.
- Stopping offline use of the TV (USB media, antenna, consoles without internet).
- Messages or warnings shown on the TV itself. (Added later for LG TVs: [LG TV control](2026-12-14-lg-tv-control-design.md).)
- Access from outside the home network.
- Push notifications to the parent's phone.
- Managing the kids' personal devices. The design allows adding more devices, but v1 is built and tested around the TV.

### Anti-goals (the project fails if any of these happen, even if it otherwise works)
- **Blocking devices it shouldn't.** The app must never block anything other than the controlled devices, and must never switch the router into whitelist mode, which would cut off every device not on the list.
- **Damaging other router settings.** The app touches only Access Control: its on/off switch, its blacklist mode, and the blacklist entries for controlled devices. Entries the parent added by hand are never changed.
- **A TV that stays open without the parent knowing.** If the app can't get the router to block a device, this shows clearly on the admin area.
- **One kid spending another kid's time.** Each kid has a PIN.
- **A kid locked out of their time because of a bug, with no fix.** The parent can always unlock, lock and adjust time by hand.
- **Leaking the router admin password.** It never appears in the UI, logs or API responses.

## 3. Environment and constraints

- **Server:** OpenMediaVault 8 on a home server, also running Immich. A QNAP TR-004 enclosure is attached over USB for storage. The app runs as a Docker container through OMV's Compose plugin.
- **Router:** TP-Link Archer C80. Hardware 1.0 and 2.20 are supported by the library below. Firmware 1.14.30 was released 2026-06-15, and we don't know whether the library has been tested against it.
- **No official local API.** We use the open-source Python library [`tplinkrouterc6u`](https://github.com/AlexandrErohin/TP-Link-Archer-C6U), class `TplinkC80Router`. It drives the router's own web interface. What it can do on the C80:
  - `get_status()`, which includes the list of connected devices
  - `get_access_control()` / `set_access_control(enable, mode)`, where mode is `blacklist` or `whitelist`
  - `get_blocked_devices()` / `block_device(mac, name)` / `unblock_device(mac)`. `block_device` only adds the device to the blacklist; it does not switch Access Control on.
  - `reboot()`, `set_wifi(...)`. Not used.
  - It cannot read or change the router's Parental Controls profiles.
- **The router's own web page allows one login at a time.** This is about the router, not the app's admin accounts. Behind the scenes the app logs in to the router's web page (192.168.0.1) to block and unblock devices. If someone opens the router's web page in a browser at the same moment, one of the two gets signed out. App admins aren't affected: they can stay logged in to the app all the time, several at once, and their actions are queued and sent to the router one after another. The only conflict is a person working directly on the router's web page, and that's what "Pause router sync" (5.4) is for.
- **Unofficial means fragile.** A firmware update may break the library. The app keeps everything that talks to the router behind one small interface so it can be fixed or replaced in one place, and it reports router errors clearly.
- **Device identity is the MAC address.** The TV must use a fixed MAC (no "private" or random MAC).
- **Deferred assumption:** we assume putting a device on the blacklist cuts its internet promptly, including streams already playing. At the owner's request this is not verified before building. If it turns out false, enforcement gets weaker but the design stays the same. (It did turn out false for streams already playing: see "Open connections survive a block" below.)

## 4. Approaches considered

| Approach | How it works | Trade-offs |
|---|---|---|
| **A. Router block list (chosen)** | Controlled devices sit on the router's Access Control blacklist. A session takes the device off the list, and the session ending puts it back. | Nothing installed on the TV. Works over Wi-Fi and cable, and for any device. Depends on an unofficial library that firmware updates may break. Briefly signs out a parent using the router web page. |
| B. DNS blocking (AdGuard Home on the server) | DNS lookups from the TV are refused when no session is running. | Has a supported API. Easy to get around: many TVs use their own DNS servers, and streams already playing keep going. Rejected as too leaky. |
| C. Smart plug on the TV's power | Power is cut when no session is running. | The only option that also stops offline use. Needs extra hardware and is harsh on the TV. Could be added on top of A later. |

**Picked: A**, because it enforces at the network level with the hardware already in the house and nothing to install on the TV.

## 5. The design

### 5.1 Concepts

- **Admin:** a person (a parent) with their own username and password, who logs in to the same app to manage it. There can be several admins, and they all have the same rights.
- **Kid:** name, PIN, allowance schedule (see 5.2), optional avatar or colour.
- **Controlled device:** a name ("Living room TV") and **one or more MAC addresses**, such as its Wi-Fi and Ethernet ones, so plugging in a cable doesn't get around the block. Blocking and unblocking act on all of a device's MACs together. Its normal state is blocked.
- **Session:** one kid using one device, from a start time to a planned end time. It ends early on Stop or when a parent ends it. Only one session runs per device at a time, and a kid can have only one running session at a time.
- **Daily allowance:** minutes available to a kid today. It equals the base allowance from the kid's schedule for today, plus today's bonus, minus the time used today. It resets at local midnight, and unused time does not carry over.
- **Bedtime:** a daily window when no session can start. A running session ends when bedtime begins.
- **Admin unlock and lock (quick actions):**
  - **Unlock:** opens a device's internet, charged to no kid. It stays open until an admin locks it, or until midnight, whichever comes first. At midnight an unlocked device goes back to blocked by itself.
  - **Unlock for N minutes:** the same, but it closes by itself after N minutes, or at midnight if that comes sooner.
  - **Lock:** blocks the device right away. Any admin unlock is cleared, and a running kid session ends, with the unused time kept by the kid.
  - **End session:** ends a kid's session. If no admin unlock is active, the device is blocked.
  - While an admin unlock is active, the kids' screen shows the device as "Unlocked by a parent" and Start is disabled for it, so no kid is charged for open time. If a kid session was running when an admin unlocked, that session ends first, with the unused time kept by the kid.
  - Admin unlock ignores bedtime, because it's a parent's deliberate choice. It still ends at midnight.

### 5.2 Allowance schedules and bonus time

**Schedule.** For each kid, an admin picks one of three ways to set the base allowance:

| Mode | What the admin sets | Example |
|---|---|---|
| **Every day** | one number of minutes for every day | 90 min every day |
| **Weekdays / weekend** | one number for Mon–Fri and one for Sat–Sun | 60 min on weekdays, 120 min at the weekend |
| **Per day** | a number for each day, Mon–Sun | Mon 45, Tue 60 … Sat 150, Sun 120 |

Switching modes fills in the new fields from the old ones, so nothing has to be retyped. For example, Weekdays / weekend → Per day copies the weekday value into Mon–Fri. A base allowance of 0 means no screen time that day.

**One-off change for a date.** An admin can replace a kid's base allowance for one specific date, today or a future date, for holidays, sick days or a punishment. The change applies only to that date, then the normal schedule takes over again.

**Bonus time.** An admin adds or removes minutes from a kid's time today:
- Quick buttons for +15, +30 and +60 minutes, plus a field for any number, positive or negative.
- An optional note ("cleaned room").
- Bonus is for today only and doesn't carry over to the next day.
- Removing time can't push a kid's time left below 0.
- If that kid has a running session, its planned end time moves to match. If time left reaches 0, the session ends.
- Every bonus is logged with who gave it, when, how much and the note.

### 5.3 Rules

1. **Starting** needs: a correct kid PIN, more than 0 minutes left today, the device free, the kid not already in a session, and not bedtime. The planned end time is the earliest of: now plus the kid's remaining minutes, bedtime start, and midnight. Crossing midnight would mix two days, so a session simply ends at midnight.
2. **Accounting:** time used equals the actual end time minus the start time, counted in seconds. Remaining time shows in whole minutes, rounded down.
3. **Stop:** the kid (with PIN) or a parent ends the session. Unused time stays with the kid.
4. **Natural end:** when the planned end time arrives, the session ends and the device is blocked.
5. **Bonus time:** as described in 5.2.
6. **Changes to schedules or one-off date changes** take effect right away. Today's time left is recalculated, and a running session's end time moves to match, the same way as for bonus time.
7. **Desired router state:** a controlled device should be unblocked only if it has a running session or an active admin unlock (one that hasn't reached its end time or midnight). Every other controlled device should be blocked.
8. **Midnight:** all admin unlocks and running sessions end at local midnight. The next reconcile, at most 60 seconds later, blocks the devices.

### 5.4 Enforcement and recovery

The database holds the truth about sessions. A single **router worker** makes the router match it:

- **On every change** (start, stop, end, override): the worker logs in, adds or removes the blacklist entry, checks that Access Control is on and in **blacklist** mode, and logs out.
- **Every 60 seconds** (the reconcile loop): it ends sessions whose planned end time has passed, works out the desired state, reads the router's blacklist, and fixes any difference for controlled devices only. Blacklist entries that aren't controlled devices are left alone.
- **On startup:** a reconcile runs first. Sessions whose end time passed while the server was down are closed at their planned end time, so no extra time is charged.
- **Safety check on mode (whitelist):** if Access Control is found in whitelist mode, whether it's on or off, the worker does **not** switch it. Switching could cut off devices the parent meant to allow. It stops and raises a parent alert instead.
- **Safety check on turning Access Control on:** if Access Control is off, the worker may turn it on in blacklist mode only when every blacklist entry belongs to a controlled device. If there are other entries, turning it on would suddenly block those devices, so it raises an alert and refuses instead. The alert says which entries are in the way and asks the parent to remove them or confirm. The admin area has a "Turn on anyway" button for that.
- **Entries the parent added before enrolment:** when a device is put under control, the app records whether its MAC was already on the blacklist. "Stop controlling" restores that state: an entry the parent made stays blocked, and only entries the app added are removed.
- **Pausing router sync:** the reconcile loop logs into the router every 60 seconds, so a parent using the router's web page gets signed out about once a minute. The admin area has a "Pause router sync for 15 minutes" button so the parent can change router settings in peace. While paused, no router calls are made, sessions keep being timed, and a banner shows that devices aren't being enforced. Sync resumes on its own, then runs a reconcile straight away.
- **Router unreachable or erroring:** sessions keep being timed in the database as normal. The worker retries with backoff (about 5 s, 15 s, 60 s, then every reconcile). The admin area shows a red banner: "Router not responding: Living room TV may be unlocked". When the router is back, the next reconcile fixes it.
- **Open connections survive a block (found in hardware testing, 2026-12-13):** on the Archer C80, adding a MAC to the Access Control blacklist stops new connections but not ones already open. A live stream that was playing kept going after Lock; once left, it couldn't be restarted. The router interface offers no way to drop one device's connections. So a lock reliably stops *starting* anything, but not what is already playing. For LG webOS TVs this is solved by [LG TV control](2026-12-14-lg-tv-control-design.md): when the device locks, the app switches the TV off over the local network, and the router block stays as the safety net. Other TVs still have this limitation.
- **One at a time:** all router calls go through the single worker, one after another, so the app never holds two admin logins. Each login is as short as possible.

### 5.5 Kids' screen

Phone-first, large touch targets, no parent login. Meant to be saved to a tablet or phone home screen.

```
┌─────────────────────────────┐
│  Who's watching?            │
│  [  Kid 1  ]   [  Kid 2  ]  │
└─────────────────────────────┘
          ↓ tap a kid
┌─────────────────────────────┐
│  Kid 1 · 47 min left today  │
│  Living room TV: free       │
│  PIN  [• • • •]             │
│        [ ▶ Start ]          │
└─────────────────────────────┘
          ↓ running
┌─────────────────────────────┐
│  Kid 1 on Living room TV    │
│     31:12 remaining         │
│        [ ■ Stop ]           │
└─────────────────────────────┘
```

- If the device is in use: "Living room TV: Kid 2 is watching (until 18:40)". Start is disabled.
- During bedtime: "Bedtime until 07:00". Start is disabled.
- If there's no time left: "No time left today". Start is disabled.
- With more than one controlled device, the kid picks a device before Start.
- The countdown updates live in the browser. The server's clock is the authority, and the page re-syncs every few seconds.
- 5 wrong PIN attempts lock that kid's PIN entry for 5 minutes.

### 5.6 Admin area

This is part of the same app as the kids' screen. An "Admin" link on the kids' screen leads to a login page asking for a username and password. After logging in, an admin stays logged in on that browser for 30 days, and can log out at any time.

```
┌──────────────────────────────────────────┐
│ Now   Kids   Devices   Bedtime   History   Admins │
├──────────────────────────────────────────┤
│ Living room TV   ● Kid 1 · 31 min left   │
│   [🔒 Lock] [🔓 Unlock] [Unlock N min]    │
│                                          │
│ Kid 1   31 min left  [+15][+30][+60][±__]│
│ Kid 2   60 min left  [+15][+30][+60][±__]│
└──────────────────────────────────────────┘
```

- **Now:** this is the admin's home page after login. It shows each device's state: blocked, in session (which kid, time left), or unlocked by an admin (who did it, and until when). One-tap **Lock** and **Unlock** buttons sit next to each device, along with Unlock for N minutes and End session (see 5.1). Each kid's time left today, with the bonus buttons beside it. The router health banner.
- **Kids:** add, edit and remove kids. Set the kid's PIN and allowance schedule (Every day, Weekdays / weekend or Per day, as in 5.2). Set one-off date changes. Give bonus time.
- **Devices:** pick devices from the router's list of connected devices, or enter a MAC, and give each a name. Stop controlling a device, which unblocks it and hands it back to normal.
- **Bedtime:** start and end time, by weekday.
- **History (audit log):** a simple list, newest first, of everything that happened. Each entry has a time, who did it (a kid, an admin, or "system" for automatic actions like a session running out or the midnight reset), the device, and what happened. That covers: sessions started and ended (and how they ended), admin unlocks and locks, bonuses (with the note), schedule changes, admin account changes, and router errors. It can be filtered by person and by date range.
- **Stats:** a small table above the log for the chosen period (today, this week, this month, or a custom range):

  ```
  Period: This week                 Used    Bonus given/received
  Kid 1                           6h 40m   +45m
  Kid 2                           5h 10m   +15m
  Admin: mum  (unlocked time)      2h 30m   gave +45m
  Admin: dad  (unlocked time)      1h 05m   gave +15m
  ```
  - For each kid: total minutes used, plus a per-day breakdown when you tap the row.
  - For each admin: total time devices were open because of that admin's unlocks, and the bonus minutes they gave.
  - Time is counted per device, so time when two devices were open at once counts twice. Admin unlock time is counted from the unlock to its end (Lock, the timer, or midnight).
- The log is kept for 1 year. Older entries are deleted automatically.
- **Admins:** list the admins. Any admin can add another admin with a username and a starting password, reset another admin's password, or remove another admin. The last remaining admin can't be removed. Each admin can change their own password.

**Creating the first admin.** On a fresh install there are no admins yet. A command run in the container on the server creates the first one, for example `docker compose exec app create-admin <username>`, which asks for the password. There's no sign-up page reachable from the network, so a kid can't create an admin account.

### 5.7 Security

- Reachable only on the home network. No port forwarding.
- The router admin password lives in a `.env` file on the server with tight file permissions. It is never shown in the UI, logs or API responses.
- App admin passwords are stored hashed with argon2 in the database. Kid PINs are stored hashed too.
- 5 wrong login attempts for an admin username lock that username for 5 minutes.
- Removing an admin or resetting their password logs them out everywhere.
- The app talks to the router over HTTPS if "Local Management via HTTPS" is enabled on the router. That's recommended, and the app falls back to HTTP if it isn't.
- The app itself is served over plain HTTP on the home network in v1.
- Parent actions use a login session cookie (HTTP-only, SameSite=Lax) and a form token against cross-site requests. Not Strict: a browser withholds a Strict cookie when the app is opened from another app or site, and the blank session in the reply then replaces the login.

### 5.8 Technology and deployment

- Python 3.12, FastAPI, server-rendered HTML (Jinja2) with a little JavaScript for the countdown, and SQLite.
- Python because the router library is Python.
- One Docker image, run with `docker compose` through OMV's Compose plugin.
- The SQLite file lives on a mounted volume in the server's app-data folder.
- The time zone is set by the `TZ` variable, which drives midnight and bedtime.
- Settings in `.env`: `ROUTER_HOST`, `ROUTER_USERNAME` (default `admin`), `ROUTER_PASSWORD`, `ROUTER_USE_HTTPS`, `SECRET_KEY` (for signing login cookies), `TZ`, `APP_PORT` (default 8080).
- A health endpoint is used by the container's healthcheck.

### 5.9 Structure

- **Domain:** kids, devices, sessions, allowance arithmetic, rules. Pure logic with a clock passed in, so it can be tested without a router or real time.
- **Router interface:** `list_clients`, `get_blocked`, `block(mac, name)`, `unblock(mac)`, `ensure_blacklist_mode`. One real version using `TplinkC80Router`, and one fake in memory for tests and for running the app without a router.
- **Router worker:** a single queue that runs router calls one at a time with retry, plus the 60-second reconcile loop.
- **Web:** kid routes, parent routes, a small JSON endpoint for the live countdown.
- **Storage:** SQLite with migrations.

### 5.10 Testing

- Unit tests for the allowance and session rules using a fake clock: midnight, bedtime cut-off, bonus during a session, restart recovery, one session per device and per kid. Also each of the three schedule modes, switching between modes, one-off date changes, and removing time that can't go below 0. Also: admin unlock lasts until Lock or midnight, Unlock for N minutes, unlocking ends a running session, Lock ends both, and admin unlock ignores bedtime.
- Admin tests: login, wrong-password lockout, adding and removing admins, the last admin can't be removed, being logged out after removal or a password reset, the kids' screen can't reach any admin action, and the `create-admin` command.
- Reconcile tests against the fake router: entries that aren't controlled devices are kept, whitelist mode raises an alert and is never switched, Access Control isn't turned on while other entries exist, entries from before enrolment are restored on unenrol, a device with several MACs is blocked on all of them, pausing sync stops router calls, and an unreachable router raises an alert and recovers later.
- A manual check against the real router before first real use: block and unblock the TV, and confirm that entries the parent added are untouched.

## 6. What the owner decided

- Use Option A: the router's Access Control blacklist, driven by `tplinkrouterc6u`.
- Kids start sessions themselves from an interface on the home network, and their allowance counts down.
- Don't verify whether blocking takes effect immediately or stops a playing video before building.
- There are admin users who log in to the same app to adjust and control allowances.
- Allowances can be set as one value for every day, as weekday and weekend values, or per day of the week.
- Admins can give bonus time.
- A simple audit log with stats on how much time was used, by which kid, and through which admin's unlocks.
- Admins have quick Unlock and Lock actions. An unlocked device that isn't locked by hand goes back to blocked at midnight.

## 7. Calls made by the designer (open to correction)

- One daily pool per kid across all controlled devices. v1 is built around the TV.
- Unused time doesn't carry over to the next day. Bonus time is for today only.
- All admins have the same rights, with no roles. Any admin can add or remove other admins, but the last one can't be removed.
- The first admin is created with a command on the server, and there's no sign-up page.
- Admin logins last 30 days on a browser.
- Bonus quick buttons are +15, +30 and +60 minutes, plus any custom amount and an optional note.
- One-off changes to a kid's allowance for a specific date (holidays, sick days).
- While a device is unlocked by an admin, kids can't start a session on it. Unlocking ends a running kid session, and the kid keeps the unused time. Lock ends everything.
- Stats periods are today, this week, this month and a custom range. The log is kept for 1 year. No charts or exports in v1.
- Admin unlock ignores bedtime but still ends at midnight. "Unlock for N minutes" is kept alongside plain Unlock.
- Sessions end at midnight and at bedtime start.
- 4-digit PIN per kid, with a 5-minute lockout after 5 wrong tries.
- Stop returns unused time, and there's no separate pause.
- Reconcile every 60 seconds.
- If the router is found in whitelist mode, the app alerts and never switches modes.
- Python/FastAPI/SQLite, server-rendered pages, one Docker container on OMV.
- Each controlled device can have several MAC addresses (Wi-Fi and Ethernet).
- Turning Access Control on is refused when other devices are already on the blacklist. The parent can override.
- Blacklist entries that existed before enrolment are restored when a device stops being controlled.
- The parent has a "Pause router sync for 15 minutes" button for working on the router's web page.
- The app is served over plain HTTP on the home network.

## 8. Left to the builder

- Exact page layout and styling within the sketches above.
- Database schema and migration tool.
- Retry and backoff details beyond those described.
- Log format and how much to log, as long as no secrets appear.
- Exact wording and layout of the admin pages.
