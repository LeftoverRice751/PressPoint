# Realtime: operating the CMS live updates

How the editor dashboard, the admin console and the super admin console see
each other's changes without a reload. For the design, see
`app/services/DashboardBroadcast.py` (server) and
`resources/js/dashboard-realtime.js` / `resources/js/dashboard-live.js` (client).

## What talks to what

```
 editor saves ──> gunicorn ──(REST, off-thread)──> Pusher (hosted, cluster from .env)
                                                     │
 browser <──────────── wss:// directly to Pusher ────┘   event: {"sections": [...]}
    │
    └──> Cloudflare -> nginx -> gunicorn
           POST /gears/realtime/auth             (sign a private-channel subscription)
           GET  /gears/dashboard/fragment/<name> (fetch the fresh rows: role-checked)
           GET  /gears/dashboard/stamps          (catch-up poll: 60s connected, 20s not)
```

Two consequences for operations:

* **The WebSocket does not pass through Cloudflare or nginx** while
  `PUSHER_HOST` is empty, which is the current production setting
  (`PUSHER_CLUSTER="ap1"`, hosted pusher.com). nginx needs no WebSocket
  location and the CSP already allows `wss://*.pusher.com`. The design doc's
  Soketi-on-6001 setup (`docs/superpowers/specs/2026-09-10-…`) was never
  deployed: there is no binary, unit, nginx location or npm package for it.
* **Everything that carries data still goes through our stack.** The event is
  only a list of section names. The rows come from the fragment route, which
  re-checks the caller's role (`DashboardController.SECTION_ROLES`).

## Channels

| Channel | Who may subscribe (checked in `DashboardBroadcast.may_subscribe`) |
|---|---|
| `private-gears-staff` | any signed-in account (the editor dashboard's sections) |
| `private-gears-admin` | role exactly `admin` (review queue, admin tiles, editor list) |
| `private-gears-superadmin` | role exactly `superadmin` (super admin tiles, account list) |
| `private-user-<id>` | only that account (its post library, its bell) |

**Never mount Masonite's `Broadcast.routes()`.** Its
`BroadcastingController.authorize` signs any channel for anyone. A test
fails if it appears in `routes/`.

## Health checks

There are three of them, and each proves something different.

1. **Broker reachable from the server:** `GET /gears/realtime/health`, signed in as an admin or super admin.
   - The server makes one signed REST call to the broker (`channels_info`), which proves the credentials and the outbound path.
   - It always answers 200, so "broker down" is distinguishable from "app down".
   - It returns `{configured, broker, reachable, latency_ms, channels, error}`, where `channels` is a count only and `error` is an exception class plus an HTTP status, never a URL or key.
   - Hosted Pusher has no local process to probe. For a self-hosted server, verify the health URL against the installed version's own documentation before relying on it; none is assumed here.
2. **A browser can connect, subscribe and receive:** in the browser console on any dashboard, run `await DashboardLive.selfTest()`.
   - The server sends a nonce to the caller's own `private-user-<id>` channel, and the promise resolves when it arrives over the socket.
   - `{ok: true, ms: …}` means the TLS WebSocket, the authorized subscription and delivery all work.
   - The report also lists each channel and whether its subscription succeeded.
3. **The page's own view:** the admin console and the super admin overview show a one-line status: "Live updates: connected", "reconnecting", or "off". `DashboardLive.status()` returns the same value.

## Deploying

There are no migrations, no nginx change and no new service.

1. Confirm in the Pusher dashboard that the app in `.env` is the production app, on the cluster `.env` names. Leave **client events off**: nothing here sends them, and with them on, any subscriber could publish to a private channel.
2. Deploy the code, then build the assets under Node 18:
   `export PATH="$HOME/.nvm/versions/node/v18.20.8/bin:$PATH" && npm run prod`
   On this host the build is live the moment it finishes, because nginx serves `storage/compiled`.
3. Restart gunicorn: `./lyn.sh`. The view global `realtime_config()` and the new routes exist only after a restart. Until then, new templates would call a function the running workers don't have, so build and restart together.

## Verifying in production (through Cloudflare)

Use three accounts: an editor, an admin and a super admin. Open each in its own tab slot, or in its own browser.

1. **Broker:** as an admin, open `https://presspoint-gears.me/gears/realtime/health`.
   - Expect `"reachable": true`.
   - With curl, use "Copy as cURL" from devtools so the session cookie and the `u=` slot come along.
2. **Socket, per role:** open devtools → Network → WS on `/gears/dashboard` (editor), `/users` (admin) and `/auth/super_admin` (super admin).
   - Expect a `wss://ws-<cluster>.pusher.com/app/<key>` connection.
   - Expect a `pusher:subscription_succeeded` frame for each channel in the shell's `data-realtime-channels`.
   - In the Network tab, each `POST /gears/realtime/auth` should be 200.
3. **Authorization refusal:** in the editor tab's console, run
   `fetch('/gears/realtime/auth', {method: 'POST', headers: {'X-CSRF-TOKEN': document.querySelector('meta[name=csrf-token]').content, 'Content-Type': 'application/x-www-form-urlencoded'}, body: 'socket_id=1.1&channel_name=private-gears-admin'}).then(r => r.status)`.
   Expect `403`.
4. **End to end:** run `await DashboardLive.selfTest()` in each tab and expect `ok: true`.
5. **Real change:**
   - The editor submits a post for review. Within about a second, the admin's review queue and tiles update, and Network shows `GET /gears/dashboard/fragment/review` returning 200.
   - The admin approves it. The editor's post library and bell update.
   - The super admin creates an admin account. The super admin's account list and tiles update, and so does an open admin console's tiles.
6. **Busy panels are not clobbered:** start typing in an editor-dashboard form, and have someone else save in that panel. Nothing is swapped while the field has focus; the refresh lands after you leave the field.
7. **Fallback:** block `js.pusher.com` or go offline briefly.
   - The status line reads "reconnecting", and changes still appear within 20s.
   - On reconnect, a catch-up poll runs at once.

## Rollback

* **Fast, no code change:** set `DASHBOARD_REALTIME_ENABLED=false` in `.env` and restart gunicorn (`./lyn.sh`). Pages render without realtime settings and the dashboards poll every 20s, as they did before. The kiosk's channels are unaffected.
* **Full:** revert the commit, run `npm run prod` under Node 18, and restart gunicorn.
* Either way, a broker outage never needs a rollback. Delivery is best-effort, off the request thread, with a 3s timeout, and a failure is logged as `DashboardBroadcast: delivery to <channels> failed (<ExceptionClass>, HTTP <status>)`, never with the request URL.

## Limits worth knowing

* Each open staff tab holds one Pusher connection, on top of the kiosks. Check the Pusher plan's connection and message limits against the size of the newsroom.
* `POST /gears/realtime/auth` and `/self-test` share the `realtime-auth` throttle bucket: 120 per minute per client address, and the campus NAT counts as one address.
* Stamps are `count:max(updated_at)` at one-second resolution. Events therefore force a refresh of the sections they name rather than comparing stamps. The poll alone can miss a second edit made in the same second as the first, until something else moves that section.
