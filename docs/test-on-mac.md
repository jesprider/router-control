# Testing with the real router on your Mac (OrbStack)

Run the app on your Mac against the real Archer C80 before you move it to OMV. Your Mac has to be on the home network (not on a VPN). Everything here runs from the repository folder.

Enforcement only works while the Mac is awake and the container is running. This is for testing, not daily use.

## 1. Settings

```bash
cp .env.example .env && chmod 600 .env
```

Open `.env` in an editor and set:

```
ROUTER_MODE=tplink
ROUTER_HOST=192.168.0.1        # your router's address
ROUTER_USERNAME=admin
ROUTER_PASSWORD=...            # the router's web-page password, no quotes
```

`.env` is in `.gitignore`, so it never gets committed. The app never logs or shows the password.

## 2. Build the image

```bash
docker build -t router-control:local .
```

## 3. Read-only check

This logs in to the router, shows its state and logs out. **It changes nothing.**

```bash
docker run --rm --env-file .env router-control:local screentime router-check
```

You should see the Access Control state, the current blacklist and the devices connected right now. Find your TV's MAC address in that list. If you're logged in to the router's web page at the same time, it will sign you out. That's the router's one-login limit.

If it fails, the error message never contains your password, so it's safe to share.

## 4. Run the app

```bash
mkdir -p data && docker run -d --name screentime -p 8700:8080 --env-file .env -v "$PWD/data:/data" --user "$(id -u):$(id -g)" router-control:local
```

```bash
docker exec -it screentime screentime create-admin <your-name>
```

Open http://localhost:8700/admin. Other devices on your network can reach it at `http://<your-Mac's-IP>:8700`.

**What the app changes on the router.** On its first sync, if Access Control is off and the blacklist is empty, the app turns Access Control on in **blacklist** mode. With an empty blacklist, nothing gets blocked. If there are already devices on the blacklist, it waits and shows **Turn on anyway** on the admin **Router** page. If Access Control is in whitelist mode, the app changes nothing.

## 5. Try it with one device

Use your phone for the first test, not the TV, so a mistake costs nothing.

1. **Devices → Add device:** tick it in the list of devices the router sees. Within a minute the router's Access Control blacklist should show `screentime: <name>`, and the device loses internet.
2. **Kids → Add kid**, then on the kids' page (http://localhost:8700/) start a session on that device. Internet should come back within a few seconds.
3. **Stop**, or let a short allowance run out. The device should go back on the blacklist.
4. On the admin **Now** page, test **Unlock** and **Lock**.

To look at the router's web page while the app runs, press **⏸ Pause router sync** on the admin **Router** page first. Otherwise each sign-in kicks the other out.

## 6. Stop and clean up

To give the router back as it was, **delete the device in the app first**. The app takes it off the blacklist, unless it was already blocked before you added it. Check the router's blacklist entry is gone (a few seconds), then:

```bash
docker rm -f screentime
```

Access Control stays on with whatever blacklist is left. If you want it off, turn it off in the router's web page.

To move to OMV later and keep your kids, admins and history, copy the `data` folder into the OMV data folder before the first start there.

## Backups

The app saves a daily copy to `data/backups/` by itself. To make one now, or to restore:

```bash
docker exec screentime screentime backup
```

```bash
docker stop screentime && docker run --rm -v "$PWD/data:/data" --user "$(id -u):$(id -g)" router-control:local screentime restore <name-from-data/backups> && docker start screentime
```

## Logs

```bash
docker logs -f screentime
```
