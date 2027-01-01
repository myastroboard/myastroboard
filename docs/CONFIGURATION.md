# Configuration

MyAstroBoard stores its runtime configuration in its database (`data/myastroboard.db`, see [DATABASE.md](DATABASE.md)); `/api/config/export` downloads it as `config.json`. All settings are managed through the **App settings** tab (admin only) in the UI or via the `/api/config` endpoint.

---

## App settings tab layout

| Sub-tab | Content |
|---------|---------|
| **Locations** | Location presets: coordinates, timezone, sky quality, horizon profile, user attribution (see [LOCATIONS.md](LOCATIONS.md)) |
| **SkyTonight** | Observability constraints, *Run SkyTonight now*, supernovae and novae (see [SKYTONIGHT.md](SKYTONIGHT.md)) |
| **Identity & sharing** | [Instance identity](#instance-identity), Astrodex and Community sharing, public pages, privacy & search engines |
| **Network** | Reverse proxy and external base URL, contact email of the push notifications, [MQTT connections](#mqtt-connections) |
| **Connectors** | External tool connectors (AllSky, etc.) |
| **Logs** | Live log viewer, the last SkyTonight calculation log, log levels and retention, log export |
| **Users** | User management, trusted networks and two-factor authentication policy (admin only) |
| **Metrics** | Scheduler and cache performance dashboard |
| **Backup / Restore** | Download and restore backup archives, 1.7 upgrade archive |

---

## Locations (multi-location profiles)

Since v1.2, the configuration holds an admin-managed `locations` list (up to `MAX_LOCATIONS = 5` presets) instead of a single `location` object. At least one preset is **required** before most calculations can run; editing a preset's coordinates resets only that preset's caches.

Full reference - data model, attribution, per-user default/active location, rate-limit analysis behind the cap: **[LOCATIONS.md](LOCATIONS.md)**.

Each preset carries:

| Field | Description | Default |
|-------|-------------|---------|
| `id` | Server-generated uuid4, immutable | - |
| `name` | Human-readable site name | `"Paris"` |
| `latitude` | Decimal degrees, −90 to +90 | `48.866669` |
| `longitude` | Decimal degrees, −180 to +180 | `2.33333` |
| `elevation` | Altitude above sea level in metres | `35` |
| `timezone` | IANA timezone string (e.g. `Europe/Paris`) | `"Europe/Paris"` |
| `bortle` / `sqm` | Sky quality (see below) | `null` |
| `horizon_profile` | Per-preset horizon mask (see below) | `[]` |
| `is_install_default` | Exactly one preset carries `true` | first preset |

The timezone field determines how all local times (moonrise, sunset, event times...) are displayed throughout the app for users observing from that preset. `GET /api/timezones` returns all valid IANA timezone strings for the dropdown.

A coordinate converter is available at `POST /api/convert-coordinates` to translate between decimal degrees and DMS (degrees/minutes/seconds).

Legacy single-location configs are migrated automatically on first load after upgrade (the old `location` key and the old global horizon profile move onto the first preset - zero manual action required).

### Sky quality (light pollution)

Set per location preset:

| Field | Description |
|-------|-------------|
| `bortle` | Bortle class 1-9 (optional). Determines the SQM midpoint estimate. |
| `sqm` | Sky Quality Meter reading in mag/arcsec² (optional, overrides Bortle midpoint). |

See [SKYTONIGHT.md - Light Pollution Integration](SKYTONIGHT.md) for how these values affect AstroScore.

---

## SkyTonight constraints

These values live under `skytonight.constraints` in the configuration. They define which objects are considered observable. All constraints are always active.

| Parameter | Default | Description |
|-----------|---------|-------------|
| `altitude_constraint_min` | 30° | Minimum target altitude above the horizon |
| `altitude_constraint_max` | 80° | Maximum target altitude (avoids zenith blind spot for some mounts) |
| `airmass_constraint` | 2.0 | Maximum airmass (≈ 30°+ elevation) |
| `size_constraint_min` | 0 arcmin | Minimum angular size for DSOs (0 = no lower limit) |
| `size_constraint_max` | 300 arcmin | Maximum angular size |
| `moon_separation_min` | 45° | Minimum angular distance from the Moon |
| `moon_separation_use_illumination` | `true` | When `true`, overrides `moon_separation_min` with Moon illumination % -> degrees (e.g. 60 % full Moon -> 60° separation required) |
| `fraction_of_time_observable_threshold` | 0.50 | DSOs must be within all constraints for ≥ 50 % of the night, or for at least 1 hour, to appear in results |
| `north_to_east_ccw` | `false` | Azimuth convention: `false` = clockwise from North (standard); `true` = counter-clockwise |

---

## Custom horizon profile

Since v1.2 the horizon profile is a **per-location preset field** (`locations[].horizon_profile`, edited in the location's edit modal) instead of the former global `skytonight.constraints.horizon_profile`. It stores an array of `[azimuth, altitude]` pairs that describe the site's local horizon mask - mountains, buildings, or trees that block the view at specific azimuths.

```json
"horizon_profile": [
  [0, 5],
  [45, 15],
  [90, 8],
  [180, 2],
  [270, 6],
  [315, 10]
]
```

SkyTonight evaluates each target against the horizon profile: if the object's altitude at a given azimuth is below the profile altitude for that direction, it counts as blocked. Targets are scored only during the fraction of time they clear both the global `altitude_constraint_min` and the horizon profile.

The profile is set in **App settings -> Locations -> (edit a preset) -> Custom Horizon Profile**. Enter points manually per location.

---

## Scheduler configuration

Configuration key: `skytonight.scheduler`

| Field | Description |
|-------|-------------|
| `mode` | `"astro"` (runs at dawn+1h and dusk−1h) or `"fallback-6h"` (runs every 6 hours when clock is unreliable) |
| `server_time_valid` | `true` when the system clock is considered accurate (NTP synced) |

See [SKYTONIGHT.md - Scheduler](SKYTONIGHT.md) for scheduling logic.

---

## Dataset configuration

Configuration key: `skytonight.datasets`

| Field | Default | Description |
|-------|---------|-------------|
| `datasets.catalogues.deep_sky` | `true` | Enable DSO catalogue processing |
| `datasets.catalogues.bodies` | `true` | Enable solar-system body calculations |
| `datasets.catalogues.comets` | `true` | Enable comet processing |
| `datasets.comets.source` | `"mpc+jpl"` | Comet orbital data source: `"mpc"`, `"jpl"`, or `"mpc+jpl"` |
| `datasets.comets.auto_update` | `true` | Automatically refresh comet elements before each calculation |

---

## Application settings (admin)

Stored separately (database setting `app_settings`, see [AUTHENTICATION.md](AUTHENTICATION.md)):

| Setting | Default | Description |
|---------|---------|-------------|
| `vapid_contact_email` | `""` | Contact email for Web Push VAPID tokens (required for iOS push) |
| `trust_proxy_headers` | `false` | Enable `X-Forwarded-For` / `X-Forwarded-Proto` forwarding (reverse proxy deployments) |
| `proxy_addresses` | `[]` | Up to 20 IP addresses or CIDR networks the proxy headers are trusted from; empty = any address. Set in *App settings -> Network -> Reverse proxy* ([6.REVERSE_PROXY.md](6.REVERSE_PROXY.md#step-3-trust-the-proxy-only)) |
| `session_cookie_secure` | `false` | Require HTTPS for session cookie |
| `external_base_url` | `""` | `http(s)://` address other software reaches this instance at: Astrodex stream URLs and the MyAstroShine return address (whose own `callback_url_override` still wins). Empty = the address of the current request. Required under the Home Assistant sidebar panel (ingress), whose URL needs an HA login. Set in *App settings -> Network -> Reverse proxy* |
| `search_engine_indexing` | `false` | Allow search engines to crawl and index the login page. Off by default for privacy: `/robots.txt` returns `Disallow: /` and the login page is served with `noindex, nofollow`. When enabled, `/robots.txt` allows `/login` (and the [public pages](PUBLIC_PAGE.md), each listed only if its owner wants it) and the login page adds Open Graph/JSON-LD metadata pointing to myastroboard.org |
| `public_pages_enabled` | `false` | Let each member open a page that anyone can read without an account. Refused while an administrator has the default password. See [PUBLIC_PAGE.md](PUBLIC_PAGE.md#for-the-admin) |
| `instance_name` | `""` | Name of this instance (40 characters at most), in place of MyAstroBoard. See [Instance identity](#instance-identity) |
| `instance_description` | `""` | Short description (280 characters at most) shown on the sign-in page and at the top of the Community tab |
| `instance_logo` | `""` | Version of the uploaded logo, written by the upload itself |
| `tns_contact_name` | `""` | Who runs this instance (80 characters at most), as the Transient Name Server asks to be told. Empty = no list of new supernovae and novae. A name that contains "MyAstroBoard" or a word beginning with "myastro" is refused. Set in *App settings -> SkyTonight -> Supernovae and novae* ([SKYTONIGHT.md](SKYTONIGHT.md#new-supernovae-and-novae)) |
| `privacy_notice_url` | `""` | Address of the operator's privacy notice (`http(s)://`). When set, the "Privacy notice" links of the login page, the footer and *My settings -> Security* point to it, and `/privacy` redirects there. Set in *App settings -> Identity & sharing -> Privacy & search engines* ([PRIVACY.md](PRIVACY.md#publishing-your-privacy-notice)) |
| `privacy_notice_text` | `""` | The notice itself (20,000 characters at most), shown as written at the public `/privacy` page when no address is set |
| `log_retention_days` | `90` | Days a line stays in `myastroboard.log` and its rotated backups (0-3650). Log lines hold usernames and IP addresses, so older lines are removed once a day per process, and right away when the value is lowered. `0` disables it: only the size-based rotation (10 MB x 6 files) applies. Set in *App settings -> Logs* |
| `log_level` | `"INFO"` | Level written to `myastroboard.log` (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`). Applies without a restart. The `LOG_LEVEL` environment variable, when set, overrides it. Set in *App settings -> Logs* |
| `console_log_level` | `"WARNING"` | Level of the container output (`docker logs`, the Log tab of the Home Assistant app). The `CONSOLE_LOG_LEVEL` environment variable, when set, overrides it. Set in *App settings -> Logs* |

### Instance identity

**Sub-tab**: App settings -> Identity & sharing

An instance shared by a club, an association or a family can carry its own **name**, **logo** and
**short description**. All three are optional; an instance that sets nothing looks as it always did.

| Where | Name | Logo | Description |
|---|---|---|---|
| Sign-in page | Yes | Yes | Yes |
| Header and browser tab | Yes | Yes | |
| Installed app ([MOBILE.md](MOBILE.md#name-and-icon-of-the-app)) | Yes | Yes | |
| Push notifications | | Yes | |
| Top of the Community tab | Yes | | Yes |

- **All of it is public**: anyone who can open the sign-in page sees it, without an account. Do not
  write a private address or a phone number there.
- **Logo**: PNG, JPEG or WebP, 8 MB at most, applied as soon as it is chosen. It is re-encoded as PNG in
  a few fixed sizes, so its metadata (the position of a photo) is not kept and the file sent is never
  served. SVG is not accepted: it can carry a script. A square picture on a transparent background works
  best; a wide one is never cut nor stretched.
- **When it shows**: at once in the page where it is saved. A page already open elsewhere shows it when it is
  loaded again, and an installed app when its system updates it ([MOBILE.md](MOBILE.md#name-and-icon-of-the-app)).
- **What stays**: the footer, the *About* page and "Powered by MyAstroBoard" on the sign-in page keep
  naming the application.
- The name, the description and the logo are part of the [backup](#backup-and-restore).

---

## MQTT connections

**Sub-tab**: App settings -> Network

The MQTT brokers the MQTT connectors talk to, stored under `mqtt_connections`; each connector
picks one by id (`connectors.mqtt.mqtt_connection_id`). The password is kept in the connector
secrets store, never in the configuration, and used for the broker it was typed for only. See
[HOME_ASSISTANT.md](HOME_ASSISTANT.md#mqtt-connections) and
[CONNECTORS.md](CONNECTORS.md#mqtt-connections).

```json
"mqtt_connections": [
  {
    "id": "home-assistant",
    "name": "Home Assistant",
    "url": "mqtt://192.168.1.10:1883",
    "username": "myastroboard",
    "tls_insecure": false
  }
]
```

---

## Connectors

**Sub-tab**: App settings -> Connectors

Connector configuration is stored in the configuration under `connectors.<name>`. See [CONNECTORS.md](CONNECTORS.md) for the full reference.

```json
"connectors": {
  "allsky": {
    "url": "http://allsky.local",
    "label": "My AllSky",
    "enabled": true,
    "image_path": "current",
    "image_filename": "image.jpg",
    "mqtt_connection_id": "home-assistant",
    "mqtt_topic": "allsky",
    "client_id": "",
    "modules": {
      "live_image":      { "enabled": true },
      "sensor_data":     { "enabled": false },
      "keogram":         { "enabled": true },
      "startrails":      { "enabled": false },
      "daily_timelapse": { "enabled": false }
    }
  }
}
```

---

## Backup and restore

**Sub-tab**: App settings -> Backup / Restore

### Download backup

`GET /api/backup/download` produces a ZIP archive, built from the database in the same JSON
layout as 1.6 backups:

| File / folder | Content |
|---------------|---------|
| `config.json` | All site configuration |
| `app_settings.json` | Settings of the App settings tab kept outside `config.json` (identity, privacy, network, logs) |
| `users.json` | All user accounts (with password hashes) |
| `astrodex/` | All Astrodex collections (one JSON per user + `images/` subdirectory) |
| `equipments/` | All equipment profiles (one JSON per user per equipment type) |
| `observation_sessions/` | All observation logs (one JSON per user + `attachments/` subdirectory) |
| `wishlist/` | All wishlists (one JSON per user) |
| `imaging_projects/` | All imaging projects (one JSON per user) |
| `fits_import/` | Names matched during FITS imports (one JSON per user) |
| `myastrodisplay/` | MyAstroDisplay screens (one JSON per user) |
| `instance/` | Logo of the instance (its name and description are in `app_settings.json`) |

The archive is named `myastroboard_backup_<timestamp>.zip`. One backup or restore runs at a time: a
request made meanwhile is answered `409`. A picture deleted while the archive is prepared is left out
of it.

**Not included**: Plan My Night plans (they last one night), profile pictures, the connector secrets,
the session secret key and the VAPID keys (host-specific or secret). The security settings (trusted
networks, instance-wide 2FA switch), *Trust proxy headers* and *Address of the proxy* are not included
either: they describe the network around one host, and would be meaningless, or actively wrong, on
another one. Set them by hand after a restore on a different machine. See also [docs/AUTHENTICATION.md](AUTHENTICATION.md).

### Restore backup

`POST /api/backup/restore` (multipart form, field `file`) accepts a backup ZIP (from 1.6 or later) and restores its contents. Every entry is validated before anything is written, then the database is updated in one transaction: each folder present in the archive replaces that kind of data, and `users.json` replaces the account list (accounts absent from it are deleted with their data, pictures and attachments included). Documents and files of accounts that are not in the database are skipped.

- **A restore that fails changes nothing.** The files are unpacked next to the current ones, which are
  only replaced once everything is ready. This takes the free disk space of the pictures that differ
  from the current ones; the restore says so when there is not enough.
- **Pictures lose their metadata**, as when they are uploaded ([PRIVACY.md](PRIVACY.md#photo-metadata)).
- **Settings of the host stay as they are**: *Trust proxy headers*, *Address of the proxy*, trusted
  networks and connector secrets are the ones of the instance that restores. Credentials that a configuration of version 1.5
  or earlier still holds go to the connector secrets, unless the instance already has its own. An MQTT
  password is only used for the broker it was typed for: enter it again if the backup names another one.
- **Screens**: on the instance that made the backup, a MyAstroDisplay screen disconnected since then
  stays disconnected. On a new host, the screens of the backup work again.

- **Public pages are off** after a restore: the backup knows nothing of a page closed or a picture
  excluded since it was made, and would put it back on the Internet. The choices of the members are kept:
  check the pages, then let members open them again in *App settings -> Identity & sharing*.

A backup brings accounts back as they were. When something deserves a look, the page lists it instead
of reloading by itself: accounts that had been deleted, accounts whose role, password, two-factor
authentication or choice of networks is an earlier one, screens left out, pictures whose metadata could
not be removed, *Trust proxy headers* if the backup had it on, and public pages if they were on. If a password was changed because
someone else knew it, change it again.

> **After a restore**: the application picks the restored data up on its next request. When the archive holds the accounts, everyone signs in again, except the administrator restoring it if their account is in the archive; notifications resume in each browser at its next visit. A page reload is required to reflect restored user accounts.

---

## Logs

**Sub-tab**: App settings -> Logs

### Live log viewer

`GET /api/logs` returns the tail of `data/logs/myastroboard.log` for live viewing in the browser. The active levels can be checked with `GET /api/logs/level` (`{"level": <log file>, "console_level": <console>}`).

### Log levels

Set in *App settings -> Logs*: one level for the log file (default `INFO`) and one for the console output
(default `WARNING`) - see `log_level` / `console_log_level` in [Application settings](#application-settings-admin).
To troubleshoot, set the log file level to `DEBUG`, reproduce the issue, then export the logs. A change applies
right away, without a restart (with several gunicorn workers, the others follow within a few seconds). The `LOG_LEVEL` /
`CONSOLE_LOG_LEVEL` environment variables still work and, when set, take precedence: the matching setting is
then shown disabled in the UI.

In `myastroboard.log`, each event is one line: time, module, level, function and line number, message. A line break
or a control character inside a message is written as an escape (`\n`), and a message over 2,000 characters is cut, with
its full length. A traceback follows its event; its lines start with `| `, and the middle of one over 20,000 characters
is left out. The SkyTonight calculation log (`last_calculation.log`) has one JSON object per line:
`{"level": "INFO", "time": "...", "msg": "...", "module": "..."}`.

### Export logs

`GET /api/logs/export` downloads a ZIP archive containing:
- `myastroboard.log` - main application log
- `skytonight/logs/last_calculation.log` - last SkyTonight run log

Attach this file to GitHub issues to help maintainers diagnose problems. Exact coordinates are masked (`***`) when a
line is written, and a failed weather request is logged by its error type and HTTP status only. Location names, usernames
and IP addresses do appear: read the file before posting it. Lines written before this masking existed keep what they
held until they expire ([Retention](#retention)) or are cleared.

### Clear logs

`POST /api/logs/clear` truncates the main log file (admin only).

### Retention

Besides the size-based rotation, lines older than `log_retention_days` (default 90, see
[Application settings](#application-settings-admin)) are removed from the main log and its backups. See
[Privacy & GDPR](PRIVACY.md#retention).

---

## Metrics

**Sub-tab**: App settings -> Metrics (admin only)

`GET /api/metrics` returns system metrics including:

| Section | Content |
|---------|---------|
| **Cache jobs** | Per-job TTL, last run time, duration, success/failure |
| **Scheduler** | SkyTonight scheduler status and last run |
| **System** | Uptime, Python version, worker count |

The metrics tab is the first place to check if a cache job is repeatedly failing or taking unexpectedly long.

---

## App restart

`POST /api/admin/restart` (admin only) triggers a graceful application restart. This is needed after changing `trust_proxy_headers` or `proxy_addresses`; every other app setting, `session_cookie_secure` included, applies without a restart.

---

## Configuration API

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `GET` | `/api/config` | login | Administrators read the full config. Other accounts get the sections the interface needs (`astrodex`, `community`, `skytonight`, `location_configured`) and, under `locations`, the presets they can use. Both get the caller's *active* location under `location` (compat shim) |
| `POST` | `/api/config` | admin | Save global config; a section or a sharing switch (`astrodex.private`, `astrodex.map_private`, `community.enabled`: `true` or `false`) that is not sent stays as it is; a legacy `location` payload updates the install default preset (its caches only are reset) |
| - | `/api/locations*` | admin/login | Location preset CRUD, attribution, switcher - see [LOCATIONS.md](LOCATIONS.md) and [API_ENDPOINTS.md](API_ENDPOINTS.md) |
| `GET` | `/api/config/export` | admin | Download the configuration as `config.json` |
| `GET` | `/api/skyquality` | login | Current sky quality parameters and computed LP factor |
| `GET` | `/api/admin/app-settings` | admin | Read the app settings |
| `POST` | `/api/admin/app-settings` | admin | Save the app settings |
| `POST` | `/api/admin/restart` | admin | Restart the app |
| `GET` | `/api/backup/download` | admin | Download backup ZIP |
| `POST` | `/api/backup/restore` | admin | Restore from backup ZIP |
| `GET` | `/api/logs` | admin | Tail of main log file |
| `GET` | `/api/logs/level` | admin | Current log level |
| `POST` | `/api/logs/clear` | admin | Truncate log file |
| `GET` | `/api/logs/export` | admin | Download log ZIP |
| `GET` | `/api/metrics` | admin | System and cache metrics |
| `GET` | `/api/version` | login | Current app version from `VERSION` file |
| `GET` | `/api/version/check-updates` | login | Compare against latest GitHub release |
| `GET` | `/api/timezones` | login | All valid IANA timezone strings |
| `POST` | `/api/convert-coordinates` | login | Convert DMS <-> decimal degrees |
| `GET` | `/api/health` | Public | Health check (returns `{"status": "ok"}`) |
| `GET` | `/api/catalogues` | login | List all loaded SkyTonight catalogue counts |
