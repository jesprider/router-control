# Installing Screen time

Screen time is one Docker container: one image, one data folder, one port. It runs on any always-on machine on your home network that has Docker with Compose: a NAS (OpenMediaVault, Synology, Unraid), a Raspberry Pi, a mini PC or any Linux server. Notes for specific platforms are at the [end](#platform-notes).

**You need:**

- A machine on the home network with Docker and Docker Compose that stays on. The app only enforces anything while it runs.
- A **TP-Link Archer C80** router and its web-page admin password (not your TP-Link ID). Other routers aren't supported.
- About 20 minutes.

> **Start with the fake router.** The app ships with `ROUTER_MODE=fake`, which never touches your real router. Set it up and try it like that first; [step 5](#5-switch-to-the-real-router) switches to the real one.

---

## 1. Get the files

On the server, make a folder for the app and download the compose file and the settings template:

```bash
mkdir -p screentime/data && cd screentime
curl -fsSLO https://raw.githubusercontent.com/jesprider/screentime/main/docker-compose.yml
curl -fsSL -o .env https://raw.githubusercontent.com/jesprider/screentime/main/.env.example
chmod 600 .env
```

The image, `ghcr.io/jesprider/screentime`, is public and built for both `amd64` (Intel/AMD) and `arm64` (Raspberry Pi, Apple silicon, many NAS boxes). Every push to `main` runs the tests and publishes `:latest`. A tag like `v1.2.0` also publishes `:1.2.0`, if you'd rather pin a version.

## 2. Settings

Open `.env` and check these. Every setting is explained in the file.

| Setting | What to put |
|---|---|
| `ROUTER_MODE` | `fake` for now |
| `TZ` | your time zone, for example `Europe/Berlin`. Midnight resets and bedtime use it |
| `APP_PORT` | the port on the server, default `8700`. Pick a free one |
| `DATA_DIR_HOST` | where the database lives, default `./data` next to the compose file |
| `PUID`, `PGID` | the user and group the app runs as. They must be able to write to the data folder: run `id` to see yours |
| `BACKUP_KEEP` | how many daily backups to keep, default `14` |

The data folder must exist and belong to `PUID:PGID` **before** the first start. Otherwise Docker creates it owned by root and the app can't write to it. The `mkdir` in step 1 does that if you run it as that user.

## 3. Start it and create the first admin

```bash
docker compose up -d
docker compose ps          # after ~20 s the status shows "healthy"
```

There's no sign-up page, so nobody on the network can make an admin account. Create one from the server:

```bash
docker compose exec screentime screentime create-admin <your-name>
```

It asks for a password (at least 8 characters). Then open `http://<server-ip>:8700/admin` and log in. Add the other parents under **Admins**; each can change their own password under their name, top right.

If someone forgets their password:

```bash
docker compose exec screentime screentime reset-password <name>
```

## 4. Kids and bedtime

1. **Kids → Add kid:** name, colour, a 4–8 digit PIN, and the daily allowance. That can be the same every day, weekdays/weekend, or per day.
2. **Bedtime:** the hours when no session can start.
3. **Try it:** the fake router's **Router** page lists three made-up devices. Add one as a device, start a session from the kids' screen (`http://<server-ip>:8700/`), and watch the fake blacklist change on the **Router** page.

Remove the made-up device again before switching to the real router.

## 5. Switch to the real router

1. **In the router's web page**, check **Advanced → Security → Access Control**:
   - If it's in **whitelist** mode, the app won't touch it and shows a warning. Switch it to blacklist yourself.
   - If its blacklist already has devices on it, the app won't turn Access Control on without your OK. It shows **Turn on anyway** on the **Router** page.
   - Optionally turn on **Local Management via HTTPS** (System Tools → Administration) and set `ROUTER_USE_HTTPS=true`.
2. **Reserve fixed addresses** under **Advanced → Network → DHCP Server → Address Reservation**: one for the server, so the kids' bookmark keeps working, and one for the TV. An LG TV needs it for the [switch-off at lock](#lg-tv-switch-it-off-at-lock); for other TVs it's optional.
3. **Log out of the router's web page.** The router allows only one login at a time.
4. In `.env`, set:
   ```ini
   ROUTER_MODE=tplink
   ROUTER_HOST=192.168.0.1
   ROUTER_PASSWORD=your-router-password
   ```
   If the password contains a `$`, wrap it in single quotes: `ROUTER_PASSWORD='pa$$word'`.
5. **Check the login without changing anything:**
   ```bash
   docker compose run --rm screentime screentime router-check
   ```
   It shows Access Control's state, the blacklist and the connected devices, then logs out. If it fails, the message says why. It never contains the password.
6. **Apply:** `docker compose up -d`. The **Router** page should show **✓ Router in sync** and the devices the router sees. On this first sync the app turns Access Control on in blacklist mode. The blacklist is still empty, so nothing is blocked yet.

## 6. Add the TV and test

1. On the TV, turn off "private" or "random" MAC address if it has that option. The app recognises it by its MAC.
2. **Devices → Add device:** name it and tick it in the list of devices the router sees. If it can use both Wi-Fi and a cable, tick **both**, or plugging in a cable gets around the block.
3. Within seconds the TV loses internet. That's right: it's locked until a session starts.
4. Test:

   | Do this | Expected |
   |---|---|
   | A kid starts a session | the TV is online within seconds |
   | The kid presses **Stop** | the TV is offline within seconds |
   | **Now → Unlock** / **Lock** | online until locked or midnight / offline |
   | **Unlock for… → 30 min** | online, locks itself after 30 minutes |
   | A tiny allowance runs out | offline when the countdown reaches zero |

5. On the kids' tablet or phone, open `http://<server-ip>:8700/` and add it to the home screen.

**Things to know:**

- **A video that's already playing can keep playing after a lock.** The router only blocks *new* connections, so a stream that was running when the TV got locked may continue until the kid leaves it. Nothing new can be started. See [Known limitation](../README.md#known-limitation-video-thats-already-playing-keeps-playing). On an LG TV, set up the switch-off below.
- **One router login at a time.** The app logs in briefly about once a minute, so the router's own web page may sign you out. Press **⏸ Pause router sync** on the **Router** page first. That gives you 15 minutes, and sync resumes by itself.
- **Unofficial interface.** The app uses an unofficial library to talk to the router. After a router firmware update, check the **Router** page for a red banner.
- **A nicer address:** most NAS systems announce themselves on the network as `<hostname>.local`, so `http://<hostname>.local:8700/` often works without remembering the IP. Apple devices and Windows support it, and so do most Android devices. For names of your own (`screentime.lan`), run a small DNS server such as AdGuard Home or Pi-hole.

### LG TV: switch it off at lock

For LG smart TVs (webOS) the app can show warnings on the TV and switch it off when it locks, so a video that's already playing stops too.

1. **Give the TV a fixed address** in the router (an *address reservation* in its DHCP settings, for the MAC of the connection the TV uses, Wi-Fi or cable). This is needed: while the TV is locked the router doesn't give it an address at all (its network settings then show one starting with 169.254), and a fixed one means the app always finds it again. If you later move the TV from cable to Wi-Fi or back, reserve an address for that MAC too. To see the TV's address: **Settings → All Settings → Network → Wi-Fi Connection** (or **Wired Connection**) **→ Advanced**.
2. If the TV has **Settings → All Settings → Network → LG Connect Apps**, turn it on. Many TVs don't show this switch any more; their remote control is always on.
3. In the app: **Devices → your TV → TV control → LG webOS TV**, enter the reserved address, **Save**. If you leave the address empty, the app uses the one the router reports.
4. **Unlock** the TV on the **Now** page and turn it on: a locked TV can't be reached, so it can't be paired either. Open the TV's page again, press **Pair**, and accept the prompt on the TV with the remote within two minutes. The TV shows *Screen time is connected* and the page says **Paired**. **Test** shows a message on the TV any time.

You only pair once. Pair again after a factory reset of the TV, or if the page says *Not paired — pair again*. Don't use **Pair again** while everything works: if that attempt fails, the app drops the working pairing.

| Do this | Expected |
|---|---|
| **Unlock for… → 6 min**, play a video | pop-ups at 5 min, 1 min, 30 s and 10 s, then *Time's up* and the TV switches off |
| **Lock** while a video plays | *Locked by a parent*, the TV switches off |
| A kid presses **Stop** | the TV switches off at once |
| Switch the TV off with the remote during a session or an unlock | about a minute later it ends and the TV is locked; the kid keeps the rest of their time |

The **Now** page shows when the TV was last switched off, or *TV didn't respond* (usually: it was already off). The router block happens either way.

## 7. Backups and restore

The app backs itself up. When it starts, and within an hour after midnight, it saves a copy of the database to `backups/` in the data folder as `daily-YYYY-MM-DD.db`. It keeps the newest `BACKUP_KEEP` (14); set it to `0` to turn this off.

```bash
docker compose exec screentime screentime backup          # a copy now; these are never deleted by the app
docker compose exec screentime screentime backup --list
```

`backups/` is on the same disk as the app. To survive a disk failure, have your normal backup copy it elsewhere. Copy the `backups/` folder, not the live `screentime.db`: a copy of the live file taken while the app writes can be incomplete.

| In the data folder | What it is |
|---|---|
| `screentime.db` (`-wal`, `-shm`) | everything: kids, devices, TV pairings, sessions, admins, history |
| `backups/` | the copies above |
| `secret_key` | signs login cookies; if lost, everyone just logs in again |

**Restore:**

```bash
docker compose down
docker compose run --rm screentime screentime restore daily-2026-12-14.db
docker compose up -d
```

The restore checks the backup is intact, and saves the current database as `before-restore-….db`, so you can undo a restore the same way. It refuses while the app is still running. Within seconds of starting, the router is brought in line with the restored state.

**Moving to another machine:** stop the app, copy the whole data folder, and start it on the new machine with the same `.env`.

## 8. Restarts, updates and troubleshooting

**Restarts.** Nothing is lost: everything is saved as it happens. A session that should have ended while the app was down is closed at its planned end, so no time is charged for the downtime, and the router is synced as soon as the app starts. While the app is down the router keeps whatever it had, so a TV that was unlocked stays online until the app is back. If you ever need the TV back in a hurry without the app, remove its `screentime: …` entry under Access Control in the router's web page.

**Updates:**

```bash
docker compose exec screentime screentime backup
docker compose pull && docker compose up -d
```

Database changes are applied automatically when the new version starts. To go back, put the previous version tag in the compose file's `image:` line, and restore the backup if the database had changed.

**Logs:** `docker compose logs -f screentime`

| Problem | What to check |
|---|---|
| Can't open the page | Is the container running and healthy (`docker compose ps`)? Right port? Firewall on the server? |
| "Permission denied" on `/data` in the logs | The data folder must belong to `PUID:PGID` ([step 2](#2-settings)) |
| `port is already allocated` | Another app uses that port: change `APP_PORT` |
| Red "Router not responding" banner | `ROUTER_HOST`, the password, the HTTPS setting. Is someone logged in to the router's web page? Try `router-check` |
| TV control says *TV not reachable* | Is the TV on, and unlocked? A locked TV has no address on the home network. Is the address on the device page the TV's reserved one? Is LG Connect Apps on, if the TV has that switch? If all that is right, press **Pair** again: a missed prompt or a reset TV can show up like this too. The reason for a failed pairing is in the logs (`Pairing the TV`) |
| TV control says *Refused on the TV* | The prompt was declined or timed out. Press **Pair** again and accept it with the remote |
| A kid's PIN is locked | It unlocks after 5 minutes, or set a new PIN on the kid's page |
| Admin locked out | It unlocks after 5 minutes, or use `reset-password` |

**Security:**

- Keep the app on your home network. Don't forward its port on the router.
- The router password lives only in `.env` (or your platform's settings), which the app never logs or shows. A TV's pairing key is in the database, and so in the backups; the app never logs or shows it either.

---

## Platform notes

The steps above are the same everywhere; what differs is where you paste the compose file and settings, how you get a terminal, and which user owns the data folder. Menu names change between versions, so treat these as directions, not exact paths.

### OpenMediaVault 7/8

- **Compose:** install omv-extras and the `openmediavault-compose` plugin (**System → Plugins**). Then **Services → Compose → Files → + Add**: paste `docker-compose.yml` into **File** and the contents of `.env` into **Environment**. Save, select the row, and click **Up**. **Pull** then **Up** updates it.
- **Data folder:** create a shared folder (**Storage → Shared Folders**), for example `screentime`, and put its absolute path (`/srv/dev-disk-by-uuid-…/screentime`) in `DATA_DIR_HOST`. With the default permissions the `users` group can write to it, so `PUID=1000`, `PGID=100` works for the first OMV user.
- **Commands without SSH:** create a **System → Scheduled Task** (user `root`, not enabled), click **Run** to see its output, then delete it. For the first admin, use a temporary password and change it in the app right away:
  ```bash
  printf '%s\n' 'TEMP-PASSWORD' | docker exec -i screentime screentime create-admin <name> --password-stdin
  ```
  With SSH, prefix the commands in this guide with `sudo` and use `docker exec screentime …` instead of `docker compose exec screentime …`.
- **Backups:** include the data folder in OMV's Backup plugin or rsnapshot.
- **Port 80** is OMV's own web UI. Keep that in mind if you add a reverse proxy later.

### Synology DSM 7 (Container Manager)

- **Container Manager → Project → Create**: pick a folder such as `/volume1/docker/screentime`, choose "Create docker-compose.yml", paste the file, and put the settings in a `.env` file in the same folder (File Station or SSH).
- Synology users usually have a uid from 1026 upward and the `users` group 100. Check with `id` over SSH, and make the `data` subfolder writable for that user.
- Commands: SSH in and use `sudo docker exec screentime …`, or a one-off **Task Scheduler → User-defined script** run as root.

### Unraid

- Use the **Docker Compose Manager** plugin: add a stack, paste the compose file and the `.env`.
- Unraid's convention is `PUID=99`, `PGID=100` (nobody:users), with data in `/mnt/user/appdata/screentime`.
- The web UI has a terminal (top right) for the commands in this guide.

### Raspberry Pi and other Linux machines

- Install Docker with the official convenience script or your distribution's packages, plus the Compose plugin. Then follow the guide as written.
- `PUID`/`PGID` are your user's `id -u` / `id -g`. On Raspberry Pi OS that's usually `1000`/`1000`.
- A wired connection is better than Wi-Fi for something that has to stay reachable.

### macOS (OrbStack or Docker Desktop): good for trying it out

- Works exactly as written, and is handy for testing against the real router before moving to a server. Your Mac must be on the home network, not on a VPN.
- It only enforces while the Mac is awake and Docker is running, so it isn't a permanent home.
- To move to a server later and keep kids, admins and history, copy the `data` folder there before the first start.
- Building the image yourself from a clone: `docker build -t screentime:local .`, then set `image: screentime:local` in the compose file.
