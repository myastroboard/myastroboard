# MyAstroBoard - Notifications

Browser and push notification system for time-critical astrophotography events.

---

## Using notifications

1. Open **My settings -> Notifications** and click **Enable notifications**; the browser asks for
   permission.
2. Turn on the alerts you want, with how long before the event each one fires (and the Kp
   threshold for aurorae). The [triggers](#trigger-ids) cover your Plan My Night session, ISS and
   CSS transits, eclipses, nightfall, aurorae and multi-day events such as meteor showers. Two are off until
   you turn them on: the best night of the week, and remarkable events such as a planet hidden by the Moon.
3. With several locations, alerts can be muted per location.
4. **Test** sends a real push through the server.

Each browser or device subscribes on its own and keeps receiving alerts when the tab is closed.
Signing out stops them in that browser; they come back by themselves when you sign in there again.
On a browser used by several members, each one enables notifications for their own account, and only
those of the member signed in are shown. Removing this browser from the list of devices turns them
off here until you enable them again.

Notifications need a secure address (HTTPS or `localhost`) and do not work in the Home Assistant
sidebar panel; see [Where notifications are available](#where-notifications-are-available), and
[MOBILE.md](MOBILE.md) for phones and iOS.

---

## Trigger IDs

| ID | Event | Default lead | Module (`_check_*` fn) |
|----|-------|-------------|----------------------|
| `N1` | Plan My Night session starts | 15 min | `plan_my_night.js` / `utils/push_scheduler.py` |
| `N2` | Plan My Night: next target | 5 min | `plan_my_night.js` / `utils/push_scheduler.py` |
| `N3` | ISS solar or lunar transit | 10 min | `orbital_stations.js` / `utils/push_scheduler.py` |
| `N4` | Lunar eclipse totality | 30 min | `events_alerts.js` / `utils/push_scheduler.py` |
| `N5` | Solar eclipse maximum | 30 min | `events_alerts.js` / `utils/push_scheduler.py` |
| `N6` | Astronomical darkness begins | 20 min | `sun.js` / `utils/push_scheduler.py` |
| `N7` | Aurora: Kp index ≥ threshold | immediate | `aurora.js` / `utils/push_scheduler.py` |
| `N8` | CSS (China Space Station) solar or lunar transit | 10 min | `orbital_stations.js` / `utils/push_scheduler.py` |
| `N9` | Solar-system event peak (meteor shower, comet visibility window) | 2 days | `events_alerts.js` / `utils/push_scheduler.py` |
| `N10` | Best night of the week ahead (**off by default**) | days ahead, by day | `week_outlook.js` / `utils/push_scheduler.py` |
| `N11` | Remarkable sky event: close conjunction, planet or bright star hidden by the Moon, Lunar X and V (**off by default**) | 12 hours | `events_alerts.js` / `utils/push_scheduler.py` |
| `N12` | New supernova or nova observable tonight (**off by default**) | none, by day | `transients.js` / `utils/push_scheduler.py` |

IDs are defined as `NOTIF_TRIGGERS` constants in `static/js/notifications.js` and referenced by string in `utils/push_scheduler.py`. (`N8` mirrors `N3` for the CSS station.)

`N9` is unlike every other trigger: its source events (from `solar_system_events` cache) carry a `start_time`..`end_time` span of several days around `peak_time`, rather than being a single instant. It still follows the same "notify N before peak" shape as N1-N8, just with a day-granularity lead time (stored in the same `lead_minutes` preference field, as day-equivalent minutes - e.g. 2 days = 2880) instead of a minutes one. Events whose window is ≤36h (eclipses, transits - already covered by their own dedicated triggers) are skipped by `_N9_MIN_WINDOW_SECONDS` so N9 only fires for genuinely multi-day events.

The countdown in the body is a **calendar-day** difference computed in the observing site's timezone (`_n9_days_until`, mirroring `EventsAggregator.days_until_event`), not a rounded duration - a peak 11h away that lands after local midnight reads *tomorrow*, not *in 0 days*. Days 0 and 1 use their own i18n keys (`push_n9_body_today` / `push_n9_body_tomorrow`, and `notifications.n9_body_today` / `_tomorrow` client-side); `push_n9_body` with `{days}` covers 2+, which keeps the plural correct in every language.

`N10` is planning news rather than an event about to happen, which makes it the only trigger without a lead time. Like `N11`, it is **opt-in**. It names the best night of the [week outlook](ASTROPHOTOGRAPHY.md#week-outlook-weatherweek_outlookpy) ("Thursday night: the best conditions in sight, score 8.2/10..."), and says so when that night is still a trend.

- The forecast is renewed every three hours and the best night moves with it. An announced night therefore **stands until it is over or its forecast is no longer good**; only then is another one announced, and never more than once in 20 hours. The rule for a good night is the `good` field `week_outlook.current_outlook()` puts on each night, which the server and the browser both read.
- It is only sent between 9:00 and 21:00, on the clock of the observing site.

`N11` announces the few events a year worth planning an evening for. It reads the `remarkable` field of the events of the `planetary_events` and `special_phenomena` caches ([which ones are](ASTROPHOTOGRAPHY.md#conjunctions-and-occultations-astroweatherclose_approachespy)), and only those the observing site can see.

- The lead time counts from the **moment to look**: the best view of a pair, the first visible contact of an occultation, the best moment of the Lunar X. The message gives that time and the altitude. The lead is 1 to 24 hours (12 by default, so that an event before dawn is announced the evening before).
- Each event is announced once, even when a new calculation moves its time by a few minutes.

`N12` tells about a [new supernova or nova](SKYTONIGHT.md#new-supernovae-and-novae). The row only exists once the administrator has turned the list on.

- The object must be identified (not just "something new"), observable tonight, and at least as bright as the limit the user chose (`magnitude_limit`, 9 to 16, 13 by default) **when it was found**. One in a nearby galaxy goes past that limit, and the message says so: it may get much brighter.
- It is news for three days after the object was announced, or after a spectrum told what it is. Each object is announced once, for the first of the user's locations that can see it, between 9:00 and 21:00 there.

### Multi-location behavior

- Location-scoped triggers (N3-N11; `N12` goes through the locations until one sees the object) are evaluated **once per (user, attributed location)** pair, reading each location's own cache slots. Plan triggers (N1/N2) stay per-plan - a plan is pinned to its own location.
- When a user has **more than one** attributed location, the message body carries the location name (i18n key `push_location_suffix`, e.g. *"... at Dark Sky Site"*). Single-location users see messages exactly as before.
- Per-location mute: `preferences.notifications.disabled_location_ids` (edited in My settings -> Notifications, only visible with >1 attributed location) removes a location from all trigger evaluation for that user.
- Deduplication keys are per location (`<trigger>@<location_id>`), so the same event at two sites notifies once per site.

See [LOCATIONS.md](LOCATIONS.md) for the full multi-location model.

---

## Architecture overview

Three layers, each built on the previous one:

### Phase A - Browser Notification API
- `notifications.js` - `NotificationManager` singleton + `startNotificationPoller()` (5 min interval)
- Notifications fire when the tab is open; poller runs regardless of which tab is active
- **Fallback only when push is active**: if this device has a live Web Push subscription, the
  server-side scheduler (Phase C) already delivers every trigger, so the in-app poller and
  `notificationManager.notify()` both bail out (`hasActivePushSubscription()`). Without that
  gate each alert fired twice - once locally, once from the service-worker `push` handler.
  Phase A stays active for devices with no working push (plain browser tab, push unsupported,
  endpoint purged server-side).

### Phase B - Settings UI
- My settings -> Notifications sub-tab (N1-N12 toggles, lead times, Kp threshold, magnitude limit, test button)
- Preferences stored server-side on the account under `preferences.notifications`

### Phase C - Web Push
- Notifications fire even when the app tab is closed
- VAPID key pair persisted in the database (setting `vapid`, generated once on first startup)
- Push subscriptions stored per-user on the account under `push_subscriptions[]`
- Background scheduler (`utils/push_scheduler.py`) evaluates triggers every 5 minutes

### Where notifications are available

| Access | In-app (Phase A) | Web Push (Phase C) |
|---|---|---|
| HTTPS (reverse proxy) or `localhost` | Yes | Yes |
| Plain HTTP (e.g. `http://192.168.1.10:5000`) | No | No |
| Under a sub-path, e.g. the Home Assistant sidebar panel (ingress) | No | No |

- **Plain HTTP**: browsers only expose notifications and service workers in a secure context.
  The settings page shows `settings.notifications_insecure_context`.
- **Sub-path / HA ingress**: `sw.js` and its cache list are root-scoped, and the ingress panel is
  a frame inside Home Assistant that cannot be installed. `pwa.js` skips the service worker,
  `notificationManager.isSupported` is false, and the settings page shows
  `settings.notifications_subpath`. Preferences saved there still reach the server and apply to
  the user's devices subscribed from the direct address. HA users get alerts through the MQTT
  connector plus a Home Assistant automation (see [HOME_ASSISTANT.md](HOME_ASSISTANT.md)).

---

## Background poller (Phase A)

`startNotificationPoller()` starts a `setInterval` every 5 minutes after app init (`app.js -> initializeApp()`). It fetches minimal API data for each enabled trigger and calls the same `_check*` functions defined in each feature module.

```javascript
// Called automatically - no manual invocation needed
startNotificationPoller();  // wired in app.js initializeApp()
stopNotificationPoller();   // available but not normally called
```

The `_check*` functions are defined at the bottom of their respective feature modules and are global-scope functions callable from anywhere.

---

## Web Push (Phase C)

### iOS requirements

Web Push on iOS requires **Safari 16.4+** and the app must be **installed as a PWA** (Add to Home Screen). Push is not delivered to a regular Safari browser tab.

The VAPID contact email must be set to a real email address. Apple APNs silently rejects pushes when the VAPID `sub` claim contains an invalid domain (e.g. `.local`). Set it in **App settings -> Network -> Notifications** in the admin UI.

The in-app **Test** button calls `POST /api/push/test`, which sends a real server-side push through the full VAPID -> push service -> service worker pipeline. On iOS, background the app immediately after tapping to see the notification appear.

### VAPID keys

Generated once on first startup by `push_manager.load_or_generate_vapid_keys()` and saved in the database (setting `vapid`):

```json
{ "private_key": "<43-char base64url raw EC scalar>", "public_key": "<87-char base64url uncompressed point>" }
```

The private key is stored as a raw base64url-encoded 32-byte EC scalar (the format expected by `py_vapid.Vapid.from_string()`). PEM format is **not** used - older keys containing `-----BEGIN ... KEY-----` are automatically migrated to the correct format on startup.

**Never delete or regenerate the VAPID keys** - doing so invalidates all existing push subscriptions. `_subscribeToPush()` detects VAPID key rotation via `PushSubscription.options.applicationServerKey` comparison and forces a transparent re-subscribe if the key changed.

### Push subscription flow

1. User clicks "Enable notifications" -> `requestPermission()` granted; the browser remembers the account in
   `localStorage` (`myastroboard_push_accounts`), as its permission is given to the site and not to an account
2. `_subscribeToPush()` fetches `GET /api/push/vapid-public-key`
3. Browser calls `pushManager.subscribe({ applicationServerKey: publicKey })`
4. Subscription POSTed to `POST /api/push/subscribe`
5. Stored under the user's `push_subscriptions[]` on their account, with the session it was sent from

A browser shows whatever is sent to its subscription, whoever is signed in there. So a subscription belongs to one
account and one session:

- it is removed with [its session](AUTHENTICATION.md#when-sessions-end): at sign-out, or with all those of the account
  after a new password, for example. The page also drops it in the browser at sign-out;
- registering it for an account takes it away from the account that had it, when its member did not sign out;
- a session has one: another one registered from it takes its place;
- steps 2 to 5 run again at each page load for an account that enabled notifications in this browser
  (`registerPushIfGranted()`). For any other account, a subscription left there is removed.

A session that ended without a sign-out (the browser was closed, the cookie expired) keeps its subscription: the alerts
are meant to arrive with MyAstroBoard closed.

An account keeps its 10 most recent devices (`MAX_SUBSCRIPTIONS` in `utils/push_subscriptions.py`): one more replaces
the oldest, which registers again the next time it opens MyAstroBoard.

### Push services

The browser chooses the address its alerts are sent to, on the push service of its vendor. MyAstroBoard stores and uses
the addresses of these services only (`PUSH_SERVICES` in `utils/push_subscriptions.py`), and follows no redirect:

| `provider` | Browsers | Hosts (sub-domains included) |
|---|---|---|
| `apple` | Safari, and every browser on iOS | `push.apple.com` |
| `google` | Chrome and the other Chromium browsers | `fcm.googleapis.com`, `android.googleapis.com`, `jmt17.google.com` |
| `microsoft` | Edge | `notify.windows.com` |
| `mozilla` | Firefox | `push.services.mozilla.com` |

With any other service (a self-hosted one, for example) `POST /api/push/subscribe` answers `400`; the browser then drops
the subscription and shows the in-app alerts instead, while a tab is open. A subscription that an older version stored
for such a service is removed at its next delivery, like any dead one.

### Deliveries

A device is removed when its push service says that the subscription is no longer valid. When the service is down, slow or
asks to wait, the device stays, and an alert that reached none of the devices is tried again at the next cycle.

Alerts are sent one after the other, so waiting is limited (`utils/push_manager.py`): about 15 seconds for a delivery, no
new delivery in the cycle for an account that already took 20 seconds, and a host that does not answer is left out until
the next cycle.

### API routes

| Method | Route | Auth | Description |
|--------|-------|------|-------------|
| `GET` | `/api/push/vapid-public-key` | Public | Returns base64url public key for `applicationServerKey` |
| `GET` | `/api/push/vapid-config-status` | Public | Returns whether the VAPID contact email (set in admin UI) is correctly configured |
| `POST` | `/api/push/subscribe` | `@login_required` | Stores subscription (deduplicates by endpoint). Needs the endpoint of a [known push service](#push-services) and the `p256dh` and `auth` keys, as `PushSubscription.toJSON()` gives them; `400` otherwise. The browser then gets the alerts of this account only. With `"renewal": true` (sent by the service worker), it only replaces the subscription this session had. `409` when there is none to replace, or when the session has ended |
| `DELETE` | `/api/push/unsubscribe` | `@login_required` | Removes the subscription of a browser by its endpoint, whichever account it was registered for |
| `GET`  | `/api/push/subscriptions` | `@login_required` | Lists subscriptions for the current user. Returns `{"subscriptions": [{index, provider, created_at, endpoint_tail}]}`. `provider` is one of `apple`, `google`, `microsoft`, `mozilla`, or `other` for an older subscription to an unknown service. Full endpoints are not exposed - only the last 20 chars as `endpoint_tail`. |
| `DELETE` | `/api/push/subscriptions` | `@login_required` | Removes **all** server-side subscriptions for the current user. The UI also calls `pushManager.getSubscription().unsubscribe()` to clean the browser side. Returns `{"removed": N}`. |
| `POST` | `/api/push/test` | `@login_required` | Sends a generic test push to all subscriptions; removes dead endpoints. Returns `{"delivered": N, "total": N, "cleaned": N}`, or `429` while another test of the account is running |
| `POST` | `/api/push/test/<trigger_id>` | `@login_required` | Fires a realistic test push for a specific trigger (`N1`-`N12`) with hardcoded sample data, bypassing all condition/cooldown checks. Useful for end-to-end validation. Returns `{"trigger", "delivered", "total", "title", "body"}`. Fire all from console: `['N1','N2','N3','N4','N5','N6','N7','N8','N9','N10','N11','N12'].forEach((n,i) => setTimeout(() => fetch('/api/push/test/'+n,{method:'POST'}).then(r=>r.json()).then(d=>console.log(n,d)), i*2000))` |

### User model

`push_subscriptions` is a top-level field on the user object (not inside `preferences`):

```json
{
  "user_id": "...",
  "preferences": { ... },
  "push_subscriptions": [
    { "endpoint": "https://fcm.googleapis.com/...", "keys": { "p256dh": "...", "auth": "..." }, "created_at": "...", "session_id": "..." }
  ]
}
```

### Push scheduler (`utils/push_scheduler.py`)

Daemon thread started at app startup. Polls every 5 minutes, and every minute while any user's Plan My Night is running or starts within 30 minutes (so N1/N2 fire on time):

- Loads cached data once per cycle (aurora, sun, ISS, CSS, solar/lunar eclipse, solar system events)
- Loads per-user plan data via `get_plan_with_timeline()`
- Skips users with no push subscriptions or notifications disabled
- Evaluates each account on its own: an error in one is logged and the cycle goes on with the others
- Notification title/body are translated using the user's `preferences.language` field via `i18n_utils.get_translated_message()` (keys: `settings.push_n*`)
- Sends push via `push_manager.DeliveryRound`, one per cycle (pywebpush, see [Deliveries](#deliveries))
- Dead subscriptions are automatically removed
- In-memory cooldowns reset on server restart (acceptable: worst case one duplicate per restart)

### sw.js handlers

```javascript
// push - fires when server sends a push
self.addEventListener('push', event => { ... showNotification() ... });

// notificationclick - focuses app window and navigates to data.url
self.addEventListener('notificationclick', event => { ... });

// pushsubscriptionchange - the browser replaced its subscription: sends the new one as a renewal
self.addEventListener('pushsubscriptionchange', event => { ... });
```

### Push payload shape

```json
{
  "title": "Plan My Night",
  "body": "Your session starts in 14 min",
  "icon": "/static/ico/android/launchericon-192x192.png",
  "badge": "/static/ico/android/launchericon-72x72.png",
  "tag": "N1-20260529",
  "data": { "url": "/#skytonight/plan-my-night" }
}
```

`icon` is the logo of the instance (`/instance/icon-192.png?v=...`) when it has one
([CONFIGURATION.md](CONFIGURATION.md#instance-identity)).

---

## Settings UI elements

| ID | Type | Role |
|----|------|------|
| `#notif-permission-banner` | `div.alert` | Permission state + push status (two lines when granted) |
| `#notif-enable-btn` | `button.btn-warning` | Calls `requestPermission()` + `_turnPushOn()`; hidden when denied, and when this account already enabled notifications in this browser |
| `#notif-master-toggle` | `input[checkbox]` | Master enable/disable |
| `#notif-trigger-N1` ... `#notif-trigger-N12` | `input[checkbox]` | Per-trigger toggle |
| `#notif-lead-N1` ... `#notif-lead-N6`, `#notif-lead-N8`, `#notif-lead-N9`, `#notif-lead-N11` | `select` | Lead time (minutes for N1-N6/N8; days for N9 and hours for N11, both stored in minutes) |
| `#notif-kp-threshold` | `select` | Kp threshold (N7 only) |
| `#notif-magnitude-limit` | `select` | Faintest magnitude at discovery (N12 only) |
| `#notif-save-btn` | `button.btn-primary` | Async save to server |
| `#notif-test-btn` | `button.btn-outline-secondary` | Fires a sample notification |
| `#notif-save-message` | `div.alert` | Feedback (auto-hides after 3 s) |

---

## NotificationManager API

`notificationManager` is a global singleton available after `notifications.js` loads.

### Permission

```javascript
notificationManager.isSupported       // boolean
notificationManager.permission        // 'default' | 'granted' | 'denied' | 'unsupported'
notificationManager.canNotify()       // true if granted AND master toggle enabled

const granted = await notificationManager.requestPermission();
// Also calls _turnPushOn() automatically on grant
```

### Preferences

Stored server-side on the account under `preferences.notifications`. Read via `window.myastroboardUserPreferences.notifications`.

```javascript
const prefs = notificationManager.getPrefs();
// {
//   enabled: true,
//   permission_asked: false,
//   triggers: {
//     N1: { enabled: true, lead_minutes: 15 },
//     ...
//     N7: { enabled: true, kp_threshold: 6 },
//     N9: { enabled: true, lead_minutes: 2880 }, // day-equivalent minutes (2 days)
//     N10: { enabled: false },
//     N11: { enabled: false, lead_minutes: 720 },
//     N12: { enabled: false, magnitude_limit: 13 }
//   }
// }

await notificationManager.savePrefs(prefs); // async - POSTs to /api/auth/preferences
notificationManager.isTriggerEnabled('N7')
notificationManager.getLeadMinutes('N1')
notificationManager.getKpThreshold()
notificationManager.getMagnitudeLimit()
```

### Deduplication

In-memory, resets on page reload. The background poller uses server-side cooldowns in `utils/push_scheduler.py`.

```javascript
if (notificationManager.wasRecentlyNotified('N7', 30 * 60 * 1000)) return;
notificationManager.markNotified('N7'); // called automatically by notify()
```

### Firing a notification (Phase A - tab open)

```javascript
await notificationManager.notify(
    'N7',
    i18n.t('notifications.n7_title'),
    i18n.t('notifications.n7_body', { kp: '6.0', visibility: 'Good' }),
    { url: '#forecast-astro/aurora' }
);
```

`notify()` resolves to `false` without showing anything when this device has an active Web Push
subscription - the server-side scheduler owns delivery in that case (see Phase A note above).
`_check*` functions can still call it unconditionally; the gate lives in one place.

---

## Files

| File | Role |
|------|------|
| `static/js/notifications.js` | `NotificationManager`, settings UI, background poller, Web Push subscription |
| `backend/utils/push_manager.py` | VAPID key generation/persistence, `send_push()` wrapper around pywebpush |
| `backend/utils/push_scheduler.py` | Background thread; evaluates N1-N12 server-side every 5 min (every minute while a user's Plan My Night is running or starts within 30 min); sends push |
| `templates/tabs/my_settings/notifications.html` | Notifications sub-tab (My settings -> Notifications) |
| `static/sw.js` | `push`, `notificationclick` + `pushsubscriptionchange` event listeners |
| `static/i18n/*.json` | `notifications.*` namespace (N1-N9 titles/bodies), `settings.notifications_*`, `settings.push_n*` (server messages, and N10, N11 and N12 in the browser), `week_outlook.night_names.*` |
| database setting `vapid` | Generated VAPID key pair - **never delete or regenerate** (invalidates all subscriptions) |

---

## Adding a new trigger

1. Add the ID to `NOTIF_TRIGGERS` in `notifications.js`
2. Add default prefs to `_NOTIF_DEFAULTS.triggers` in `notifications.js`
3. Add a row to `#notif-triggers-list` in `templates/tabs/my_settings/notifications.html`
4. Add `notifications.nX_title` and `notifications.nX_body` keys to all 7 i18n files
5. Add the browser-side check function in the feature's JS module (like `_checkAuroraN7()` in
   `aurora.js`), used by the in-app poller when Web Push is off
6. Add the poller call in `_runNotificationChecks()` in `notifications.js`
7. Add the server-side `_check_nX_...()` function in `utils/push_scheduler.py`
8. Update the trigger table in this document

---

## i18n namespaces

| Namespace | Content |
|-----------|---------|
| `settings.notifications_*` | UI strings: banner text, button labels, toggle labels, trigger labels |
| `notifications.nX_title` / `notifications.nX_body` | Notification payload strings (title + body with `{placeholder}`) |

Keys in `notifications` namespace are ordered N1->N7 per trigger, `_title` before `_body`.
