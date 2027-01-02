# MyAstroDisplay API (firmware contract)

The server side of [MyAstroDisplay](MYASTRODISPLAY.md), the desk screen whose firmware lives in
[myastroboard/myastrodisplay](https://github.com/myastroboard/myastrodisplay): the API v1 the
firmware talks to, the summary payload field by field, and how to test the firmware against a
development server. **This page is the contract**: a change to it is agreed here first, then
implemented on both sides. How to set a screen up and use it is in the [user guide](MYASTRODISPLAY.md).

- [API v1](#api-v1)
- [The summary payload](#the-summary-payload)
- [Testing the firmware](#testing-the-firmware)
- [Security](#security)
- [Implementation](#implementation)

---

## API v1

All routes answer **404 while the connector is off**, pairing included.

| Method | Route | Auth | Purpose |
|---|---|---|---|
| GET | `/api/myastrodisplay/v1/info` | none | Discovery: server and API versions, poll interval. |
| POST | `/api/myastrodisplay/v1/pair/start` | none | Open a pairing: code to display + pairing secret. |
| GET | `/api/myastrodisplay/v1/pair/poll` | `Bearer <pairing_secret>` | Wait for the user; collect the device token once. |
| GET | `/api/myastrodisplay/v1/summary` | `Bearer <device token>` | Everything the screen shows. `ETag` / `If-None-Match`. |

Tokens always travel in the `Authorization` header, never in the URL (URLs end up in logs and proxies).
A device token opens these routes only: the session-based API and the web interface ignore it.

### `GET /info`

```json
{"server": "myastroboard", "server_version": "1.10.0", "api": 1, "api_versions": [1], "enabled": true, "poll_interval_s": 300,
 "labels": {"pairing_title": "Code de jumelage", "pairing_hint": "...", "pairing_expired": "...", "paired": "...",
            "server_unreachable": "...", "connector_disabled": "...", "decimal_separator": ","}}
```

The firmware installs an OTA update only if the API version it expects is in `api_versions`.

`labels` are the texts of the setup and pairing screens, and of the over-the-air update screen
(`update_title`, `update_restarting`), shown before the screen has a token. They
come in the language of `?lang=`, else the best supported `Accept-Language` entry (the web installer
passes the browser's language to the screen), else English. They are fixed interface texts, nothing
personal, so `/info` stays unauthenticated. While the connector is off, `/info` is a 404 like every
other route: `connector_disabled` can only come from labels the screen saved earlier, else from its
built-in English.

### Pairing

```
screen                                server                                 browser (signed in)
  | POST /pair/start {firmware, hardware} |                                         |
  |-------------------------------------->|                                         |
  | 201 {code, pairing_secret,            |                                         |
  |      expires_in: 600, poll_interval_s: 5}                                       |
  | shows the code                        |   POST /api/myastrodisplay/devices/pair |
  |                                       |<----------------------------------------|
  | GET /pair/poll  (Bearer secret)       |       {code, name}  -> 201 claimed      |
  |-------------------------------------->|                                         |
  | 202 pending ... then 200 {token, device} (once)                                 |
```

- `pair/poll` answers **202** `{"status": "pending"}` until a user claims the code, then **200**
  `{"status": "paired", "token": "mad_...", "device": {...}}` exactly once (the pairing is consumed and
  the device created in one transaction), then **410** `{"status": "expired"}`. 410 also means an
  expired or unknown pairing, a code replaced by newer ones of the same network, or a claim that can
  no longer complete (the user reached their number of screens meanwhile): start again.
- The poll is authenticated by the **pairing secret**, not by the code: the code is shown on a screen
  anyone in the room can read, so knowing it must not be enough to collect the token. (The original
  specification polled `?code=`; the secret replaces it for that reason.)
- The server keeps only the SHA-256 of the device token (and of the pairing secret). A screen that
  loses its token pairs again.

### `GET /summary`

Send `Authorization: Bearer <token>`, `If-None-Match: <last ETag>` and, optionally,
`X-MyAstroDisplay-Firmware: <version>` (shown in *My screens*). A **304** means nothing changed: keep
the current display. The ETag ignores `generated_at`.

### Status codes

| Code | Meaning | What the screen does |
|---|---|---|
| 401 | Unknown or revoked token (changing the account's password revokes them all) | Back to pairing. |
| 404 | Connector off (or not a MyAstroBoard) | Show "server unreachable", retry later. |
| 410 | Pairing expired or consumed | Start a new pairing. |
| 429 | Rate limited | Wait `Retry-After` seconds. |
| 503 | `/summary`: the location's caches are not computed yet (fresh install); `/pair/start`: every pending pairing is waiting for its screen to collect it (`{"error": "busy"}`) | Wait `Retry-After` (60 s, sent by both). |

### Rate limits

Per network (an IPv4 address, or the /64 of an IPv6 one): 5 `pair/start` per minute, 30 `pair/poll` per
minute, and 5 code claims per minute in the browser. Per screen: one `summary` per 30 seconds. Counters live in each gunicorn worker, so with two
workers the effective ceiling doubles - still bounded, the trade-off every limiter of the app accepts.

At most 5 codes wait at once for one network and 50 for the instance, in the database. One more takes
the place of the oldest unclaimed code of that network or, when the instance is full, of the network
with the most of them. A claimed code is never replaced.

### Versioning

Fields are **added** without changing `v1`; the firmware ignores what it does not know. Removing a field
or changing its meaning requires `/api/myastrodisplay/v2/`, and the server keeps serving `v1` for at
least two minor releases after that.

---

## The summary payload

Built from what MyAstroBoard already computes (per-location caches, the events aggregator, Plan My
Night): a poll never starts a calculation. Times the screen shows are `HH:MM`, 24 h, in the location's
timezone. A value the caches do not have is `null`, never an invented number.

```json
{
  "api": 1,
  "generated_at": "2026-12-09T21:30:00+01:00",
  "next_poll_s": 300,
  "language": "fr",
  "time_format": "24h",
  "location_mode": "default",
  "location": {"id": "a1b2", "name": "Jardin", "tz": "Europe/Paris", "tz_posix": "CET-1CEST,M3.5.0,M10.5.0/3"},
  "now": {"score": 78, "verdict": "go", "clouds_pct": 12, "seeing": 6.0, "transparency": 72.0},
  "tonight": {"score": 82, "verdict": "go", "best_start": "22:00", "best_end": "03:30"},
  "night": {"sunset": "16:55", "civil_dusk": "17:30", "nautical_dusk": "18:05", "astro_dusk": "18:41", "astro_dawn": "06:52", "nautical_dawn": "07:28", "civil_dawn": "08:03", "sunrise": "08:38", "moon": {"phase_pct": 61, "rise": "12:10", "set": "23:58", "waxing": true, "next_new": {"date": "2026-12-20", "day": "dim. 20"}, "next_full": {"date": "2027-01-03", "day": "dim. 3"}}},
  "sky_track": {"start": "2026-12-09T12:00:00+01:00", "start_at": 1796814000, "step_min": 30, "sun": [17, 18, 18, "..."], "moon": [4, 7, 10, "..."]},
  "hourly": [{"t": "18:00", "score": 40, "night": false}, {"t": "19:00", "score": 72, "night": true}],
  "weather": [{"t": "21:00", "clouds_pct": 12, "temp_c": 4.5, "dew_point_c": 2.1, "precip_pct": 10, "wind_kmh": 8.0, "night": true}],
  "nights": [{"date": "2026-12-10", "day": "jeu. 10", "dark_score": 80, "dark_h": 4.8, "moon_pct": 70}],
  "targets": [{"name": "M 42", "type": "nebula", "type_label": "Région HII ionisée", "constellation": "Orion", "magnitude": 4.0, "max_alt": 52, "best_time": "23:40"}],
  "planets": [{"name": "Jupiter", "key": "jupiter", "rise": "16:10", "transit": "00:02", "set": "07:50", "best_time": "00:06", "max_alt": 61, "magnitude": -2.7}],
  "rotation": [],
  "events": [{"t": "22:42", "at": "2026-12-09T22:42:00+01:00", "kind": "iss_pass", "title": "Passage ISS", "bodies": [], "importance": "high", "alert_min": 10}],
  "upcoming": [{"date": "2026-12-14", "day": "lun. 14", "t": "08:00", "kind": "meteor_shower", "title": "Geminides (pic)", "importance": "high"}],
  "plan": {"state": "in_progress", "name": "Lunette 72ED", "location_name": "Jardin", "target": "M 42", "target_ends": "23:10", "next": "NGC 2244", "starts": "21:30", "ends": "02:30", "progress_pct": 35, "targets_total": 4, "targets_done": 1, "others": 0},
  "labels": {"verdict_go": "GO", "tonight": "Cette nuit", "...": "..."},
  "display": {"brightness_pct": 80, "dim": {"start": "22:00", "end": "07:00", "brightness_pct": 10}, "rotation": 0, "carousel": {"interval_s": 20}}
}
```

| Field | Source and meaning |
|---|---|
| `next_poll_s` | The admin's refresh interval. |
| `language`, `time_format` | The user's preferences (`time_format`: `auto`, `12h` or `24h`; every time is sent as 24 h `HH:MM`). |
| `location_mode` | The mode in effect: `default`, `fixed` or `rotation`, after the fallback described in [Which location a screen shows](MYASTRODISPLAY.md#which-location-a-screen-shows). |
| `now.score` | Current observation score, 0-100 (`astro_weather` cache, the 0-10 score of the web interface x 10). `now` reads the forecast hour running now: on a cache more than 90 minutes old (a server restarted after days off) every `now` value is `null` until the next refresh. |
| `now.verdict` / `tonight.verdict` | `go` from 60, `bof` from 40, `nogo` below, `unknown` without a score - the thresholds of the web sky widget. |
| `now.clouds_pct` | Cloud cover of the nearest forecast hour (`weather_forecast` cache). |
| `location` | `id`, `name`, `tz` (IANA name) and `tz_posix`: the same zone as a POSIX TZ rule (`CET-1CEST,M3.5.0,M10.5.0/3`) for the ESP32's `setenv("TZ")`, taken from the server's zone data; `null` for a zone the server does not know. |
| `now.seeing` | Pickering seeing of the current conditions, 1 (worst) to 10 (best), one decimal. |
| `now.transparency` | Transparency score of the current conditions, 0 (opaque) to 100 (perfect), one decimal. |
| `tonight.score` | Best hourly score among the dark hours of the window below. |
| `tonight.best_start` / `best_end` | Best observing window (`best_window_practical` cache). |
| `night` | Sun and twilight times of the location (`sun_report`), `HH:MM` local: `sunset`, `civil_dusk` (Sun at -6 deg), `nautical_dusk` (-12), `astro_dusk` (-18), then `astro_dawn`, `nautical_dawn`, `civil_dawn`, `sunrise`, all of the same night; `null` when the Sun does not reach that altitude (polar summer, polar night for sunset/sunrise). The firmware tells the sky phase from them and its clock (labels `sky_day`, `sky_civil`, `sky_nautical`, `sky_astro`, `sky_night`; one label per phase, dusk and dawn alike), so the phase changing moves no ETag. Moon illumination and next rise/set (`moon_report`). `moon.waxing`: true while the next full Moon comes before the next new Moon, `null` when the cache lacks either date. `moon.next_new` / `moon.next_full`: `{date, day}` of the next new and full Moon, local date (`YYYY-MM-DD`) and its `day` text (see `nights`), `null` when unknown; the firmware counts "in n days" from its own date. An older server sends only `astro_dusk` / `astro_dawn`, and no `waxing`, `next_new` or `next_full`. |
| `sky_track` | Sun and Moon altitude for the "Sun and Moon" screen, from the `horizon_graph` cache. The 24 h from the local noon that opens the coming night (today's noon from 12:00, yesterday's before), the same night as `night`. `start`: that noon, ISO with offset; `start_at`: the same instant in Unix seconds; `step_min`: 30; `sun` / `moon`: 49 samples from `start` to `start` + 24 h inclusive (absolute hours, so 24 h even on a daylight-saving day), apparent altitude of the centre in whole degrees, -90 to 90, the Moon topocentric, no refraction; a sample that cannot be computed is `null`. Changes once a day, at noon. Top-level location only (not in `rotation` entries); `null` when the cache is not computed yet. An older server sends none. |
| `hourly` | 12 bars, one per hour from 18:00 to 05:00 local, of the night ahead (or of the one running, before 06:00). `score` is `null` for an hour without forecast (already past); `night` is true between astronomical dusk and dawn. |
| `weather` | Up to 8 rows, one per hour from the hour running now, soonest first (`weather_forecast` cache, Open-Meteo, which holds 12 hours): `t` (`HH:MM`, start of the hour), `clouds_pct` (cloud cover, integer 0-100), `temp_c` and `dew_point_c` (2 m, deg C, one decimal), `precip_pct` (precipitation probability, integer 0-100), `wind_kmh` (10 m, km/h, one decimal), `night` (as in `hourly`: between astronomical dusk and dawn; without twilight times, the forecast's own day flag). Units are always metric: MyAstroBoard has no unit preference. A value the forecast lacks is `null`. `[]` when the cache has no row for the hour running now (stale, as for `now`) or no forecast at all. Changes every hour. An older server sends none. |
| `nights` | The nights after tonight, soonest first, up to 6 (the Moon planner covers 7 nights, tonight included), named by the date of their evening: `date` (`YYYY-MM-DD`), `day` (short weekday and day of month in the user's language, `jeu. 10`, `Thu 10`), `dark_score` (0-100, the Moon planner's darkness score: 100 from 6 h of astronomical night with the Moon down, 80 from 4 h, 60 from 2 h, 40 below that, 10 for none), `dark_h` (hours of astronomical night with the Moon below the horizon, one decimal), `moon_pct` (largest Moon illumination of that night). **Moon and Sun only**: no cache scores the weather of a night beyond tonight (the hourly observation score covers 24 hours), so a night "good" here is a dark one, not a clear one. `[]` without the `moon_planner` cache. An older server sends none. |
| `targets` | SkyTonight's best deep-sky targets for tonight, up to 3, in the order of the web interface's Deep Sky table (AstroScore, best first), from the screen's location's own SkyTonight results: `name` (the displayed name, `M 42`), `type` (the picture class, from [the list below](#target-types)), `type_label` (the object type as the web interface shows it, translated; the catalogue's text when it has no translation), `constellation` (full name, translated; `null` when unknown), `magnitude` (one decimal, `null` when the catalogue has none), `max_alt` (highest altitude in whole degrees) and `best_time` (`HH:MM` when it is highest; `null` in results computed before this field existed, until the next SkyTonight run), both over SkyTonight's night (nautical dusk to dawn by default). `[]` before the location's first SkyTonight run, or when the results are of a night already over (a server off for days). An older server sends none. |
| `planets` | The planets above 10 deg at some point of the night, ordered by transit (`planets_tonight` cache, refreshed hourly; the night of the Planets tonight panel, civil dusk to civil dawn, the one running or the next): `name` (translated), `key` (stable: `mercury`, `venus`, `mars`, `jupiter`, `saturn`, `uranus`, `neptune`), `rise`, `transit`, `set` (`HH:MM`, nearest to that night; `null` for one that does not occur), `best_time` (`HH:MM` when it is highest in the night), `max_alt` (whole degrees), `magnitude` (one decimal). `[]` before the cache's first run, and from the end of the night (civil dawn) until its next hourly refresh. An older server sends none. |
| `rotation` | Rotation mode only: `[{location, now, tonight, night}]`, one per location, the main one first; `location` and `night` have the same shape as the top-level ones, `night` in that location's timezone. |
| `events` | Up to 6 events from 30 minutes ago to 06:00, soonest first, titles in the user's language. `kind` is the event type in snake case, from the list below. `bodies`: the planets the event is about, with the keys of `planets[].key`: one for an opposition, an elongation, a retrograde motion, a Moon conjunction or a lunar occultation, each planet in order for a planetary conjunction. The Moon and the stars are left out, so it is `[]` for a conjunction with a star alone and for every other kind; an older server does not send it. `importance`: `critical`, `high`, `medium` or `low`. `alert_min`: minutes before `at` the screen plays its reminder; 10 for ISS/CSS passes and transits, 15 for eclipses and lunar occultations, `null` for the rest. A `meteor_shower` or `comet_appearance` lasts the whole night: a shower is listed on the night nearest its maximum (the local noon-to-noon span holding it), a comet, whose time is only a date (its perihelion day), on the evening of that day; either is sent with `t` / `at` set to that evening's astronomical dusk (the same time as `night.astro_dusk`), else nautical dusk, else sunset when the Sun does not get that low, and left out when there is none. Unlike other events it stays listed the whole night, until 06:00, not only 30 minutes past that time. |
| `upcoming` | Up to 3 notable events after tonight's (after the 06:00 end of the `events` window), within 60 days, importance `critical`, `high` or `medium`, soonest first: `date` (`YYYY-MM-DD`, local), `day` (as in `nights`), `t` (`HH:MM`, local; `null` for a comet, whose time is only its perihelion date), `kind`, `title` and `importance` as in `events`. ISS and CSS passes are left out (one comes almost every night; tonight's are in `events`), their transits are not. A meteor shower or comet listed tonight is not repeated. A countdown only ("in 12 days: Geminids"), not planning content. An older server sends none. |
| `plan` | Tonight's plan of the user (Plan My Night state `current`), whatever location the screen shows; `null` without one. `state`: `in_progress` inside the plan's night, `upcoming` before it. With several plans (one per equipment combination) the one running now wins, then the one ending last; `others` counts the rest ("+1"). `name` is the equipment combination's name. `starts` / `ends`: start of the first target and end of the last one (the night's start when no target has a time), `HH:MM` in the plan location's timezone. |
| `labels` | Every string the firmware shows, translated server-side (`myastrodisplay.device_*` keys), so the firmware ships no translations. They include the setup labels of `/info`, so a revoked screen goes back to pairing in its user's language, and `decimal_separator` (`.` or `,`) for numbers such as `seeing`. The setup labels also hold `update_title` ("Updating") and `update_restarting` ("Restarting..."), shown for a moment before the screen restarts into an over-the-air update, which can happen while it is still pairing. The "Sun and Moon" screen uses `sun_moon` (its title), `rise` and `set`. The screens of `weather`, `nights`, `targets`, `planets` and `upcoming` use `weather` ("Next hours"), `temperature` ("Temp."), `dew_point` ("Dew pt"), `dew_risk` ("Dew risk"), `precipitation` ("Rain"), `wind` ("Wind"), `nights` ("Next nights"), `next_dark_night` ("Next dark night"), `no_dark_night` ("No dark night ahead"), `targets_title` ("Tonight's targets"), `planets` ("Planets"), `transit` ("Transit"), `moon` ("Moon"), `new_moon` ("New Moon"), `full_moon` ("Full Moon"), `waxing` ("Waxing"), `waning` ("Waning"), `today` ("today"), `tomorrow` ("tomorrow"), `upcoming` ("Coming up"), `alert_clear` ("Sky clearing"), `alert_clouds` ("Clouds coming") and `alert_dark` ("Astronomical night"). Placeholders the firmware replaces: `in_minutes` (`{n}`, "in {n} min"), `targets` (`{done}`, `{total}`, "{done}/{total} targets"), `in_days` (`{n}`, "in {n} d"), `dark_hours` (`{n}`, "{n} h dark") and `best_at` (`{time}`, "best {time}"). Accented letters occur (French, Spanish...): the firmware font needs Latin-1. |
| `display` | The screen's display settings, set per screen in *My screens* (nothing is configured on the screen). `brightness_pct`: backlight, 5 to 100 (default 80). `dim`: `null` (default), or a window `start` / `end` (`HH:MM`, start included, end excluded, may cross midnight, never empty) during which the backlight drops to `dim.brightness_pct` (5 to 100, never above `brightness_pct`). The times are in the top-level `location` timezone (`tz_posix`) - in rotation mode the main location, never a rotation entry's - so the schedule does not jump while the screen shows another place. `rotation`: clockwise turn of the picture, `0`, `90`, `180` or `270` (default 0), for a screen set down or mounted another way round; the firmware turns the touch coordinates with it (the buttons keep their physical action) and keeps the last value received. The screen shows at 0 until its first summary; from then on every screen it draws, the Wi-Fi setup and the pairing code after a revocation or a Wi-Fi loss included, uses the last rotation received, kept across restarts until a factory reset. A change moves the ETag, so the screen gets it on its next poll. `carousel`: `null` (default, off), or `{"interval_s": n}`, n an integer from 10 to 300 (20 when the user turns it on): when nobody touches the screen, it moves to its next page every `interval_s` seconds (not `rotation`, which is the picture's turn); a change moves the ETag. An older server sends no `display`, or one without `carousel`: the firmware then uses its defaults (80, no dimming, 0, no carousel). |

### Target types

The `type` of a `targets` entry: the SkyTonight object type reduced to the picture the screen draws.
The list may grow (additively): a screen shows a generic picture for a type it does not know.

| `type` | SkyTonight object types |
|---|---|
| `galaxy` | Galaxy (spiral, elliptical, lenticular, irregular) |
| `galaxy_group` | Galaxy pair, group, triplet, cluster |
| `nebula` | Nebula, emission and reflection nebula, HII region, Wolf-Rayet nebula |
| `dark_nebula` | Dark nebula, molecular cloud |
| `planetary_nebula` | Planetary and preplanetary nebula |
| `supernova_remnant` | Supernova remnant |
| `open_cluster` | Open cluster, star cluster, association of stars, star cloud |
| `globular_cluster` | Globular cluster |
| `cluster_nebula` | Cluster with nebulosity |
| `star` | Star, double star, variable star, nova, supernova |
| `other` | Anything else |

### Event kinds

Every `kind` the events aggregator can produce today. The list may grow (additively): a screen shows
a generic picture for a kind it does not know.

| Group | Kinds |
|---|---|
| Space stations | `iss_pass`, `iss_solar_transit`, `iss_lunar_transit`, `css_pass`, `css_solar_transit`, `css_lunar_transit` |
| Eclipses | `solar_eclipse`, `lunar_eclipse` |
| Moon | `moon_phase`, `moon_conjunction`, `lunar_occultation` |
| Planets | `planetary_conjunction`, `planetary_opposition`, `planetary_elongation`, `planetary_retrograde` |
| Sky phenomena | `aurora`, `meteor_shower`, `comet_appearance`, `milky_way_core_visibility`, `zodiacal_light_window` |
| Seasons | `equinox`, `solstice` |
| Fallbacks | `planetary_event`, `special_phenomenon` (a source event without a type), `custom_event` (no type at all) |

---

## Testing the firmware

A development server can send made-up events and a made-up plan, to build and check the screen's
animations without waiting for an ISS pass. Two conditions, both required:

- Flask runs in **debug mode** (`FLASK_DEBUG=1`, the dev container). The production image runs
  gunicorn, never debug: there the file below is never read.
- The file **`$DATA_DIR/myastrodisplay_fixture.json`** exists (`data/` is not versioned).

Its `events` and/or `plan` then replace those blocks in **every** summary the server sends; a key
left out keeps the real block, `"plan": null` hides the plan. Times are minutes relative to the
file's modification time: save the file again (or `touch` it) to replay the scenario from now.
Delete it to get real data back.

```json
{
  "events": [
    {"in_min": -10, "kind": "meteor_shower", "title": "Geminides (pic)", "importance": "low"},
    {"in_min": 2, "kind": "aurora", "title": "Aurore possible (Kp 6)", "importance": "medium"},
    {"in_min": 15, "kind": "iss_pass", "title": "Passage ISS", "importance": "high", "alert_min": 10},
    {"in_min": 30, "kind": "planetary_opposition", "title": "Opposition de Jupiter", "bodies": ["jupiter"], "importance": "high"}
  ],
  "plan": {"name": "Lunette 72ED", "location_name": "Jardin", "targets": ["M 42", "NGC 2244", "M 1"],
           "target_min": 8, "start_in_min": -5, "others": 0}
}
```

- **Events** are sent as written (no 6-event cap, no window filter; `bodies` keeps the known planet keys), times in the top-level
  location's timezone.
- **Plan**: one target every `target_min` minutes from `start_in_min` (default 15 and 0). Before the
  start it is `upcoming`, then `in_progress` with the current target, `targets_done` and
  `progress_pct` moving with the clock, and it disappears (`null`) after its last target, as a
  finished real plan does. A positive `start_in_min` gives an upcoming plan.

---

## Security

- **What a screen receives**: its user's summary only - the location's name and timezone, scores,
  tonight's events, the running plan. Never coordinates, never account data. What is stored and
  exported is in the [user guide](MYASTRODISPLAY.md#privacy) and [PRIVACY.md](PRIVACY.md).
- **Revocation** is immediate: every request reads the device records from the database, in whichever
  worker serves it.
- **Instances exposed to the Internet**: the code alone cannot collect a token (pairing secret), codes
  expire after 10 minutes, attempts are rate limited, and the connector is off until an admin turns it
  on. The firmware validates HTTPS certificates (Mozilla CA bundle of ESP-IDF; a self-signed
  certificate fails) and accepts plain HTTP only for private (RFC 1918) or `.local` addresses.
- **Cloudflare Access** is not supported yet: the firmware can store and send a service token
  (`CF-Access-Client-Id` / `CF-Access-Client-Secret`), but nothing sets one today, and a screen cannot
  log in interactively.
- The server does not advertise itself over mDNS: in Docker's default bridge network, multicast does
  not leave the container. The address is entered in the screen's setup instead.

---

## Implementation

| File | Role |
|---|---|
| `backend/connectors/myastrodisplay_connector.py` | Connector declaration (`CONFIG_FIELDS`, bounds). |
| `backend/connectors/myastrodisplay_devices.py` | Pairing codes, device records, token lookup, export filter. |
| `backend/connectors/myastrodisplay_summary.py` | The summary payload and its ETag. |
| `backend/cache/cache_updater.py` (`update_planets_tonight_cache`) | The `planets_tonight` cache behind `planets`, so a poll computes no ephemeris. |
| `backend/connectors/myastrodisplay_fixture.py` | Made-up events and plan, development servers only ([Testing the firmware](#testing-the-firmware)). |
| `backend/blueprints/connectors_myastrodisplay.py` | The routes (screen side and browser side). |
| `static/js/myastrodisplay.js` | *My settings -> My screens*. |
| `tests/connectors/test_myastrodisplay_*.py`, `tests/blueprints/test_connectors_myastrodisplay.py` | Tests. |
