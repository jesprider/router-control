# Installing Screen time on OpenMediaVault 8

This guide runs the app as a Docker container through OMV's **Compose** plugin. It takes about 20 minutes. You need admin access to OMV's web UI and SSH access to the server.

> **Start with the fake router.** The app ships with `ROUTER_MODE=fake`, which never touches your real router. Set everything up and try it like that first. Section 7 covers switching to the real Archer C80.

Menu names below are from OMV 8 with the omv-extras plugins. They may differ slightly between versions.

---

## 1. Install omv-extras and the Compose plugin

Skip this section if **Services → Compose** already exists in your OMV menu.

1. SSH into the server as root and install omv-extras:
   ```bash
   wget -O - https://github.com/OpenMediaVault-Plugin-Developers/packages/raw/master/install | bash
   ```
2. In the OMV web UI, go to **System → Plugins**, search for `openmediavault-compose`, and install it.
3. Under **Services → Compose → Settings**, pick a shared folder for compose files (for example `appdata`) and save. Create the shared folder first in **Storage → Shared Folders** if you don't have one. Choose a disk that isn't the USB TR-004 if you can, so the app still works if the enclosure is disconnected.
4. Docker installs along with the plugin. Check it under **Services → Compose → Settings** (Docker status).

## 2. Create the data folder

The app keeps everything (its SQLite database and generated secret) in one folder.

1. Find the absolute path of your appdata shared folder. It's in **Storage → Shared Folders**, under the path column. It looks like `/srv/dev-disk-by-uuid-1234…/appdata`.
2. Create a subfolder and give it to your OMV user. Over SSH:
   ```bash
   mkdir -p /srv/dev-disk-by-uuid-XXXX/appdata/screentime
   id youruser          # note uid= and gid=, e.g. uid=1000 gid=100(users)
   chown 1000:100 /srv/dev-disk-by-uuid-XXXX/appdata/screentime
   ```

## 3. Get the image

The image is built automatically by GitHub Actions each time you push to `main` (see `.github/workflows/docker.yml`). It's published at `ghcr.io/jesprider/router-control:latest` (a fork publishes under its own username).

- The image of a public repository is public, so there's nothing to do. If your fork is private, its image is private too: either make it public (on GitHub, open your profile, then **Packages → router-control → Package settings → Change visibility**), or log the server in once with a GitHub token that has `read:packages`:
  ```bash
  docker login ghcr.io -u <your-github-username>
  ```
- **No GitHub?** Build on the server instead. Clone the repository into the compose folder, and in the compose file comment out `image:` and uncomment `build: .`.

## 4. Add the compose file

In **Services → Compose → Files**, click **+ (Add)**:

- **Name:** `screentime`
- **File:** paste the following:

  ```yaml
  services:
    screentime:
      image: ghcr.io/jesprider/router-control:latest
      container_name: screentime
      restart: unless-stopped
      environment:
        ROUTER_MODE: ${ROUTER_MODE:-fake}
        ROUTER_HOST: ${ROUTER_HOST:-192.168.0.1}
        ROUTER_USERNAME: ${ROUTER_USERNAME:-admin}
        ROUTER_PASSWORD: ${ROUTER_PASSWORD:-}
        ROUTER_USE_HTTPS: ${ROUTER_USE_HTTPS:-false}
        ROUTER_VERIFY_SSL: ${ROUTER_VERIFY_SSL:-false}
        TZ: ${TZ:-Europe/Berlin}
        BACKUP_KEEP: ${BACKUP_KEEP:-14}
        SECRET_KEY: ${SECRET_KEY:-}
      user: "${PUID:-1000}:${PGID:-100}"
      ports:
        - "${APP_PORT:-8700}:8080"
      volumes:
        - ${DATA_DIR_HOST}:/data
  ```

- **Environment** (the plugin's `.env` box): paste the following and adjust it. Every option is explained in `.env.example`. If a value contains a `$` sign (a password, say), wrap it in single quotes: `ROUTER_PASSWORD='pa$$word'`.

  ```ini
  ROUTER_MODE=fake
  ROUTER_HOST=192.168.0.1
  ROUTER_USERNAME=admin
  ROUTER_PASSWORD=
  ROUTER_USE_HTTPS=false
  ROUTER_VERIFY_SSL=false
  TZ=Europe/Berlin
  APP_PORT=8700
  DATA_DIR_HOST=/srv/dev-disk-by-uuid-XXXX/appdata/screentime
  PUID=1000
  PGID=100
  ```

Save it, select the file, and click **Up**. Check the container is `healthy` under **Services → Compose → Containers**, or with `docker ps`.

> Port 8700 already taken? Change `APP_PORT` to another free port, for example `8701`.

## 5. Create the first admin

There is no sign-up page, so nobody on the network can create an admin account. Over SSH:

```bash
docker exec -it screentime screentime create-admin mum
```

It asks for a password of at least 8 characters. Then open `http://SERVER-IP:8700/admin` and log in. Add more parents from the app's **Admins** tab.

If someone forgets their password:

```bash
docker exec -it screentime screentime reset-password mum
```

## 6. Set up kids and the TV

1. **Router: give the server and the TV fixed addresses.** In the Archer C80 web UI, go to **Advanced → Network → DHCP Server → Address Reservation** and reserve an address for the OMV server, so the kids' bookmark keeps working. Reserving one for the TV is also tidy.
2. **TV: turn off "private" or random MAC** if it has that option. The app recognises the TV by its MAC address.
3. In the app, open **Devices → Add device**. Name it, for example "Living room TV", and tick it in the list of devices the router sees, or type its MAC. If the TV can use both Wi-Fi and a network cable, add **both** MACs. Otherwise plugging in a cable gets around the block.
4. **Kids → Add kid:** name, colour, a 4–8 digit PIN, and the daily allowance. That can be the same every day, weekdays/weekend, or per day.
5. **Bedtime:** set the hours when no session can start.
6. On the kids' tablet or phone, open `http://SERVER-IP:8700/` and add it to the home screen ("Add to Home Screen" in the browser's share menu).

## 7. Switch to the real router

Do this when you're ready. Until then, the **Fake router** panel on the admin **Router** page shows what would happen.

1. In the Archer C80 web UI, consider turning on **Local Management via HTTPS** (under System Tools / Administration). Then set `ROUTER_USE_HTTPS=true`.
2. Check **Advanced → Security → Access Control** in the router:
   - If it's in **whitelist** mode, the app won't touch it, and it shows a warning. Switch it to blacklist yourself.
   - If its blacklist already has other devices, the app won't turn Access Control on without your OK. It shows a **Turn on anyway** button on the **Router** page.
3. Change the environment to `ROUTER_MODE=tplink` and `ROUTER_PASSWORD=<router admin password>`, then **Down** and **Up** the compose file. To check the login first without changing anything, run `docker exec screentime screentime router-check`.
4. Check on the **Now** page that there's no red banner. Within a minute the TV should show up on the router's Access Control blacklist, named `screentime: Living room TV`.
5. Test with the TV: press **Unlock** and check it has internet, then press **Lock** and check it doesn't.

**Things to know:**

- **One login at a time.** The router allows only one login to its web page. The app logs in briefly about once a minute, so if you open the router's web page you may get signed out. Press **⏸ Pause router sync** on the **Router** page first. That gives you 15 minutes, and sync resumes by itself afterwards.
- **A video that's already playing can keep playing after a lock.** The router blocks new connections only, so a stream that was running when the TV got locked (time up, bedtime or **Lock**) may continue until the kid leaves it. Nothing new can be started. To be sure, also switch the TV off or turn its Wi-Fi off and on. See *Known limitation* in the README.
- **Unofficial interface.** The app uses an unofficial library to talk to the router. After a router firmware update, check that the Now page has no red banner.

## 8. Backups, updates and troubleshooting

**Backups**

The app backs itself up. Once a day (when it starts, and within an hour after midnight) it saves a copy of the database to `backups/` in the data folder, as `daily-YYYY-MM-DD.db`. It keeps the newest 14; set `BACKUP_KEEP` to change that, or to `0` to turn it off.

- **Copy on demand**, for example before an update. This is safe while the app runs, and these copies are never deleted by the app:
  `docker exec screentime screentime backup`
- **List backups:** `docker exec screentime screentime backup --list`
- **Off the disk.** `backups/` lives on the same disk as the app. Add the screentime data folder to your OMV backup (for example the **Backup** plugin or rsnapshot) so a copy also lands on another disk. Back up the `backups/` folder, not the live `screentime.db`: a copy of the live file taken while the app writes can be incomplete.

What's in the data folder:

| File | What it is |
|---|---|
| `screentime.db` (`-wal`, `-shm`) | everything: kids, devices, sessions, admins, history |
| `backups/` | the copies above |
| `secret_key` | signs login cookies; if lost, everyone just logs in again |

**Restore**

1. Stop the app: **Services → Compose → Files → Down**, or `docker compose down` in the compose folder.
2. Restore a backup (pick a name from the `backups/` folder):
   ```bash
   docker compose run --rm screentime screentime restore daily-2026-12-14.db
   ```
   It checks the backup is intact first, and saves the current database as `before-restore-….db`, so a restore can be undone the same way. It refuses while the app is still running.
3. Start the app: **Up**. Within seconds the router is brought in line with the restored state.

**Restarts**

Nothing is lost on a restart or reboot: everything is saved as it happens. A session that should have ended while the app was down is closed at its planned end, so no time is charged for the downtime, and the router is synced as soon as the app starts. While the app is down the router keeps whatever it had: a TV that was unlocked stays online until the app is back.

**Updates**
- In **Services → Compose → Files**, select the file and click **Pull**, then **Up**.
- Over SSH: `docker compose exec screentime screentime backup && docker compose pull && docker compose up -d` in the compose folder.
- Database changes are applied automatically when the app starts.

**Logs**
- **Services → Compose → Containers → screentime → Logs**, or `docker logs screentime`.

**Troubleshooting**

| Problem | What to check |
|---|---|
| Can't open the page | Is the container running and healthy? Is the right `APP_PORT` in the address? Is a firewall blocking it? |
| "Permission denied" on `/data` in the logs | The data folder's owner must match `PUID:PGID` (step 2). |
| Red "Router not responding" banner | Check `ROUTER_HOST`, the password and the HTTPS setting. Is someone logged in to the router's web page? |
| A kid's PIN is locked | It unlocks after 5 minutes, or set a new PIN on the kid's page. |
| Admin locked out | It unlocks after 5 minutes, or use `reset-password` (step 5). |

**Security**
- Keep the app on your home network only. Don't forward its port on the router.
- The router password lives only in the environment you set in OMV.
