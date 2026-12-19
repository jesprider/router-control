# Screen time

A small web app for the home network that gives each kid a **daily screen-time allowance on shared devices** like the living-room TV. It enforces the allowance with a **TP-Link Archer C80** router.

The router only knows devices, not people, so it can't tell two kids apart on one TV. This app adds that layer:

- **Locked by default.** Controlled devices (the TV) have no internet unless a session is running.
- **Kids start their own sessions.** A kid opens the app on a tablet or phone, picks themselves, enters their PIN and presses **Start**. The TV gets internet and their allowance counts down. **Stop**, or running out of time, locks the TV again, and unused minutes stay with that kid for the rest of the day.
- **Parents manage it from an admin area.** Parents log in with their own accounts and can:
  - unlock or lock a device with one tap (an unlock lasts until someone locks the device, or midnight)
  - give bonus time (+15, +30, +60 or any amount, with an optional note)
  - set allowances as one value for every day, as weekdays/weekend, or per day, plus one-off changes for a date
  - set bedtime
  - see stats and an audit log of who used how much time
- **Enforced at the router.** Controlled devices are put on the router's **Access Control blacklist**. The app never touches anything else on the router, and never blocks a device it doesn't control.
- **LG TVs switch off, too.** An LG webOS TV can be paired with the app. It then shows warnings before time runs out and switches off when it locks, so a video that's already playing stops as well.

Design: [the app](docs/superpowers/specs/2026-12-12-screen-time-allowance-design.md), [LG TV control](docs/superpowers/specs/2026-12-14-lg-tv-control-design.md)

## Status

- **Tested against a real TP-Link Archer C80** (2026-12-13, `tplinkrouterc6u` 5.45.0, running in Docker on OpenMediaVault 8): connecting, putting the TV on the blacklist, unlocking it and locking it again work. See the known limitation below.
- **Tested with a real LG TV** (a 2018 model, webOS 4, `aiowebostv` 2.0.3): pairing, the warnings over a playing video, and switching off when time runs out and on **Lock** (about 7 s from Lock to standby). Confirmed with the app on the server and the real Archer C80 on 2026-12-17. Other webOS versions are untested.
- A **fake router** (the default) lets you try everything without touching the real one. `screentime router-check` logs in to the real router and shows its state without changing anything.

## Known limitation: video that's already playing keeps playing

The router's Access Control blocks **new** connections only. A connection the TV opened before it was locked keeps working. In practice:

- When a session ends, bedtime starts, or a parent presses **Lock**, the TV can't start anything new: no new app, video or channel loads.
- But a stream that's **already playing** may continue. A live stream or a long video can run on one connection for hours, until the kid leaves it, switches app, or the TV reconnects to the network.

This was confirmed on the real Archer C80: a live stream kept playing after Lock; once the TV left it, it couldn't be started again. The router (and the library the app uses) has no way to cut one device's open connections; turning off Wi-Fi or rebooting the router would cut off the whole house.

**For LG TVs (webOS), the app switches the TV off itself**, see below. For other TVs, also switch the TV off with the remote, or turn its Wi-Fi off and on, when you lock it.

## Switching the TV off (LG webOS)

A device can be marked as an **LG webOS TV** and paired once from its page in the admin area (accept the prompt on the TV with the remote). After that the app talks to the TV over the home network:

- **Warnings** pop up on the TV 5 minutes, 1 minute, 30 seconds and 10 seconds before a session or an unlock ends.
- **At lock** the TV shows *Time's up*, *Bedtime* or *Locked by a parent* and switches to standby a few seconds later. When a kid presses **Stop** it switches off straight away.
- **Switching the TV off ends the session.** A kid who forgets to press **Stop** and just switches the TV off keeps the rest of their time: about a minute later the session ends and the TV is locked. Minutes count only up to the switch-off.
  - A parent's unlock ends the same way. To watch again, a parent unlocks again or a kid starts a session.
  - If the TV is back on within that minute, everything carries on.
  - If the TV just stops answering (its network dropped, or its power was cut), the app waits 3 minutes instead.
  - Nothing happens until the TV has been on at least once, so it's fine to press **Start** first and then switch the TV on.
- The router block still happens as the safety net, right after the switch-off. If the TV is already off or can't be reached, the block comes a few seconds later than usual, 12 at most.
- Only devices you set to LG webOS and paired are ever sent anything. Reserve a fixed address for the TV in the router, so the app finds it again after each lock. Setup: [install guide](docs/install.md#lg-tv-switch-it-off-at-lock).

## Install

**You need:** an always-on machine on your home network with Docker and Docker Compose (a NAS, a Raspberry Pi, a mini PC…), and a TP-Link Archer C80.

```bash
mkdir -p screentime/data && cd screentime
curl -fsSLO https://raw.githubusercontent.com/jesprider/screentime/main/docker-compose.yml
curl -fsSL -o .env https://raw.githubusercontent.com/jesprider/screentime/main/.env.example
docker compose up -d
docker compose exec screentime screentime create-admin <your-name>
```

Then open `http://<server-ip>:8700/admin`. It starts with a fake router; switching to the real one, backups, updates and troubleshooting are in the **[install guide](docs/install.md)**, with notes for [OpenMediaVault, Synology, Unraid, Raspberry Pi and macOS](docs/install.md#platform-notes).

The image `ghcr.io/jesprider/screentime` is public and built for amd64 and arm64. Pull requests run the tests. Every push to `main` runs them and publishes `:latest`; a `v1.2.3` tag also publishes `:1.2.3`.

## Pages

| Page | Who | What |
|---|---|---|
| `/` | kids | Pick who's watching |
| `/kid/<id>` | kids | Time left, device, PIN, Start / Stop, live countdown |
| `/admin` | parents | **Now**: device states with Lock / Unlock / Unlock for N min / End session, when an LG TV was last switched off, each kid's time left with bonus buttons, router health |
| `/admin/kids` | parents | Kids, PINs, allowance schedules, one-off date changes |
| `/admin/devices` | parents | Controlled devices and their MAC addresses (Wi-Fi and cable); LG TV control: address, Pair / Test / Unpair |
| `/admin/router` | parents | Router state, connected devices, pause sync |
| `/admin/bedtime` | parents | Bedtime per weekday |
| `/admin/history` | parents | Stats (today / week / month / custom) and the audit log |
| `/admin/admins` | parents | Parent accounts |
| `/admin/account` | parents | Change your own password |

## Development

Needs [uv](https://docs.astral.sh/uv/) and Python 3.12.

```bash
uv sync
uv run pytest
```

Run it locally with the fake router and demo data:

```bash
export DATA_DIR=./data
uv run screentime seed-demo
uv run screentime create-admin mum
uv run screentime serve --port 8700 --reload
```

Set `TV_MODE=fake` to try TV control without a real TV (the fake TV accepts pairing and records what it's sent).

The demo data adds two kids: Anna (PIN 1111) and Ben (PIN 2222). Then open http://localhost:8700. The admin **Router** page has a "Fake router" panel that shows what the router's blacklist would look like.

### Layout

```
screentime/
  service.py      the rules: sessions, unlocks, bonuses, allowances, admins
  schedule.py     pure allowance and bedtime calculations
  audit.py        audit log and stats
  db.py           SQLite schema and migrations
  router/         RouterClient interface, fake router, TP-Link C80 adapter, background sync
  tv/             TvClient interface, fake TV, LG webOS adapter, TV settings, warning/lock rules, TV worker, watching for a switch-off
  web/            FastAPI routes and Jinja templates (kids' screen and admin area)
  cli.py          create-admin, reset-password, serve, seed-demo, router-check, backup, restore
  backup.py       daily backups, on-demand copies, restore
tests/
```

### How enforcement works

The database is the source of truth. One background thread (`router/sync.py`) logs in to the router and does the following:

- It reads the Access Control mode and blacklist.
- It blocks or unblocks the controlled devices' MACs to match the database.
- It turns Access Control on in blacklist mode, but only when that wouldn't block anything else.
- It logs out again.

This runs right after every change, and every 60 seconds. After a failure it retries after 5 s, 15 s and then every 60 s. Sessions and unlocks are timed in the database, so they keep counting correctly through router outages and app restarts.

Blocking a MAC stops the device from opening new connections; already-open ones can survive (see [Known limitation](#known-limitation-video-thats-already-playing-keeps-playing)).

A second background thread (`tv/worker.py`) handles paired TVs: it shows the warnings, and when a device locks it switches the TV off. Each TV gets its own short-lived thread, so a slow one doesn't delay the others. While a paired TV's device is open, `tv/watcher.py` also stays connected to the TV in a thread of its own, and ends the session or unlock when the TV is switched off. The router sync leaves a locking TV's MACs unblocked for at most 12 seconds so the switch-off can get through first. That matters: on the Archer C80 a blocked device can't even get an address on the home network, so the app couldn't reach the TV afterwards.
