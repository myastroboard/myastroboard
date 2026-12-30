# Spaceflight Tracker

The **Spaceflight** tab keeps you connected to what is happening above the atmosphere: rocket launches, current ISS crew, orbital transits, and upcoming space events.

---

## Tab layout

| Sub-tab | Content |
|---------|---------|
| **Launches** | Upcoming and recent rocket launches with details and video links |
| **Astronauts** | Crew currently in orbit |
| **Space Events** | Spacewalks, dockings, and mission milestones |
| **Orbital stations** | ISS and Tiangong (CSS) side by side: real-time position, pass predictions and solar/lunar transits for your location |

---

## Launches

**Module**: `backend/space/spaceflight_tracker.py`

**Data source**: [Launch Library 2 (The Space Devs)](https://thespacedevs.com/llapi)

**API base**: `https://ll.thespacedevs.com/2.2.0/`

**Cache TTL**: 2 hours (`CACHE_TTL_SPACEFLIGHT_LAUNCHES`).

Launch Library 2 is the de-facto standard for launch data. The free tier allows ~15 requests/hour; MyAstroBoard's cache keeps live calls minimal.

### What is displayed

| Field | Description |
|-------|-------------|
| Mission name | Launch or payload name |
| Agency/provider | Launch operator (SpaceX, ULA, Roscosmos...) |
| Vehicle | Rocket family and variant |
| Launch site | Pad location |
| NET | No Earlier Than date-time (in your local timezone) |
| Status | `Go`, `TBD`, `Hold`, `Success`, `Failure`, `Partial Failure` |
| Launch video | Embedded webcast URL (YouTube, SpaceflightNow...) |
| Mission image | Launch patch or vehicle image (cached locally) |

### Image caching

The pictures of launches, astronauts and events are downloaded from the LL2 CDN and served locally via `GET /api/spaceflight/img/<filename>`: the browser never contacts the CDN. A `.url` sidecar file is written alongside each image so it can be re-fetched if deleted.

Only a real picture (JPEG, PNG, GIF, WebP or AVIF, 30 MB at most) at a public `https` address is stored. When a download fails, the card is shown without its picture until the next refresh.

### Rate limiting

If the LL2 API returns HTTP 429 (rate limit), no call is made to any of its endpoints for the time it asks for, between 1 minute and 1 hour (`_BACKOFF_TTL = 3600 s`, also used when it gives none): the free-tier quota is one for the whole API. After another failure, only the endpoint that failed waits, for 15 minutes. The log gets one warning when a call fails, and none while waiting.

A refresh makes several calls: upcoming and past launches, or the stations, their crews and the astronauts. When only some of them succeed, what the others would have given stays as it was until the next refresh.

### Unexpected data

A record without the expected form is left out and the others are shown. When no record of a list can be used, the list already in the cache stays.

### Video URLs

`GET /api/spaceflight/launch/<launch_id>/vidurls` returns the video stream URLs of a launch being broadcast (`webcast_live`), fetched on demand and kept for 15 minutes. For any other launch the list is empty and the API is not called, which keeps its quota for the lists.

Links received from Launch Library (videos, news, Wikipedia) are kept only when they are `http(s)://` addresses (`backend/utils/web_links.py`).

---

## Astronauts

**Module**: `backend/space/spaceflight_tracker.py`

**Cache TTL**: 6 hours (`CACHE_TTL_SPACEFLIGHT_ASTRONAUTS`).

Fetches from Launch Library 2 the list of all people currently in orbit:

| Field | Description |
|-------|-------------|
| Name | Astronaut full name |
| Agency | Space agency |
| Vehicle | Spacecraft they arrived on |
| Role | Mission role (Commander, Flight Engineer...) |
| Days in space | Days since launch |
| Profile image | Locally cached from LL2 CDN |

**API**: `GET /api/spaceflight/astronauts`

---

## Space events

**Module**: `backend/space/spaceflight_tracker.py`

**Cache TTL**: 2 hours (`CACHE_TTL_SPACEFLIGHT_EVENTS`).

Space events include EVAs (spacewalks), dockings, undockings, and other mission milestones tracked by Launch Library 2.

**API**: `GET /api/spaceflight/events`

---

## ISS passes

**Module**: `backend/space/iss_passes.py`

**Cache TTL**: 6 hours (`CACHE_TTL_ISS_PASSES`).

### TLE data

Pass prediction requires up-to-date Two-Line Element (TLE) data. The service tries three sources in priority order:

| Priority | Source | Notes |
|----------|--------|-------|
| 1 | Celestrak GP catalog | Authoritative, NORAD #25544 |
| 2 | tle.ivanstanojevic.me | Independent aggregator |
| 3 | api.wheretheiss.at | Independent aggregator |

TLE data is cached locally in `data/cache/iss_tle_cache.json` and reused for up to **6 hours**
(`ISS_TLE_MAX_AGE_SECONDS`) before a new fetch. (Skyfield's own ephemeris files are stored
separately under `data/cache/skyfield/`.) If every source fails, or the fetch is in cooldown, the
last cached TLE is used whatever its age, and a warning with that age is logged.

Elements are only used, and stored, when they are those of the station (its NORAD number), intact (the
checksum of both lines) and describe an orbit a station can have (`backend/space/tle.py`). Otherwise the
source counts as failed and the next one is asked.

When Celestrak answers anything but 200, Celestrak queries stop and the other sources are used:

- **5xx (server overloaded)**: the pause lifts on its own. Celestrak is asked again after 6 hours,
  then 12 hours, then every 24 hours while it stays overloaded; the banner shows the retry time.
- **4xx, or 3 timeouts in a row** (this server may be blocked): the pause lasts until an admin
  clears it with `POST /api/iss/celestrak/restart` (`/api/css/celestrak/restart` for the CSS); the
  banner offers the button to admins only.

### Pass prediction algorithm

**Library**: [Skyfield](https://rhodesmill.org/skyfield/) with `EarthSatellite` propagation (SGP4 model).

The service predicts passes over a **20-day window** (max 30) from the configured location.

For each pass:

| Field | Description |
|-------|-------------|
| `start_time` / `peak_time` / `end_time` | Rise, highest point and set, in local timezone |
| `start_altitude_deg` / `peak_altitude_deg` / `end_altitude_deg` | Elevation above the horizon |
| `start_azimuth_deg` / `peak_azimuth_deg` / `end_azimuth_deg` | Direction, with `*_azimuth_cardinal` (N, NE...) |
| `duration_minutes` | Visible duration |
| `visibility_day_night` | Sky at the observer: `Astronomical Night`, `Nautical Twilight`, `Civil Twilight`, `Twilight` or `Daylight` |
| `sun_altitude_deg` | Sun altitude at the pass |
| `visibility_score` | 0-100 quality score (altitude, duration, sky darkness) |

`passes` only lists **visible** passes (`pass_type: "visible"`): the station sunlit while the
observer's sky is dark enough.

Passes with max altitude < 10° (`MIN_EVENT_ALTITUDE_DEG`) are filtered out.

**Visible passes** require:
- ISS illuminated by the Sun
- Observer in darkness (Sun altitude < −4°, `MAX_VISIBLE_SKY_SUN_ALTITUDE_DEG`)

### Solar transits

A **solar transit** occurs when the ISS passes directly in front of the solar disk. This is a rare photographic opportunity.

The service refines transit timing to 0.1 s resolution (`SOLAR_TRANSIT_REFINE_SAMPLE_SECONDS`) and checks whether the ISS angular path crosses the Sun's angular disk (radius ≈ 0.267°).

### Lunar transits

Similarly, a **lunar transit** occurs when the ISS crosses the lunar disk. Both transit types are returned separately in the API response.

### ISS real-time location

`GET /api/iss/location` returns the current ISS ground position (latitude, longitude, altitude, velocity). The ground track ±50 minutes is computed once per **5 minutes** (server-side cache `_TRACK_CACHE_TTL_SECONDS = 300`) to reduce SGP4 computation.

### API endpoints

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/api/iss/passes` | Upcoming passes, solar transits, and lunar transits |
| `GET` | `/api/iss/location` | Real-time ISS position and ground track |
| `POST` | `/api/iss/celestrak/restart` | Clear the Celestrak block flag (admin only) |

The `/api/iss/passes` response includes:

| Key | Content |
|-----|---------|
| `passes` | List of predicted passes |
| `solar_transits` | List of solar transit events |
| `lunar_transits` | List of lunar transit events |
| `next_visible_passage` | Next visible pass |
| `next_solar_transit` | Next solar transit |
| `next_lunar_transit` | Next lunar transit |
| `total_passes` / `total_solar_transits` / `total_lunar_transits` | Counts |

---

## Tiangong (CSS) passes

**Module**: `backend/space/css_passes.py` (`CSSPassService`, NORAD 48274)

**Cache TTL**: 6 hours (`CACHE_TTL_CSS_PASSES`).

An independent mirror of the ISS service above: Celestrak then tle.ivanstanojevic.me for the TLE, the same check of the elements and the same Celestrak back-off (its own
state and `css_tle_cache.json`), same pass, solar transit and lunar transit computation, same
response shape with `station: "CSS"`. Endpoints: `GET /api/css/passes`, `GET /api/css/location`,
`POST /api/css/celestrak/restart` (admin only).

---

## Push notification triggers

| Trigger | Event | Default lead |
|---------|-------|-------------|
| N3 | ISS solar or lunar transit | 10 min |
| N8 | CSS solar or lunar transit | 10 min |

See [NOTIFICATIONS.md](NOTIFICATIONS.md) for the full notification system.
