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

Design: [`docs/superpowers/specs/2026-12-12-screen-time-allowance-design.md`](docs/superpowers/specs/2026-12-12-screen-time-allowance-design.md)

## Status

- Works end to end with a **fake router**, which is the default.
- The real TP-Link Archer C80 adapter is written against `tplinkrouterc6u` 5.45.0 but **hasn't been tested on hardware yet**. See [docs/install-omv8.md §7](docs/install-omv8.md#7-switch-to-the-real-router) before switching to it.
- To try the real router from a Mac first (Docker/OrbStack), see [docs/test-on-mac.md](docs/test-on-mac.md). `screentime router-check` logs in and shows the router's state without changing anything.

## Install on OpenMediaVault 8

Step-by-step guide: **[docs/install-omv8.md](docs/install-omv8.md)**.

The short version: push this repository to GitHub, and the workflow builds `ghcr.io/<you>/router-control`. Add `docker-compose.yml` and a `.env` (from `.env.example`) in OMV's Compose plugin, then run `docker exec -it screentime screentime create-admin <name>`.

## Pages

| Page | Who | What |
|---|---|---|
| `/` | kids | Pick who's watching |
| `/kid/<id>` | kids | Time left, device, PIN, Start / Stop, live countdown |
| `/admin` | parents | **Now**: device states with Lock / Unlock / Unlock for N min / End session, each kid's time left with bonus buttons, router health |
| `/admin/kids` | parents | Kids, PINs, allowance schedules, one-off date changes |
| `/admin/devices` | parents | Controlled devices and their MAC addresses (Wi-Fi and cable) |
| `/admin/bedtime` | parents | Bedtime per weekday |
| `/admin/history` | parents | Stats (today / week / month / custom) and the audit log |
| `/admin/admins` | parents | Parent accounts |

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

The demo data adds two kids: Anna (PIN 1111) and Ben (PIN 2222). Then open http://localhost:8700. The admin **Router** page has a "Fake router" panel that shows what the router's blacklist would look like.

### Layout

```
screentime/
  service.py      the rules: sessions, unlocks, bonuses, allowances, admins
  schedule.py     pure allowance and bedtime calculations
  audit.py        audit log and stats
  db.py           SQLite schema and migrations
  router/         RouterClient interface, fake router, TP-Link C80 adapter, background sync
  web/            FastAPI routes and Jinja templates (kids' screen and admin area)
  cli.py          create-admin, reset-password, serve, seed-demo, router-check, backup, restore
  backup.py       daily backups, on-demand copies, restore
tests/
```

### How enforcement works

The database is the source of truth. A single background thread (`router/sync.py`) logs in to the router and does the following:

- It reads the Access Control mode and blacklist.
- It blocks or unblocks the controlled devices' MACs to match the database.
- It turns Access Control on in blacklist mode, but only when that wouldn't block anything else.
- It logs out again.

This runs right after every change, and every 60 seconds. After a failure it retries after 5 s, 15 s and then every 60 s. Sessions and unlocks are timed in the database, so they keep counting correctly through router outages and app restarts.
