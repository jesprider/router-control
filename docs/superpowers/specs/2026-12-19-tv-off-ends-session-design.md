# Switching the TV off ends the session: design

Date: 2026-12-19
Status: waiting for approval

## Intent and why

Kids who finish early switch the TV off and run away without pressing **Stop**. Their session keeps running, their allowance is used up, and later they complain that their time is gone.

When a paired TV is switched off while its device is open, the app ends the session and locks the device by itself. A kid only pays for the time the TV was on.

## Goals

- TV switched off during a kid's session: the session ends, the unused minutes stay with the kid, the device locks.
- TV switched off during a parent's unlock (all-day or timed): the unlock ends and the device locks.
- A short off/on, a TV restart or a Wi-Fi drop doesn't end anything.

## Non-goals

- A separate "paused" state. Ending the session already keeps the minutes; the kid presses **Start** with their PIN to continue.
- Resuming by itself when the TV is switched on again.
- TVs that aren't paired LG webOS TVs. They work as today.
- A session whose TV is never switched on. Its time runs as today.
- A setting to turn this off.

## Anti-goals

- **Ending a session because the TV hasn't been switched on yet.** Pressing Start first and then switching the TV on is the normal order.
- **Charging a kid for time after the TV went off**, or more than they'd have paid without this feature.
- **Prompts or pop-ups on the TV** caused by watching it.
- **Slowing down the router lock, the warnings or another TV.**

## Constraints

- A locked TV has no address on the home network, so it can only be watched while its device is open. After Start it takes a while to come online.
- A switched-off TV may report standby and stay reachable, report it and disconnect, or just disappear. All three must count as off.
- `aiowebostv` 2.0.3 reports power changes over an open connection (`tv_state.is_on`) and notices a dead connection through its 10 s heartbeat.
- Screen saver and "Screen Off" (sound only) count as **on**. `is_on` already treats them that way.

## Approaches

1. **Stay connected while the device is open (chosen).** The TV reports the switch-off itself, so the time is accurate. Cost: a long-lived connection with reconnecting.
2. Connect and ask every 30 s or so. Simpler, but less accurate, and every check is a full connection to the TV.
3. The router's device list. Works for any TV, but it can lag, is read once a minute, and a TV in standby may stay on it.

Approved in conversation on 2026-12-19, with one change: parent unlocks end too (they were first left out).

## Behaviour

A *window* is a running session or unlock, as in the existing TV code.

1. **Watching starts** when a window opens on a paired TV with a known address, and stops when the window ends. While the TV can't be reached, the app keeps trying, at most about 15 s apart.
2. **Seen on first.** Nothing happens until the TV has been seen on during *this* window. A new window starts afresh, for example when a parent unlocks during a session. If the TV is on at that moment, it counts as seen straight away.
3. **Off** means the TV reports it's off, or the connection is lost and can't be made again.
4. **Wait 1 minute.** If the TV is seen on again within that minute, the window carries on and the time keeps counting as if nothing happened.
5. **Otherwise the window ends**, with the new end reason `tv_off`:
   - The end time is when the TV went off: the moment it reported it, or the last moment the app knew it was on if the connection was just lost (within about 15 s). It's never before the window's start.
   - The device locks on the router straight away. There's no message or switch-off command and no 12 s hold, because the TV is already off.
   - Only the window that was being watched may be ended. If it closed or was replaced meanwhile, nothing happens.
6. **Anything else that ends the window during that minute wins**: Stop, a parent's Lock, time running out, bedtime, midnight. It works as today, so in that case up to a minute after the switch-off can still be counted.

### Parent unlocks

Switching the TV off ends the unlock, including "Unlock for 60 min" and the all-day one. To watch again, a parent unlocks again or a kid starts a session. Bonus minutes and allowances aren't touched.

### Restarts of the app

The app remembers, per TV, which window it saw the TV on in and when it last knew the TV was on. After a restart during an open window:
- TV on: it carries on.
- TV off or unreachable: the 1-minute wait starts at the restart, and the end time is the last moment the TV was known to be on.

### What people see

- **History:** "Stopped watching" or "Unlock ended", with the reason *TV switched off*, done by the system.
- **Kid's screen:** the countdown goes away and the minutes left are correct. The page already refreshes itself every 10 s.
- **Now page:** the device shows as locked. The existing line about the app's last switch-off stays about the app's own switch-offs.

### When the TV can't be watched

- The TV refuses the pairing key: watching stops, the TV shows as *pair again* (as today), and the window carries on to its planned end.
- The TV stays on but loses the network for over a minute: the window ends and the device locks. The same happens if the app's own server loses the network. The kid keeps the minutes since the connection was lost and can start again.
- The router being paused or unreachable makes no difference: the window still ends, and the router catches up later.

## Parts left to the builder

- How watching runs (a thread per open TV, like the existing TV commands, is the natural fit), and the retry timing within the limits above.
- Where the remembered state is stored (new columns on `tvs`, with a migration). Write it every so often, not on every message.
- Keeping the decision rules pure and testable with the fake clock, like `tv/plan.py`, and extending the fake TV so it can be switched on, off and made unreachable.
- `tv_off` must count as "no action" in the at-lock rules, and needs a label in the History page's list of reasons.

## Checks

**Automated**, with the fake TV and fake clock: off for over a minute; off and on within the minute; never switched on; connection lost without a report; end time and remaining minutes; a parent unlock; a window replaced, stopped or timed out during the wait; restart with the TV on and off; pairing key refused; no command sent and no router hold after `tv_off`.

**On the real TV, before merging:**
- Switch it off with the remote during a session: the session ends about a minute later, with the right minutes left, and the TV is locked.
- The same with a parent unlock.
- Off and on again within a minute: the session carries on.
- Start a session with the TV off, then switch it on after two minutes: the session carries on.
- Leave a video playing for 30 minutes, and let the screen saver come on: the session doesn't end early.
- Record how the TV reports the switch-off (standby, disconnect or nothing).

## Docs

README (what happens when the TV is switched off, for kids and parent unlocks) and the LG TV section of the install guide.
