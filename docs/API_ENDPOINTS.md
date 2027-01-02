# API Endpoints

This page lists the HTTP routes currently declared across `backend/blueprints/*.py` (registered in `backend/app.py`), including `backend/blueprints/skytonight_api.py`.

A browser page that is not MyAstroBoard's own cannot use this API: any request other than `GET`, and
the archive downloads (backup, logs, personal data), is answered `403`
`{"error": "request_from_another_page", "error_key": ...}`, and no answer can be read from another
origin. Scripts are not concerned (see [6.REVERSE_PROXY.md](6.REVERSE_PROXY.md#requests-from-other-pages)).

Request and response bodies are plain JSON: `NaN`, infinite numbers and values nested more than 32
levels deep are not accepted, and a number that cannot be written in JSON is answered as `null`.

A request larger than its route accepts is answered `413`
`{"error": "request_too_large", "max_bytes": ...}` without being read: see
[6.REVERSE_PROXY.md](6.REVERSE_PROXY.md#size-of-the-requests).

## Web & PWA Routes

- `GET /`
- `GET /login`
- `GET /manifest.webmanifest`
- `GET /manifest.<lang>.webmanifest`
- `GET /sw.js`
- `GET /offline.html`
- `GET /robots.txt`

### Public pages (see docs/PUBLIC_PAGE.md)

Readable without an account (v1.11). They read no session and set no cookie. Every one answers the same
404 for a page that does not exist, that its owner closed or that the administrator does not allow, and
429 past the [limits](PUBLIC_PAGE.md#limits). HTML and pictures only: there is no public JSON.

- `GET /u/<slug>` - The public page of a member. `?lang=` chooses the language; `?kind=`, `?constellation=`, `?sort=` (`newest`, `oldest`, `longest`, `best`, `name`) and `?page=` what the gallery shows. A value it does not know is ignored
- `GET /u/<slug>/sky` - Tonight's sky in a small page made for an `<iframe>` of another site; `?theme=light` or `?theme=dark`, `?lang=`
- `GET /u/<slug>/photos/<public_id>/<size>` - A picture of the gallery as WebP, `size` `small` (400 px) or `large` (1080 px)
- `GET /instance/<variant>.png` - A picture of the instance's logo, public (the sign-in page shows it): `logo`, `icon-32`, `icon-192`, `icon-512`, `icon-apple` or `icon-maskable`; 404 without a logo ([CONFIGURATION.md](CONFIGURATION.md#instance-identity))
- `GET /privacy` - The operator's privacy notice, public (readable before signing in): a redirect to the address set by the admin, else the text they wrote; 404 when neither is set

## Authentication

- `POST /api/auth/login`
- `POST /api/auth/login/verify-2fa`
- `POST /api/auth/logout`
- `GET /api/auth/status`
- `POST /api/auth/change-password`
- `GET /api/auth/preferences`
- `PUT /api/auth/preferences` - Of the `location` block, only `default_location_id`, `active_location_id` and `order` are taken, among the presets the account can use; which presets those are is set by an administrator
- `POST /api/auth/2fa/setup` - Body `{"password": ...}`: the current password
- `POST /api/auth/2fa/confirm`
- `POST /api/auth/2fa/disable`
- `GET /api/auth/security-settings` (admin)
- `POST /api/auth/security-settings` (admin)

## Push Notifications

- `GET /api/push/vapid-public-key`
- `GET /api/push/vapid-config-status`
- `POST /api/push/subscribe`
- `GET /api/push/subscriptions`
- `DELETE /api/push/subscriptions`
- `DELETE /api/push/unsubscribe`
- `POST /api/push/test`
- `POST /api/push/test/<trigger_id>`

## User Management (admin)

- `GET /api/users`
- `POST /api/users`
- `PUT /api/users/<user_id>`
- `DELETE /api/users/<user_id>`
- `DELETE /api/users/<user_id>/2fa`
- `GET /api/users/<user_id>/export` (admin) - personal data ZIP of any user
- `GET /api/users/me/export` - personal data ZIP of the signed-in user

## Administration (admin)

- `GET /api/admin/app-settings`
- `POST /api/admin/app-settings`
- `POST /api/admin/instance/logo` - Replace the logo of the instance (multipart `file`: PNG, JPEG or WebP, 8 MB at most). Returns `logo_path`
- `DELETE /api/admin/instance/logo` - Go back to the MyAstroBoard logo
- `POST /api/admin/privacy/strip-picture-metadata` - Remove the GPS position and camera details still in pictures stored before 1.6.4 (Astrodex, session attachments); body `{"dry_run": true}` only counts. Returns `scanned`, `cleaned`, `unchanged`, `failed`
- `POST /api/admin/restart`

## Configuration

- `GET /api/config` - Complete for an administrator; other accounts get the sections the interface needs and the location presets they can use ([CONFIGURATION.md](CONFIGURATION.md#configuration-api))
- `POST /api/config` (admin)
- `GET /api/config/export` (admin)
- `GET /api/skyquality`

## Locations (multi-location profiles, see docs/LOCATIONS.md)

- `GET /api/locations` (admin)
- `POST /api/locations` (admin, capped at MAX_LOCATIONS)
- `PUT /api/locations/<location_id>` (admin)
- `DELETE /api/locations/<location_id>?plans=cascade|orphan` (admin)
- `GET /api/locations/<location_id>/references` (admin)
- `POST /api/locations/<location_id>/attribute` (admin)
- `GET /api/locations/mine`
- `POST /api/locations/active`

## Backup & Restore

- `GET /api/backup/download` (admin) - Download a ZIP archive (config.json, app_settings.json, users.json, astrodex/, equipments/, observation_sessions/, wishlist/, myastrodisplay/, imaging_projects/, fits_import/), built from the database; `409` while another backup or restore is running
- `POST /api/backup/restore` (admin) - Restore from a previously created backup ZIP (`multipart/form-data`, field `file`); a failure changes nothing; `409` while another backup or restore is running. Returns `restored`, `skipped`, `accounts` (`username` and `changes`: `returned`, `role`, `password`, `two_factor`, `networks`), `screens_left_out`, `pictures_not_cleaned`, `proxy_trust_left_out`, `public_pages_closed`
- `POST /api/admin/database/integrity-check` (admin) - Run SQLite's integrity and foreign key checks (`{ok, problems}`)
- `GET /api/admin/migration-backups` (admin) - What the 1.7 upgrade left in `data/backups/` (archive, reports, files set aside, size)
- `GET /api/admin/migration-backups/report` (admin) - Download the newest import report
- `DELETE /api/admin/migration-backups` (admin) - Delete the upgrade archive, reports and files set aside (irreversible)

## Platform & Utility

- `GET /api/metrics` (admin)
- `GET /api/logs` (admin)
- `GET /api/logs/level` (admin) - Active levels: `{"level": <log file>, "console_level": <console>}`. They are set through `POST /api/admin/app-settings` (`log_level`, `console_log_level`); the `LOG_LEVEL` / `CONSOLE_LOG_LEVEL` environment variables override them when set
- `POST /api/logs/clear` (admin)
- `GET /api/logs/export` (admin) - Download a ZIP archive of all log files (myastroboard.log + skytonight/logs/)
- `POST /api/convert-coordinates`
- `GET /api/timezones`
- `POST /api/translate/on-demand` - Translate a text of the spaceflight pages (5,000 characters at most). When the translation service is slow or busy: `success: false`, with the original text
- `GET /api/health`
- `GET /health`
- `GET /api/cache` - Per-location details (names, readiness, job metrics) cover the presets the caller can use
- `GET /api/version`
- `GET /api/version/check-updates` - latest GitHub release (cached 4 h). When an update is available, `changes` lists the
  CHANGELOG.md sections between the installed and the latest version (`version`, `date`, `features`, `fixes`, `breaking`;
  newest first), or is `null` when the changelog could not be fetched.
- `GET /api/catalogues`
- `GET /api/map-tiles/vector/<z>/<x>/<y>.mvt`, `GET /api/map-tiles/fonts/<font>/<range>.pbf`,
  `GET /api/map-tiles/raster/<z>/<x>/<y>.png` - OpenStreetMap map resources
  served through the server's cache, so the browser never contacts the map servers (vector tiles and glyphs are
  gzip-encoded; `404` for an invalid tile, font or glyph block, `429` with `Retry-After` past the
  per-user download budget, `502` when the resource is neither cached nor downloadable); see
  [CACHE_SYSTEM.md](CACHE_SYSTEM.md#map-tile-cache)

## Scheduler

- `GET /api/scheduler/status` (legacy alias mapped to SkyTonight scheduler status)
- `POST /api/scheduler/trigger` (admin) (legacy alias mapped to SkyTonight scheduler trigger)

## SkyTonight

- `GET /api/skytonight/scheduler/status` - Complete for an administrator. Other accounts get no `last_error`, the results of the presets they can use, and the run times only if they can use the install default location
- `POST /api/skytonight/scheduler/trigger` (admin)
- `GET /api/skytonight/dataset/status` - Its `scheduler` part follows the same rule
- `POST /api/skytonight/dataset/rebuild` (admin)
- `GET /api/skytonight/log` (admin)
- `GET /api/skytonight/reports`
- `GET /api/skytonight/reports/<catalogue>`
- `GET /api/skytonight/alttime/<target_id>` - Altitude-time series of one target for tonight (optional `location_id`), with the night context of the chart: `moon_altitudes` (the Moon on the same samples, or `null`) and `conditions` (hourly cloud cover, Pickering seeing and observation score from the cache). See [SKYTONIGHT.md](SKYTONIGHT.md#altitude-vs-time-chart).
- `POST /api/skytonight/combination-recommendations`
- `GET /api/skytonight/visibility-calendar` - 12-month "best months to image this target" calendar for a fixed deep-sky object at the active location. Params: `target` (catalogue id or name, required), `year` (4-digit, defaults to the current year, clamped to [current-1, current+5]). Returns `supported: false` for solar-system bodies and comets.
- `GET /api/skytonight/visibility-heatmap` - 52-week visibility heatmap of many fixed deep-sky targets from tonight at the active location: one sampled night per week, observable and moonless hours per target, Full Moon weeks flagged. Params: `source=wishlist` (the caller's Wishlist) or `targets` (comma-separated catalogue ids or names, SkyTonight dataset only). At most 60 rows (`truncated`); moving or unknown targets are listed in `unsupported`. See [SKYTONIGHT.md](SKYTONIGHT.md#year-visibility-heatmap).
- `GET /api/skytonight/framing` - Framing simulator data for a fixed deep-sky object: resolved target (coordinates, apparent size), allowed background fields of view, and one frame (field of view, image scale, fit verdict, mosaic estimate) per enabled and valid equipment combination that has a camera sensor and a focal length, plus `unframeable` (the other combinations, each with a `reason` - `no_camera`, `camera_incomplete`, `no_focal_length` - and `is_own`). Param: `target` (catalogue id or name, required). Returns `supported: false` for solar-system bodies and comets. See [SKYTONIGHT.md](SKYTONIGHT.md#framing-simulator).
- `GET /api/skytonight/framing/image/<filename>` - DSS2 colour background image of the framing simulator, `<ra>_<dec>_<fov>.jpg` in degrees (`fov` must be one of the allowed fields of view). Fetched once from CDS hips2fits by the server, then served from the on-disk cache; `502` when CDS is unavailable.
- `GET /api/skytonight/skymap` - Path of each target of tonight at the active location: `targets` (`alt` and `az` arrays), `times_utc` (the time of each sample; empty for results calculated before it was recorded), `timezone` and `constraints` (minimum altitude, horizon profile). See [SKYTONIGHT.md](SKYTONIGHT.md#sky-map).
- `GET /api/skytonight/data/dso` - Optional `catalogue` filter, plus the v1.4 advanced filters applied server-side before the result-set truncation: `size_min`, `size_max`, `sb_max`, `alt_window_min_deg`, `alt_window_start`, `alt_window_end`, `combination_id`, `fov_fit`, `max_integration_h`, and (v1.10) `moon_suited=true` for the targets that suit tonight's Moon. Malformed values are ignored rather than rejected. Each row carries `shooting_mode` (`narrowband`, `broadband` or `null`). See [SKYTONIGHT.md](SKYTONIGHT.md#advanced-dso-filters).
- `GET /api/skytonight/moon-advice` - Tonight's Moon-aware filter advice for the active location (v1.10): `level` (`dark`, `partial`, `moderate`, `moonlit`), `illumination_percent`, `moonless_hours`, `astro_night_hours`, `next_dark_date`, and with an optional `combination_id` an `equipment` part (`kind`: `mono_line`, `line`, `no_line`; `filter_name`). See [SKYTONIGHT.md](SKYTONIGHT.md#moon-aware-filter-advice).
- `GET /api/skytonight/data/bodies`
- `GET /api/skytonight/data/comets`
- `GET /api/skytonight/data/transients` - New supernovae, novae and other transients with their visibility tonight at the active location (v1.11): `state` (`off`, `pending`, `ready`), `through` (last day read), `stale`, `failure` (`refused`, `unreachable`, `unreadable` or `null`), `night`, `night_start`, `night_end`, `timezone`, `source_url` and `objects`. Each object carries `kind`, `magnitude` at its `discovered` date, `galaxy`, `nearby`, `observable`, `hours`, `max_altitude`, `best_time`, `moon_distance`, and the same Astrodex / plan / wishlist flags as the other tables. See [SKYTONIGHT.md](SKYTONIGHT.md#new-supernovae-and-novae).
- `GET /api/skytonight/transients/highlights` - The bright or nearby supernovae and novae of the last 30 days that are observable tonight, newest first, three at most (v1.11): `enabled`, `timezone`, `objects`
- `GET /api/skytonight/logs/<catalogue>` (admin)
- `GET /api/skytonight/logs/<catalogue>/exists`
- `GET /api/skytonight/target-debug`
- `GET /api/skytonight/recommendations` - Difficulty-aware "what to shoot tonight" recommendations, filtered by the user's `experience_level` preference. Params: `limit` (default 5, max 10), `lang` (mandatory for translated content).

## Weather, Moon, Sun, and Astronomy

- `GET /api/weather/forecast`
- `GET /api/weather/astro-analysis`
- `GET /api/weather/astro-current`
- `GET /api/weather/alerts`
- `GET /api/seeing-forecast`
- `GET /api/week-outlook` - The next seven nights of the active location, each scored over its dark hours (v1.11): `timezone`, `generated_at`, `best_date` (null when no night is good) and `nights` (`date` of the evening, `darkness`, `start`, `end`, `dark_hours`, `moonless_hours`, `moon_illumination_percent`, `available`, `score`, `verdict`, `good`, `confidence` `forecast` / `trend`, weather figures, `hours`). `{"status": "pending"}` (202) until computed. See [ASTROPHOTOGRAPHY.md](ASTROPHOTOGRAPHY.md#week-outlook-weatherweek_outlookpy).
- `GET /api/week-outlook/<night>/targets` - The best deep-sky targets of the night that begins on the evening of `<night>` (`YYYY-MM-DD`; 400 outside the nights of the outlook), computed on request for the active location.
- `GET /api/moon/report`
- `GET /api/moon/dark-window`
- `GET /api/moon/next-7-nights` - Moon planner for the next 7 nights (`next_7_nights`), plus `full_moons`: the next two Full Moons with their details (see [ASTROPHOTOGRAPHY.md](ASTROPHOTOGRAPHY.md#full-moons-astroweatherfull_moonspy)), and `new_moons`: the local times of the New Moons of the next 35 days.
- `GET /api/moon/phase-calendar` - Full calendar month of Moon phases (illumination, waxing/waning, near-new-moon flag) plus the month's principal phase timestamps, for the active location. Params: `year`, `month` (1-12); both are clamped to the allowed 2-month window (current month and the next one), and missing or malformed values fall back to the current month. Response includes `is_current_month`, `can_go_prev`, `can_go_next`, `today`, `days`, `principal_phases`. A Full Moon entry carries `full_moon` (distance, `supermoon` / `micromoon` / `blue_moon`, `folk_name`; see [ASTROPHOTOGRAPHY.md](ASTROPHOTOGRAPHY.md#full-moons-astroweatherfull_moonspy)).
- `GET /api/moon/tonight` - The Moon tonight for the active location: `time` (UTC instant described), `moon_up`, `colongitude_deg`, `subsolar_lat_deg`, `libration_lon_deg`, `libration_lat_deg`, `terminator` (`morning` / `evening`), `features` (name, type, lat, lon, `diameter_km`, `sun_altitude_deg`, `sunrise`), `lunar_x` (next appearances: `start`, `end`, `visible`, `best_time`, `best_moon_altitude_deg`), `timezone`, `location`. See [ASTROPHOTOGRAPHY.md](ASTROPHOTOGRAPHY.md#the-moon-tonight-astroweathermoon_physicalpy).
- `GET /api/planets/tonight` - The planets tonight for the active location: `time`, `night` (`start`, `end`, or `null` under the midnight sun), `planets` (per planet: `id`, `magnitude`, `illuminated_percent`, `diameter_arcsec`, `distance_au`, `elongation_deg`, `elongation_side`, `rise`, `transit`, `set`, `best_time`, `max_altitude_deg`, `visible`, `visible_from`, `visible_to`; Saturn adds `ring_tilt_deg` and `ring_face`), `jupiter` (`moons_time`, `moons` with `x` / `y` in Jupiter radii and `in_front`, `events` with `moon`, `type`, `start`, `end`, `jupiter_altitude_start_deg`, `jupiter_altitude_end_deg`, `visible`), `timezone`, `location`. Times are UTC. See [ASTROPHOTOGRAPHY.md](ASTROPHOTOGRAPHY.md#planets). Also returns `moon_diameter_arcsec`, and per planet `rotation_period_h`, `sub_earth_lat_deg` and `planetary_score` (`score` out of 10, `time`, `altitude_deg`, `seeing_arcsec`, `cloudy`; `null` for a planet too low or without a seeing forecast for the night).
- `GET /api/planets/imaging` - Planetary imaging with one of the user's active equipment combinations. Params: `combination_id` (default: the first usable one; 404 when the user has no usable combination with that id), `barlow` (one of 1, 1.5, 2, 2.5, 3, 4, 5; 400 otherwise). Response: `combinations` (`id`, `name` of the usable ones), `combination_id`, `barlow`, `barlow_choices`, `plan` (`null` without a usable combination: `focal_length_mm`, `aperture_mm`, `focal_ratio`, `pixel_size_um`, `image_scale_arcsec_per_px`, `resolution_arcsec`, `sampling` with `wavelength_nm` / `focal_ratio` / `barlow`, `planets` with `id` / `visible` / `diameter_arcsec` / `disc_px` / `extent_px` / `rotation_limit_s` (`null` when not limiting) / `roi_px`, `moon` with `diameter_arcmin` / `disc_px` / `fov_h_arcmin` / `fov_v_arcmin` / `columns` / `rows`). See [ASTROPHOTOGRAPHY.md](ASTROPHOTOGRAPHY.md#planetary-imaging-equipmentplanetary_imagingpy).
- `GET /api/aurora/predictions`
- `GET /api/iss/passes` - Returns ISS passes, solar transits, and lunar transits; all times in configured local TZ. Response includes `passes`, `solar_transits`, `lunar_transits`, `next_visible_passage`, `next_solar_transit`, `next_lunar_transit`, `total_passes`, `total_solar_transits`, `total_lunar_transits`.
- `GET /api/iss/location`
- `POST /api/iss/celestrak/restart` - Admin only. Clears the Celestrak block flag so the next crawl may query Celestrak again.
- `GET /api/css/passes` - Returns CSS (China Space Station, NORAD 48274/Tiangong) passes, solar transits, and lunar transits. Same response structure as ISS; includes `station: "CSS"` field.
- `GET /api/css/location`
- `POST /api/css/celestrak/restart` - Admin only. Same as the ISS one, for the CSS TLE crawl.
- `GET /api/sun/today`
- `GET /api/sun/next-eclipse`
- `GET /api/moon/next-eclipse`
- `GET /api/events/upcoming`
- `GET /api/events/planetary` - Oppositions, conjunctions, lunar occultations, elongations and retrograde periods of the year ahead for the active location. Conjunctions add `remarkable`, `best_time`, `best_separation_degrees` and `best_altitude_degrees` (`null` when the pair cannot be seen from there); a `Lunar Occultation` has `contacts` (`disappearance` / `reappearance`, each with `time`, `altitude_degrees`, `visible`, `limb`: `dark` or `lit`), `grazing` and `remarkable`, its `peak_time` being the first visible contact. See [ASTROPHOTOGRAPHY.md](ASTROPHOTOGRAPHY.md#conjunctions-and-occultations-astroweatherclose_approachespy).
- `GET /api/events/phenomena`
- `GET /api/events/solarsystem`
- `GET /api/astro/sidereal-time`
- `GET /api/astro/horizon-graph`
- `GET /api/tonight/best-window`
- `GET /api/sky-widget` - Current sky status for the sky status widget in the header: period of the night, sky score, active location name

## Spaceflight

- `GET /api/spaceflight/launches`
- `GET /api/spaceflight/astronauts`
- `GET /api/spaceflight/events`
- `GET /api/spaceflight/img/<filename>`
- `GET /api/spaceflight/launch/<launch_id>/vidurls` - Videos of a launch of the list that is being broadcast; an empty list for any other

## Connectors

- `GET /api/connectors` - List all registered connectors with installed/enabled state, module config, `target_modules` (app tabs the connector surfaces in), and a config block whose `SECRET_FIELDS` are masked (`****` + last 4, plus a `has_<field>` boolean). A connector on a shared MQTT connection also carries `connection_field` and `connection_options` (`[{id, name}]`)
- `POST /api/connectors/<name>/config` (admin) - Save one connector's config; merged server-side, `int` / `bool` fields coerced to their declared type, and a blank or still-masked secret means "keep current". Secrets are written to the connector secrets store, never to the configuration. A connector on a shared MQTT connection: 400 for an unknown connection id, or for a `client_id` another connector already uses on the same connection
- `GET /api/connectors/allsky/status` - AllSky sensor data: the variables of the last MQTT message from AllSky's Publish Data module, plus `_received_at` (when the board received it); `{}` while none arrived or the last one is older than 15 min. Requires the `sensor_data` module enabled
- `GET /api/connectors/allsky/health` - Run a per-module health check against the AllSky instance with the saved configuration (cached 2 minutes); accepts `?fresh=1` to bypass the cache
- `POST /api/connectors/allsky/health` - Quick reachability probe of `{"url": "..."}` before saving (the card's test button); http(s) only (admin)
- `GET /api/connectors/allsky/urls` - Return proxy URLs for all enabled AllSky modules; accepts `?date=YYYYMMDD`
- `GET /api/connectors/allsky/proxy` - Proxy an AllSky picture or timelapse through the backend; params: `module=<slug>` and optional `date=YYYYMMDD`. `404` when AllSky has no such file, `502` for any other error or content, `504` timeout
- `GET /api/connectors/mqtt/health` (admin) - One real MQTT connect against the saved connector's connection, with the module toggles (a connection picked on the card is tested through `POST /api/mqtt-connections/health`). A failed probe is a 200 with `reachable: false` and an `error` string
- `GET /api/connectors/mqtt/status` (admin) - What the publisher thread is doing: `enabled`, `connected`, `broker`, `last_publish_at`, `last_error`, `devices[]`, `messages_total` (read from the status file the thread writes, so any worker can answer)
- `POST /api/connectors/mqtt/publish` (admin) - Ask the publisher for a full republish (discovery + every state) on its next tick
- `POST /api/connectors/mqtt/remove` (admin) - Switch the connector off and purge every retained MyAstroBoard topic from the broker (Home Assistant drops the devices)

## MQTT connections

Brokers shared by the MQTT connectors (App settings -> Network). All admin-only; the password is never returned, not even in part: a fixed `********` mask and a `has_password` flag.

- `GET /api/mqtt-connections` (admin) - Every connection: `id`, `name`, `url`, `username`, `tls_insecure`, `password` (`********` when one is stored, nothing of it revealed), `has_password`, `used_by` (connector names)
- `POST /api/mqtt-connections` (admin) - Create from `{name, url, username?, password?, tls_insecure?}`; 201, or 400 with the reason (name required or taken, invalid URL...)
- `PUT /api/mqtt-connections/<connection_id>` (admin) - Edit; a blank or still-masked password keeps the stored one, a blank username drops it. 400 `password required for this broker` when the edit points to another broker without its password. 404 for an unknown id
- `DELETE /api/mqtt-connections/<connection_id>` (admin) - Delete; 409 `{error, used_by}` while a connector uses it
- `POST /api/mqtt-connections/health` (admin) - One real MQTT connect with `{url, username?, password?, tls_insecure?, id?}` as typed; a blank or masked password uses the stored one of connection `id` only when the form points to the broker it was typed for. `{id}` alone probes that saved connection (the connectors' picker). A failed probe is a 200 with `reachable: false` and an `error` string

## Object Lookup

- `GET /api/object/<path:identifier>`
- `GET /api/object-image/<filename>` - Serve a locally cached DSS2 sky image (object thumbnails, framing backgrounds), e.g. `10.684000_41.269000.jpg`; see [SKYTONIGHT.md](SKYTONIGHT.md#sky-image)

## Beginner Catalog

- `GET /api/beginner-catalog` - Curated beginner-friendly DSO catalog, enriched with `visible_tonight`/`astro_score`/`in_astrodex`/`in_plan`. Params: `lang` (mandatory), `visible_only` (default true; ignored if no SkyTonight results are cached yet).

## Astrodex

- `GET /api/astrodex`
- `GET /api/astrodex/map` - Flat list of geotagged pictures for the Photo Map sub-tab, gated by its own `map_private` config flag (independent from the general `private` sharing flag)
- `POST /api/astrodex/items` - 400 for a field of the wrong type or too long, here and on the routes below that write an item or a picture ([ASTRODEX.md](ASTRODEX.md#picture-data-model))
- `POST /api/astrodex/items/<item_id>/catalogue-name`
- `GET /api/astrodex/items/<item_id>`
- `PUT /api/astrodex/items/<item_id>`
- `DELETE /api/astrodex/items/<item_id>`
- `POST /api/astrodex/items/<item_id>/pictures` - `public_excluded: true` keeps the picture off the caller's [public page](PUBLIC_PAGE.md)
- `PUT /api/astrodex/items/<item_id>/pictures/<picture_id>` - Partial update; `public_excluded` as above, `false` puts the picture back
- `DELETE /api/astrodex/items/<item_id>/pictures/<picture_id>`
- `POST /api/astrodex/items/<item_id>/pictures/<picture_id>/main`
- `POST /api/astrodex/upload` - Multipart `file` (PNG, JPEG, WebP, GIF); returns its stored `filename`. `400` not a picture, `413` over 100 MB or [too many pixels](ASTRODEX.md#picture-size-limits), with a translated `error_key`
- `GET /api/astrodex/images/<filename>` (`?size=thumb` / `?size=medium`: a WebP preview, at most 400 / 1080 px; any other value serves the original)
- `GET /api/astrodex/check/<item_name>`
- `GET /api/astrodex/constellations`
- `GET /api/astrodex/catalogue-lookup`
- `GET /api/astrodex/collection/catalogues`
- `GET /api/astrodex/collection`

## Astrodex Stream (see docs/ASTRODEX_STREAM.md)

- `GET /api/astrodex/stream/urls` - The caller's personal stream URL and, unless the Astrodex is private, the shared one; `external_base_url_required: true` under Home Assistant ingress with no external base URL set
- `GET /api/astrodex/stream/<user_id>/<token>/current.jpg` - **No session cookie.** Current frame of one user's slideshow; the signed token is the credential. 404 when the connector is off or the token is wrong, 429 when rate limited
- `GET /api/astrodex/stream/shared/<token>/current.jpg` - **No session cookie.** Current frame of the slideshow of every user's pictures; 404 while the Astrodex is private
- `POST /api/connectors/astrodex_stream/rotate` (admin) - Rotate the signing secret: every stream URL handed out so far stops working

## MyAstroDisplay (see docs/MYASTRODISPLAY_API.md)

Every route answers 404 while the connector is off (its default).

- `GET /api/myastrodisplay/v1/info` - **No session cookie.** Discovery: server and API versions, poll interval
- `POST /api/myastrodisplay/v1/pair/start` - **No session cookie.** Open a pairing: 6-digit code to display and a pairing secret; 429 past 5 per minute per network, 503 when every pending pairing is claimed
- `GET /api/myastrodisplay/v1/pair/poll` - **No session cookie.** `Authorization: Bearer <pairing secret>`: 202 pending, 200 with the device token once, 410 expired
- `GET /api/myastrodisplay/v1/summary` - **No session cookie.** `Authorization: Bearer <device token>`: everything the screen shows; ETag / 304, 401 unknown or revoked token, 429 past one per 30 s per screen, 503 before the location's first cache run
- `GET /api/myastrodisplay/devices` - The caller's screens, the locations they can show, the per-user cap and the server address to enter on a screen
- `POST /api/myastrodisplay/devices/pair` - Claim the code a screen displays (`code`, `name`); 400 invalid code, 409 at the cap, 429 past 5 per minute per address
- `PATCH /api/myastrodisplay/devices/<device_id>` - Rename one of the caller's screens and/or set `location_mode` (`default`, `fixed`, `rotation`) and `location_ids`, and/or `display` (brightness and night dimming, see [MYASTRODISPLAY_API.md](MYASTRODISPLAY_API.md#the-summary-payload))
- `DELETE /api/myastrodisplay/devices/<device_id>` - Revoke one of the caller's screens
- `GET /api/myastrodisplay/admin/devices` (admin) - Every screen of the instance with its owner's display name
- `DELETE /api/myastrodisplay/admin/devices/<user_id>/<device_id>` (admin) - Revoke anybody's screen

## MyAstroShine integration (see docs/MYASTROSHINE.md)

Astrodex <-> MyAstroShine image round-trip. Not a `BaseConnector` - config lives under `config.connectors.myastroshine` but the routes and UI are Astrodex-side.

- `GET /api/astrodex/integration/status` - `{ enabled: bool }` - drives the per-photo "Send to MyAstroShine" button
- `GET|POST /api/connectors/myastroshine/health` - Best-effort reachability probe of `<url>/api/health` (loopback / link-local / unspecified / multicast refused). GET probes the saved URL, POST the one in the body (admin). The card's config is served by the shared connector routes above
- `POST /api/astrodex/integration/handoff` - Mint a signed, single-use handoff token for one of the caller's own pictures; returns `{ handoff, myastroshine_url, open_url }`
- `GET /api/astrodex/integration/source?handoff=<token>` - **No session cookie** (MyAstroShine container calls it). Source picture metadata for a valid handoff: how it was taken, without its location nor its notes
- `GET /api/astrodex/integration/source/image?handoff=<token>` - **No session cookie.** Source image bytes
- `POST /api/astrodex/integration/enhanced` - **No session cookie.** `multipart/form-data` (`handoff`, `payload`, `image`) + `X-Webhook-Signature: v2=<hex>` (`sha256=<hex>` from earlier versions, [details](MYASTROSHINE.md#enhanced-upload-signature)). Creates a duplicated picture on the same item; `201` / `401` bad signature or handoff / `403` account deleted or read-only / `409` handoff already consumed / `404` item or picture gone / `413` image too large

## Plan My Night

- `GET /api/plan-my-night/list`
- `GET /api/plan-my-night`
- `PATCH /api/plan-my-night`
- `POST /api/plan-my-night/targets`
- `PUT /api/plan-my-night/targets/<entry_id>`
- `POST /api/plan-my-night/targets/<entry_id>/reorder`
- `DELETE /api/plan-my-night/targets/<entry_id>`
- `DELETE /api/plan-my-night/clear`
- `DELETE /api/plan-my-night/clear-all`
- `POST /api/plan-my-night/targets/<entry_id>/add-to-astrodex`
- `GET /api/plan-my-night/export.csv`
- `GET /api/plan-my-night/export.pdf`
- `GET /api/plan-my-night/optimize` - Preview a reordering and initial delay that maximize each target's overlap with its real visibility window for the night
- `POST /api/plan-my-night/optimize/apply` - Apply a previewed optimized order and initial delay to the plan

## Observation Log (see docs/OBSERVATION_LOG.md)

- `GET /api/observation-sessions` - Own sessions (newest observation date first) + minimal stats
- `POST /api/observation-sessions`
- `GET /api/observation-sessions/<session_id>`
- `PUT /api/observation-sessions/<session_id>`
- `DELETE /api/observation-sessions/<session_id>` - Deletes the session and its entries; linked Astrodex items/pictures are never touched
- `POST /api/observation-sessions/import/preview` (user) - Group FITS header records read by the browser into a reviewable import (see docs/OBSERVATION_LOG.md#import-from-fits-files)
- `POST /api/observation-sessions/import` (user) - Apply a reviewed FITS import: completes the nights already logged at this place, the others go into one new session
- `GET /api/fits-mappings` - Cameras, filters and names remembered by the FITS import
- `DELETE /api/fits-mappings/<kind>/<mapping_id>` (user) - Forget one remembered camera (`equipment`), filter (`filters`) or name (`objects`)
- `POST /api/observation-sessions/from-plan` - Seed/merge a session from a Plan My Night plan (works on `current` **and** `previous` plans); reuses an existing night of the same date, or appends a new one
- `POST /api/observation-sessions/<session_id>/nights` - Add another night to a multi-night session (v1.3.1)
- `PUT /api/observation-sessions/<session_id>/nights/<night_id>` - Update one night's conditions/notes (v1.3.1)
- `DELETE /api/observation-sessions/<session_id>/nights/<night_id>` - Refused while it's the session's last remaining night, or while any entry still points at it (v1.3.1)
- `POST /api/observation-sessions/<session_id>/entries` - Side effect: auto-registers the target in Astrodex when `frame_count > 0`
- `PUT /api/observation-sessions/<session_id>/entries/<entry_id>` - Same auto-registration whenever `frame_count` newly becomes `> 0`
- `DELETE /api/observation-sessions/<session_id>/entries/<entry_id>`
- `POST /api/observation-sessions/<session_id>/entries/<entry_id>/astrodex-picture` - Manual attach of an image already uploaded through `POST /api/astrodex/upload`; the notes of the entry are not copied to the picture. `public_excluded: true` keeps it off the [public page](PUBLIC_PAGE.md)
- `POST /api/observation-sessions/<session_id>/attachments` - Upload + record a generic session attachment (image/PDF/text/Word) in one step (v1.3.1); same `400` / `413` answers as `POST /api/astrodex/upload`
- `GET /api/observation-sessions/attachments/<filename>` - Serve an attachment file, ownership-checked (v1.3.1)
- `PUT /api/observation-sessions/<session_id>/attachments/<attachment_id>` - Set/clear an attachment's custom display name (v1.3.1)
- `DELETE /api/observation-sessions/<session_id>/attachments/<attachment_id>` - Remove an attachment's record and file (v1.3.1)
- `GET /api/observation-sessions/<session_id>/export.pdf` - One session as a PDF (common info + every logged target, with its attached photo when there is one)
- `GET /api/observation-sessions/export.pdf` - Every own session as one PDF (cover + summary + per-session pages); optional `from_date`/`to_date`/`order` (`asc`/`desc`, default `asc`)

## Exports to other tools (see docs/EXPORTS.md)

- `GET /api/exports/formats` - The registered export formats per kind (`targets`, `acquisition`), for the Export menus (v1.10)
- `GET /api/plan-my-night/export/<format_key>` - The current plan (optional `combination_id`) as a target list: `nina` or `stellarium` (also `csv`)
- `GET /api/wishlist/export/<format_key>` - The wishlist as a target list: `csv`, `nina`, `stellarium`
- `POST /api/skytonight/export/<format_key>` - The SkyTonight rows posted as `{"targets": [{name, catalogue, ra, dec, type, constellation}]}` (at most 1000) as a target list
- `GET /api/observation-sessions/<session_id>/entries/<entry_id>/export/<format_key>` - What was captured on one log target as text to paste: `astrobin` or `caption`; returns `{format, content, filename}`
- `GET /api/astrodex/items/<item_id>/export/<format_key>` - Every log entry linked to one Astrodex object, nights together, as `astrobin` or `caption` text

All accept `lang`. Unknown format: 400. Nothing to export (no target with a fixed position, no frames logged): 404 with `reason: "empty"`.

## Session Analytics and Wishlist (see docs/SESSION_ANALYTICS.md)

All self-scoped: a user only ever sees aggregates of their own Observation Log and Astrodex.

- `GET /api/session-analytics/summary` - Integration hours (lifetime/year/month), monthly series, distinct objects, object-type and constellation breakdowns, equipment usage, top targets, plus the separately-labelled Astrodex collection size; optional `year`
- `GET /api/session-analytics/sky-coverage` - Captured objects placed on an RA/Dec grid, the count and names of those that could not be placed, and the never-visible declination bound for the active location
- `GET /api/session-analytics/conditions` - Rated entries joined to their night's seeing/transparency/SQM/Moon, plus bucketed averages carrying their own sample counts
- `GET /api/session-analytics/best-months` - Dark and moonless-dark hours available per month at the active location, next to the hours the user actually logged; **not** a weather statistic; optional `year`
- `GET /api/wishlist` - Wishlist items with derived captured state, progress counters and next-visibility figures; optional `sort` (`visibility`/`priority`/`name`) and `visibility=0` to skip the ephemeris pass
- `POST /api/wishlist` (user) - Add targets; body is always `{"targets": [...]}`; returns the added items plus duplicate/invalid/full skip counts
- `PATCH /api/wishlist/<item_id>` (user) - Update `priority` or `notes`
- `DELETE /api/wishlist/<item_id>` (user) - Remove one item
- `POST /api/wishlist/archive-captured` (user) - Remove every item currently derived as captured

## Imaging projects (see docs/IMAGING_PROJECTS.md)

Self-scoped; progress is computed on read from the user's own Observation Log entries linked to each project.

- `GET /api/imaging-projects` - Projects with their progress (total, per filter, nights); with the season outlook (tonight, next window, end of season) and tonight's Moon level at the active location unless `outlook=0`
- `POST /api/imaging-projects` (user) - Create a project (target, `combination_id`, `goal_minutes`, `filter_goals`, `notes`, `wishlist_item_id`); `link_existing: true` links the earlier unlinked log entries on its target
- `GET /api/imaging-projects/tonight` - Projects in progress up tonight, most urgent first, with the filter advised for tonight's Moon
- `GET /api/imaging-projects/<project_id>` - One project with its progress and the log entries that count towards it
- `PATCH /api/imaging-projects/<project_id>` (user) - Update `status`, `combination_id`, `goal_minutes`, `filter_goals` or `notes`
- `DELETE /api/imaging-projects/<project_id>` (user) - Delete a project; its log entries are kept, unlinked
- `PUT /api/imaging-projects/<project_id>/framing` (user) - Save the framing from the simulator (`ra_deg`, `dec_deg`, `rotation_deg`, `combination_id`)
- `DELETE /api/imaging-projects/<project_id>/framing` (user) - Forget the saved framing

## My Progress (see docs/MY_PROGRESS.md)

Self-scoped and computed on read from the user's own Observation Log and Astrodex.

- `GET /api/session-analytics/year-review` - Every screen of one year in review (totals, target of the year, best night, equipment, catalogue progress, picture montage); optional `year` (default: the year just ending, or the latest year with data)
- `GET /api/achievements` - Badges with progress and earned date, next milestones within reach, catalogue counters with picture filenames
- `POST /api/achievements/seen` - Body `{"ids": [...]}`; remembers the earned badges the user has seen (preference `achievements_seen`)
- `GET /api/achievements/challenges` - Seasonal challenges and the next Messier marathon for the active location
- `GET /api/achievements/missing-tonight` - Objects of a badge catalogue (`catalogue`) not captured yet and observable tonight; optional `limit` (max 30)

## Profile and Community (see docs/COMMUNITY.md)

Profile routes are self-service (any signed-in role, read-only included) and keep working when
the admin turns the Community off. The `/api/community/*` routes answer 404 with
`error_key: community.disabled` when it is off, and only ever return members who joined, with
the profile blocks they show.

- `GET /api/profile` - The caller's profile (display name, bio, avatar, Community choices), the identity the others see, the limits, and whether the Community is on and pictures are shared
- `PUT /api/profile` - Partial update of `display_name`, `bio` and `community` (`listed`, `show_stats`, `show_badges`, `show_pictures`, `show_equipment`, `show_activity`); 400 with an `error_key` for an invalid or already used name
- `POST /api/profile/avatar` - Multipart `file` (PNG, JPEG, WebP, GIF; 8 MB max): cropped to a 256 px square WebP, metadata removed; replaces the previous picture
- `DELETE /api/profile/avatar` - Remove the picture; the generated initials picture takes its place
- `GET /api/users/<user_id>/avatar` - A member's picture, or a generated initials SVG; long-cached when called with the `v` parameter from `avatar_url`
- `GET /api/profile/public-page` - The settings of the caller's [public page](PUBLIC_PAGE.md) (not read-only accounts), with what the editor needs: the sites to choose from, the pictures and which ones are excluded, the full address and what is wrong with it (`address_notice`: `none`, `local`, `http` or null)
- `PUT /api/profile/public-page` - Partial update of `enabled`, `slug`, `title`, `about`, `indexable`, `location_id`, `show_gallery`, `show_stats`, `show_badges`, `show_equipment`, `show_conditions`; 400 with an `error_key` for an invalid value or an address that cannot be used, 403 to open a page while the administrator has them off
- `DELETE /api/users/<user_id>/profile` (admin) - Moderation: clear a member's display name, bio and picture, and close their public page with its address and texts
- `GET /api/community/members` - Members who joined, in alphabetical order (identity, bio, membership date - no figures), and whether the caller joined
- `GET /api/community/members/<user_id>` - One member's profile with only the blocks they show (`stats`, `badges`, `pictures`, `equipment`, `activity`); 404 for a member who did not join, except for the caller's own preview
- `GET /api/community/activity` - The activity feed (one entry per member and day, newest first) and the shared "together" totals; cached for one minute. Admins also get `account_count`

## Equipment

Every `DELETE` below answers `404` for an item that is not the caller's, and `409` while it is in use
([EQUIPMENT.md](EQUIPMENT.md#equipment-sharing)).

- `GET /api/equipment/telescopes`
- `POST /api/equipment/telescopes`
- `GET /api/equipment/telescopes/<telescope_id>`
- `PUT /api/equipment/telescopes/<telescope_id>`
- `DELETE /api/equipment/telescopes/<telescope_id>`
- `GET /api/equipment/cameras`
- `POST /api/equipment/cameras`
- `GET /api/equipment/cameras/<camera_id>`
- `PUT /api/equipment/cameras/<camera_id>`
- `DELETE /api/equipment/cameras/<camera_id>`
- `GET /api/equipment/mounts`
- `POST /api/equipment/mounts`
- `GET /api/equipment/mounts/<mount_id>`
- `PUT /api/equipment/mounts/<mount_id>`
- `DELETE /api/equipment/mounts/<mount_id>`
- `GET /api/equipment/filters`
- `POST /api/equipment/filters`
- `GET /api/equipment/filters/<filter_id>`
- `PUT /api/equipment/filters/<filter_id>`
- `DELETE /api/equipment/filters/<filter_id>`
- `GET /api/equipment/accessories`
- `POST /api/equipment/accessories`
- `GET /api/equipment/accessories/<accessory_id>`
- `PUT /api/equipment/accessories/<accessory_id>`
- `DELETE /api/equipment/accessories/<accessory_id>`
- `GET /api/equipment/combinations`
- `POST /api/equipment/combinations`
- `GET /api/equipment/combinations/<combination_id>`
- `PUT /api/equipment/combinations/<combination_id>`
- `DELETE /api/equipment/combinations/<combination_id>`
- `POST /api/equipment/fov-calculator`
- `GET /api/equipment/summary`

