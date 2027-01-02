# Astrophotography Tab

The **Astrophotography** tab is the central planning dashboard. It consolidates every piece of data an astrophotographer needs to decide whether to observe tonight and what to expect.

---

## Tab layout

| Sub-tab | Content |
|---------|---------|
| **Astro weather** | Summary conditions card, [the week ahead](#week-outlook-weatherweek_outlookpy) and best imaging window |
| **Window** | Detailed best-window breakdown (3 modes) |
| **Moon** | Lunar phase, position, the Moon tonight (terminator formations, libration, Lunar X and V), 7-night planner, monthly phase calendar |
| **Planets** | Each planet tonight (best time, height, rise / transit / set, magnitude, phase, apparent diameter, Saturn's rings) and Jupiter's moons with their transits, shadows and eclipses |
| **Sun** | Solar times, twilight windows, next eclipse |
| **Aurora** | Kp index, geomagnetic forecast, visibility assessment |
| **Calendar** | Upcoming celestial events (planetary, meteor showers, phenomena) |

---

## Best imaging window

**Module**: `backend/astroweather/moon_astrotonight.py`

**Class**: `AstroTonightService`

**Cache TTL**: 3 hours (`CACHE_TTL_BEST_WINDOW`).

The best imaging window is the longest continuous block of time where the sky is **astronomically dark** and **moonlight is minimal**, according to three selectable modes.

### What "astronomical night" means

Astronomical night begins when the Sun's altitude drops below **−18°** (astronomical dusk) and ends at **−18°** on the way back up (astronomical dawn). Only during this window can faint deep-sky objects be properly imaged.

| Twilight type | Sun altitude | Notes |
|---------------|-------------|-------|
| Civil twilight | 0° to −6° | Sky still blue |
| Nautical twilight | −6° to −12° | Horizon visible at sea |
| Astronomical twilight | −12° to −18° | Sky not yet fully dark |
| **True astronomical night** | **< −18°** | Required for deep-sky imaging |

### The three window modes

| Mode | Moon constraint | Use case |
|------|----------------|----------|
| `strict` | Moon must be **below the horizon** | Maximum darkness; works well near full moon |
| `practical` | Moon altitude **< 5°** | Tolerates a Moon just above the horizon around moonrise/moonset |
| `illumination` | Moon illumination **< 15%** | New moon neighbourhood; moon may be above horizon but is dim |

All three modes use Sun < −18° as the primary constraint. The scan steps through the night in 5-minute steps and keeps each mode's longest continuous block. The API returns all three simultaneously (`?mode=all`) and the UI shows one card per mode.

### Score

The window score (0-100) only reflects the length of the window found for that mode:

| Window length | Score |
|---|---|
| 6 h or more | 100 |
| 4 to 6 h | 85 |
| 2 to 4 h | 65 |
| under 2 h | 40 |
| no window (full moon, high latitude in summer, polar day) | 0 |

### API endpoint

`GET /api/tonight/best-window?mode=strict|practical|illumination` (default `strict`) returns one
mode, read from that mode's cache slot for the user's active location; `?mode=all` returns the
three under `modes`:

```json
{
  "modes": {
    "strict": {
      "location": { "id": "...", "name": "..." },
      "mode": "strict",
      "best_window": {
        "start": "2026-01-30 22:15", "end": "2026-01-31 04:40",
        "duration_hours": 6.42, "moon_condition": "strict", "score": 100
      },
      "units": { "times": "local timezone", "duration": "hours", "score": "0-100" }
    },
    "practical": { "...": "same shape" },
    "illumination": { "...": "same shape" }
  }
}
```

With no window, `start` and `end` are `"Not found"`, `moon_condition` is `"unfavorable"` and
`score` is 0. While a slot is not computed yet the mode answers `{"status": "pending", ...}` (202
for a single mode).

---

## Week outlook (`weather/week_outlook.py`)

**The Week Ahead** answers "which night do I keep free this week?": seven nights side by side on the
Astro weather sub-tab, each with its score, a verdict, the clear sky, its dark hours without the Moon,
the wind and the risk of dew. A sentence above them names the best one. Select a night to open its
hours one by one and its best deep-sky targets.

Seeing and transparency count in the score, and are shown once a night is open, not on its tile. They
are estimates drawn from the Open-Meteo forecast (wind, stability of the air, jet stream, humidity...),
not the 7Timer seeing, which stops after about three days: a figure on the tile of a night six days
away would look more exact than it is.

### How a night is scored

- A night runs from dusk to dawn, never by calendar day: its darkness is the time the Sun spends
  below -18°, found to the minute. Where the night never gets that dark (high latitudes in summer)
  the nautical or civil twilight is used instead and the night says so; without even that, it is
  shown as having no dark night.
- The score is the mean, over the dark hours, of the hourly
  [observation score](WEATHER.md#the-observation-score-single-source-of-truth): the same 0-10 scale
  as tonight's. The score does not count the Moon, which matters or not depending on the target and
  the filter: the hours of darkness without it are shown next to the score.
- Nothing is filled in. A night the forecast covers for less than three quarters of its dark hours
  is shown without a score.
- The first three nights are a **forecast**, the others a **trend**: they are drawn lighter, and no
  sentence or notification promises them.

### The verdict

| Verdict | When |
|---|---|
| Rain or snow | at least a third of the dark hours with 0.1 mm or more |
| Overcast / Partly cloudy | clear sky under 25 % / under 60 % on average |
| Clear, but bright Moon | a good score, the Moon at least half lit and up for most of the night |
| Clear | a good score (6 or more) |
| Clear, but windy / hazy / unsteady air | clear enough, but the score stays under 6: the weakest of tracking stability, transparency and seeing is named |

### The best night

The best night has a good score (6 or more), no rain in its verdict, and at least three hours of
darkness left (or half of its own darkness when it is shorter). Nights within one point of the
highest score are equal as far as a forecast can tell: the one with the most hours without the Moon
wins. When no night is good, none is named.

The same night is announced by the [N10 notification](NOTIFICATIONS.md#trigger-ids) (off by default)
and published to Home Assistant as `best_night` ([HOME_ASSISTANT.md](HOME_ASSISTANT.md)).

### The targets of a future night

Opening a night computes its eight best deep-sky targets (`skytonight/night_targets.py`) with the
same constraints, horizon and AstroScore as [SkyTonight](SKYTONIGHT.md), for the darkness of that
night. It runs on request, for that night only, and is remembered until the dataset, the constraints
or the location change. SkyTonight itself still only computes tonight.

### API endpoints

- `GET /api/week-outlook`: `nights` (seven at most, each with its `hours`), `best_date`, `timezone`,
  `generated_at`; `{"status": "pending"}` (202) until the first computation.
- `GET /api/week-outlook/<night>/targets`: the best targets of the night that begins on the evening
  of `<night>` (`YYYY-MM-DD`, a night of the outlook).

**Cache TTL**: 3 hours (`CACHE_TTL_WEEK_OUTLOOK`), one Open-Meteo request per location.

---

## Moon

**Modules**: `backend/astroweather/moon_phases.py`, `backend/astroweather/moon_physical.py`, `backend/astroweather/moon_planner.py`, `backend/astroweather/moon_eclipse.py`

**Cache TTL**: 2 hours (`CACHE_TTL_MOON_REPORT`).

### Moon report (`astroweather/moon_phases.py`)

`MoonService` computes:

| Field | Description |
|-------|-------------|
| `phase_name` | Named phase (New Moon, Waxing Crescent, First Quarter...) |
| `illumination_percent` | Fraction of disk illuminated (0-100 %) |
| `distance_km` | Geocentric distance |
| `altitude_deg` / `azimuth_deg` | Current topocentric position |
| `next_moonrise` / `next_moonset` | Next rise and set times |
| `next_full_moon` / `next_new_moon` | Timestamps of next phase extremes |
| `next_dark_night_start/end` | Next window where Sun < −18° AND Moon below horizon |
| `next_full_moon_details` | Supermoon / micromoon / Blue Moon flags and traditional name of the next Full Moon (see [Full Moons](#full-moons-astroweatherfull_moonspy)) |

**Libraries used**: `astronomy` (Astronomy Engine) for rise/set and phase search; `astropy` for AltAz position.

### Moon planner (`astroweather/moon_planner.py`)

7-night forecast table. For each night it computes moonrise, moonset, illumination, and whether there is a usable dark window. This lets astrophotographers pick the best night within the coming week.

**API**: `GET /api/moon/next-7-nights`

### The Moon tonight (`astroweather/moon_physical.py`)

A panel under the Moon report, for whoever points a telescope at the Moon itself. It is described
at one instant: now if the Moon is at least 10° high with the Sun below -6°, otherwise the first
such moment of the next 24 hours (the panel says when, or that the Moon is not well placed).

| Line | What it is |
|------|------------|
| Sun colongitude | Selenographic colongitude of the Sun, `c0 = 90 - l0` (Meeus, *Astronomical Algorithms*, ch. 53): the sunrise line lies at longitude `-c0`, so c0 is about 0° at First Quarter, 90° at Full Moon, 180° at Last Quarter |
| Terminator | Sunrise (waxing, c0 from 270° to 90°) or sunset (waning) |
| Libration | Selenographic longitude and latitude of the sub-Earth point (geocentric): the limb turned towards us |
| Near the terminator | The 12 largest named formations where the local Sun is between 0° and 12° high, and at most 80° from the disc centre (the limb hides relief), with the Sun's altitude and whether it is rising or setting there |
| Lunar X and V | The next two appearances, the best moment to see each from the active location (Moon at least 10° high, Sun below -6°), or "not visible from here" |

**How it is computed.** The orientation of the Moon is the IAU 2009 rotation model (Archinal et al.
2011), with the coefficients NAIF publishes in `pck00010.tpc`; positions of the Sun, the Earth and the
Moon come from astropy's built-in ephemeris. The local Sun altitude at a point is
`sin h = sin b0 sin lat + cos b0 cos lat sin(c0 + lon)`. Checked against JPL Horizons (Moon, quantities
14 and 15, `MOON_ME` frame): libration and sub-solar point within 0.01°, that is under a minute of
colongitude.

**Lunar X and V.** The X forms on the rims of Blanchinus, La Caille and Purbach (about 25° S, 1° E), the
V near Ukert, a few hours before First Quarter. The generic prediction is a colongitude of 358.0° ±
1.2° (D. M. F. Chapman, *The Lunar X Files*, JRASC); the spread comes from the Sun's latitude on the
Moon. The app therefore times the X as the local Sun reaching, at the X, the altitude it has there at
colongitude 358.0° with the Sun on the lunar equator (-0.91°). This matches the times the ALPO Lunar
Section publishes for the X and V within a quarter of an hour; the effect then lasts about 3 hours.

**Formation names** come from the IAU Gazetteer of Planetary Nomenclature (USGS Astrogeology, public
domain), vendored in `backend/catalogues/lunar_features.json`: near-side craters of at least 40 km and
every named mountain, scarp, valley, cape and bay (509 entries). `scripts/build_lunar_features.py`
rebuilds the file; the gazetteer gains a few names a year, mostly on the far side.

**API**: `GET /api/moon/tonight` - computed on request for the active location, reused for a quarter
of an hour (the colongitude moves 0.5° an hour).

### Lunar phase calendar (`astroweather/moon_calendar.py`)

Full calendar-month grid shown under "Moon next days". For every day it computes the illuminated
fraction and waxing/waning state from the Moon phase angle (`astronomy.MoonPhase`, the same formula as
the Moon report, so the drawings match the main Moon visual), flags near-new-moon nights
(illumination < 15%) as better deep-sky windows, and locates the month's four principal phases with
`astronomy.SearchMoonQuarter` / `NextMoonQuarter`, bucketed into local calendar days via the active
location's timezone. Navigation is restricted to a 2-month window: the current month and the next one.

Every day is sampled at the same fixed night hour (23:00 local) - the calendar is a night-observation
planning aid, so each cell shows the Moon as it is when you would be out under it, and every cell is
computed the same way. This can differ by a few percent from the live `#moon-display` widget during
the day (that one is a "right now" readout); the two converge at night.

**API**: `GET /api/moon/phase-calendar?year=<yyyy>&month=<1-12>` - `year` / `month` are clamped to the
allowed window; missing or malformed values fall back to the current month. The response also carries
`is_current_month`, `can_go_prev`, `can_go_next`, `today` and `principal_phases`. A Full Moon
entry (`phase_event` of its day, and its `principal_phases` item) adds a `full_moon` object with the
[Full Moon details](#full-moons-astroweatherfull_moonspy).

### Full Moons (`astroweather/full_moons.py`)

Every Full Moon shown by the app (Moon report, phase calendar, upcoming events) carries these details,
all computed with Astronomy Engine:

| Field | Description |
|-------|-------------|
| `distance_km` | Geocentric Earth-Moon distance at the Full Moon instant |
| `angular_diameter_arcmin` / `size_vs_mean_percent` | Apparent diameter, and how much larger (or smaller) the disk looks than at the mean distance of 384,400 km |
| `supermoon` | Within 10% of the perigee distance of its own orbit (Richard Nolle's definition). The orbit is bounded by the perigee and apogee nearest to the Full Moon (`SearchLunarApsis`), so the threshold follows the real orbit |
| `micromoon` | The same, measured from the apogee |
| `blue_moon` | Second Full Moon of the same local calendar month |
| `folk_name` | North American traditional name (Farmer's Almanac): Wolf, Snow, Worm, Pink, Flower, Strawberry, Buck, Sturgeon, Corn, Harvest, Hunter's, Beaver, Cold |

The traditional names are folklore, one per month. Only two of them are computed: the Harvest Moon
is the Full Moon nearest the September equinox (it can fall in early October, and September's Full
Moon is then the Corn Moon), and the Hunter's Moon is the one after it. The names come from the
northern-hemisphere tradition and are shown as they are everywhere.

In the upcoming events, a New Moon and a Full Moon use their exact instant, and a Full Moon its name
("Beaver Supermoon"); a supermoon is HIGH importance, any other New or Full Moon MEDIUM. In the phase calendar a supermoon cell
glows brighter, and the tooltip gives the distance and apparent size.

### Lunar eclipse (`astroweather/moon_eclipse.py`)

`LunarEclipseService` finds the **next lunar eclipse** visible from the configured location.

| Field | Description |
|-------|-------------|
| `type` | `Total`, `Partial`, or `Penumbral` |
| `peak_time` | Local time of maximum eclipse |
| `partial_begin` / `total_begin` / `total_end` / `partial_end` | Contact times |
| `peak_altitude_deg` | Moon altitude at peak (negative = below horizon = not visible) |
| `total_duration_minutes` / `partial_duration_minutes` | Duration of each phase |
| `astrophotography_score` | 0-10 score for imaging value |
| `altitude_vs_time` | Array of alt/az at 5-min resolution for chart display |

**Astrophotography score** factors in: eclipse type (total > partial > penumbral), altitude at peak, and total duration.

**API**: `GET /api/moon/next-eclipse`

---

## Planets

**Modules**: `backend/astroweather/planets_tonight.py`, `backend/astroweather/planet_physical.py`,
`backend/astroweather/jupiter_moons.py`. Pure ephemeris: nothing is fetched, the tab works offline.

### The planets tonight (`astroweather/planets_tonight.py`)

One card per planet, Mercury to Neptune, for the active location.

| Line | What it is |
|------|------------|
| Observing night | Civil dusk to civil dawn: the Sun's centre more than 6° below the horizon (geometric). Planets are bright enough to be observed in nautical twilight, Mercury and Venus often only then |
| Highest at | The planet's highest point during that night (10-minute steps, standard refraction) |
| Above 10° | The part of the night it spends above 10°; a planet that never gets there is marked "too low tonight" |
| Rise / transit / set | The events nearest to the night, for the planet's centre at an apparent altitude of 0° over a flat horizon (the almanac convention: a location's elevation is above sea level, not above the land around it) |
| Magnitude | Apparent V magnitude, Mallama and Hilton (2018), the model of *The Astronomical Almanac* and of JPL Horizons |
| Apparent diameter | Equatorial diameter, from the IAU radius (`pck00010.tpc`) and the distance |
| Illuminated | Mercury, Venus and Mars only: the others are always above 99 % |
| Distance from the Sun | Elongation, and whether the planet is in the morning or the evening sky |
| Rings | Saturn: the tilt of the rings seen from Earth (planetocentric latitude of the Earth over the ring plane, IAU pole) and which face is on view |

**The magnitude model.** Mallama, A. and Hilton, J. L. (2018), *Computing apparent planetary magnitudes
for The Astronomical Almanac*, Astronomy and Computing 25, 10-24. Mars adds the corrections for its
effective central meridian and for its season (tables 6 and 8 of Mallama 2007, Icarus 192, 404-416),
interpolated with Stirling's formula; Saturn includes its rings, through the tilt seen from the Earth
and from the Sun; Uranus depends on the latitudes of its sub-Earth and sub-solar points. The
orientation of each planet is the IAU 2009 model with the coefficients of NAIF's `pck00010.tpc`.

**Checked against JPL Horizons** on 2026-12-13, 2027-03-14 and 2027-06-13: magnitudes within
0.003 mag for every planet, illuminated fraction within 0.03 %, apparent diameter within 0.01", Saturn's
ring tilt within 0.02°. Rise, transit and set match Horizons at Greenwich within its one-minute step once
Horizons' horizon dip is applied (Horizons measures them against the ellipsoid horizon, which a 67 m site
sees about 0.24° lower: rises a minute or two earlier, sets a minute or two later than the flat horizon).

### The planetary score (`astroweather/planetary_score.py`)

How much fine detail the night allows on each planet, out of 10. The Moon and light pollution hardly
matter on a planet: steady air does, so the score looks only at the forecast seeing and at the
height of the planet.

| Step | Rule |
|------|------|
| Seeing overhead | The [7Timer](WEATHER.md) class of the nearest forecast point (one every 3 hours), at the middle of its range in arcseconds |
| Towards the planet | Multiplied by the airmass to the power 0.6 (Kolmogorov turbulence), airmass from Kasten & Young (1989): at 30° high the blur is 1.5 times that overhead |
| Score | Logarithmic from 0 (3") to 10 (0.6"): halving the blur always gains the same |
| Moment | The best quarter of an hour left in the part of the night the planet spends above 10°, one with a clear sky first. When every hour is covered (7Timer cloud class 7 or more), the card says so |

The card shows the score, its moment, the planet's height and the seeing behind it. **It is an
indication**: 7Timer is a coarse model, which knows nothing of the local relief, of a warm roof or of a
telescope still cooling down. There is no score when the forecast is missing or does not reach the night.

### Jupiter's moons (`astroweather/jupiter_moons.py`)

A strip shows Io, Europa, Ganymede and Callisto beside Jupiter at its best moment, Jupiter's equator
level. Three buttons turn it to match the instrument, and the choice is kept in the browser:

| View | Drawn | Matches |
|------|-------|---------|
| Normal | North up, east on the left | Naked eye, binoculars |
| Diagonal | Mirror image: north up, east on the right | A star diagonal (refractor, SCT) |
| Newton | Turned 180°: south up, east on the right | A Newtonian, any straight-through telescope |

The table below
lists the night's phenomena: a moon crossing the disc (transit), its shadow on the disc, a moon hidden
behind Jupiter (occultation) or in its shadow (eclipse), with Jupiter's altitude; rows while Jupiter is
below 10° are greyed.

Positions come from Astronomy Engine (`JupiterMoons`, the E5 theory of Lieske 1998), seen with the
light time. Times are first and last contact, limb to limb, with the equatorial radii and the true
umbral cone of Jupiter, the definition of the JPL Horizons satellite visibility codes. Checked against
Horizons from 2026-12-13 to 2026-12-16: every transit, occultation and eclipse contact, and every shadow
transit (Horizons seen from the Sun, moved to the Earth's light time), within its one-minute step;
the moons' distances from Jupiter within 0.6".

The Great Red Spot is not shown: its longitude drifts and no maintained public source publishes it.

### Planetary imaging (`equipment/planetary_imaging.py`)

What one of the user's equipment combinations gives on each planet tonight, with an optional extra
Barlow (x1.5 to x5). A combination is offered when it has a telescope with aperture and focal length (or
a camera lens with focal length and focal ratio) and a camera with its pixel size; the field of view
also needs the sensor size.

| Line | Formula |
|------|---------|
| Image scale | 206.265 x pixel (µm) / focal length (mm), in arcsec per pixel |
| Resolution | Rayleigh limit 1.22 λ / D at 550 nm, the middle of the visible band |
| Full sampling | f/D = 2 p / λ: a pixel covers half the period of the optical cutoff frequency D / λ (Nyquist). Given at 550 nm and at 400 nm, with the Barlow that reaches it. The current focal ratio is reported below, within or beyond that range (5 % margin) |
| Disc | Apparent equatorial diameter / image scale |
| Rotation limit | Resolution / (2π R cos B / P): the time a feature at the disc centre takes to move by the resolution, with R the apparent radius, B the latitude of the sub-Earth point and P the IAU rotation period. Past it, one video blurs what the optics resolve; derotation (WinJUPOS) lifts the limit. Above one hour it is shown as not limiting |
| Capture area | The planet (Saturn with its A ring, 136,775 km) plus 50 % for seeing and drift, rounded up to 16 px, at most the sensor's short side. A suggestion, not a measurement |
| Moon | Topocentric diameter of the Moon (Astronomy Engine distance, IAU radius 1737.4 km), its size in pixels, the field of view and the mosaic of panels with the framing simulator's 15 % overlap |

The full-sampling condition comes from the cutoff frequency of an incoherent optical system
(Goodman, *Introduction to Fourier Optics*, ch. 6). The Moon's diameter was checked against JPL Horizons
at Greenwich within 0.25".

## Sun

**Modules**: `backend/astroweather/sun_phases.py`, `backend/astroweather/sun_eclipse.py`

**Cache TTL**: 6 hours (`CACHE_TTL_SUN_REPORT`).

### Sun report (`astroweather/sun_phases.py`)

`SunService` computes for the current date at the configured location:

| Field | Description |
|-------|-------------|
| `sunrise` / `sunset` | Local times |
| `civil_dusk` / `civil_dawn` | Sun = −6° |
| `nautical_dusk` / `nautical_dawn` | Sun = −12° |
| `astronomical_dusk` / `astronomical_dawn` | Sun = −18° |
| `true_night_hours` | Duration of full astronomical night |

**Library**: `astropy` - `get_sun()` + `AltAz` transforms over a dense time grid to find threshold crossings.

**API**: `GET /api/sun/today`

### Solar eclipse (`astroweather/sun_eclipse.py`)

`SolarEclipseService` finds the **next solar eclipse** visible from the configured location.

| Field | Description |
|-------|-------------|
| `visible` | Whether the eclipse is visible from the location |
| `type` | `Total`, `Annular` or `Partial` (a hybrid eclipse is reported by its local appearance) |
| `start_time` / `peak_time` / `end_time` | Local times of first contact, maximum and last contact |
| `obscuration_percent` | Fraction of solar disk covered at maximum |
| `magnitude` | Eclipse magnitude (fraction of solar diameter covered by Moon) |
| `peak_altitude_deg` / `peak_azimuth_deg` | Sun position at maximum |
| `duration_minutes` | Duration of partial phase |
| `astrophotography_score` / `score_classification` | 0-10 imaging value and its label (type: Total > Annular > Partial, altitude, obscuration, duration) |
| `altitude_vs_time` | Alt/az array at 5-min resolution for chart display |

**API**: `GET /api/sun/next-eclipse`

---

## Horizon graph

**Module**: `backend/astroweather/horizon_graph.py`

**Cache TTL**: 6 hours (`CACHE_TTL_HORIZON_GRAPH`).

The horizon graph displays the **altitude vs. time curves** for the Sun and Moon throughout the current day. This gives a quick visual of when targets are above the horizon and allows users to identify the dark window at a glance.

`HorizonGraphService` samples altitude and azimuth at **1-hour resolution** for the day curve using `astropy`'s `get_sun()` and `get_body('moon')` with AltAz transforms. It also builds a 48 h Sun/Moon track at 30-minute steps (`SKY_TRACK_STEP_MIN`), from which the MyAstroDisplay screen slices its noon-to-noon window.

**API**: `GET /api/astro/horizon-graph`

---

## Sidereal time

**Module**: `backend/observation/sidereal_time.py`

**Cache TTL**: 1 hour (`CACHE_TTL_SIDEREAL_TIME`).

Local Apparent Sidereal Time (LAST) is displayed as a quick reference. LAST equals the Right Ascension (RA) of objects currently on the meridian - useful when manually slewing to targets.

**API**: `GET /api/astro/sidereal-time`

---

## Aurora

**Module**: `backend/astroweather/aurora_predictions.py`

**Class**: `AuroraService`

**Cache TTL**: 1 hour (`CACHE_TTL_AURORA`).

**Data source**: [NOAA Space Weather Prediction Center](https://www.swpc.noaa.gov/)

### Kp index

The **Kp index** (0-9) is the primary indicator of global geomagnetic activity. Higher Kp = larger aurora oval extending further toward the equator.

| Kp | Activity level | Typical aurora visibility |
|----|---------------|--------------------------|
| 0-1 | Quiet | Polar regions only (> ~70° lat) |
| 2-3 | Unsettled | High latitudes (~65-70°) |
| 4 | Active | Mid-high latitudes (~60-65°) |
| 5 | Minor storm (G1) | Visible ~55° |
| 6 | Moderate storm (G2) | Visible ~50° |
| 7 | Strong storm (G3) | Visible ~45°, sometimes ~40° |
| 8-9 | Severe/Extreme | Mid-latitude aurora possible |

**NOAA API**: `https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json` (current), `noaa-planetary-k-index-forecast.json` (3-day forecast).

### Aurora visibility probability

`AuroraService.calculate_aurora_probability()` estimates aurora probability (0-100 %) from the current Kp and observer latitude:

```
aurora_edge_latitude = 67° - (Kp × 3.5°)
```

- Observer **poleward of the edge** -> probability = 25% + Kp × 7 (max 88%)
- Observer **near the edge** -> probability = 15% + Kp × 6
- Observer **5° equatorward** -> probability = 5% + Kp × 4
- Observer **far equatorward** -> probability = max(0, (Kp − 3) × 6)

The latitude of 67° is an approximation of the mean auroral oval edge during quiet conditions; the factor of 3.5°/Kp unit is a well-known empirical rule of thumb.

### Best aurora window

Auroras are most visible between **22:00 and 02:00 local time** (midnight maximum). The service reports whether the current night has a suitable window given Kp and darkness.

**API**: `GET /api/aurora/predictions`

---

## Celestial events

Three separate services feed the **Calendar** sub-tab.

### Planetary events

**Module**: `backend/observation/planetary_events.py`

**Class**: `PlanetaryEventsService`

**Cache TTL**: 24 hours (`CACHE_TTL_PLANETARY_EVENTS`).

Covers the seven planets other than Earth (Mercury, Venus, Mars, Jupiter, Saturn, Uranus, Neptune).

| Event type | Description | Which planets |
|------------|-------------|---------------|
| **Opposition** | Planet is 180° from the Sun - closest approach, highest altitude at midnight | Outer planets only (Mars and beyond) |
| **Conjunction** | Two planets, a planet and a bright star, or the Moon and one of them, appear close together | All |
| **Lunar occultation** | The Moon passes in front of a planet or a bright star | All |
| **Greatest elongation** | Maximum angular distance from the Sun - best for inner planets | Mercury (18° to 28°), Venus (45° to 47°) |
| **Retrograde begin/end** | Apparent backward motion against the stars | All seven |

Events are computed over a **365-day rolling window** from today. Oppositions and elongations are
dated to their exact moment (Astronomy Engine), retrograde periods to the day (`astropy`).

**API**: `GET /api/events/planetary`

#### Conjunctions and occultations (`astroweather/close_approaches.py`)

Seen from the active location: the Moon is close enough for two towns to see it in front of different stars.

| Pair | Listed when closer than |
|------|-------------------------|
| Two planets | 5° |
| A planet and Aldebaran, Regulus, Spica or Antares | 1.5°, if it can be seen |
| The Moon and a planet | 3° |
| The Moon and one of those four stars | 1°, if it can be seen |
| The Moon in front of a planet, or of one of the 20 stars of magnitude 3.0 or brighter it can reach | If the disappearance or the reappearance can be seen |

- **When to look.** A pair is often closest in daylight or below the horizon. The Calendar therefore
  gives the best moment of the night around it, with both objects at least 5° high and the Sun below
  -6°, and the gap and the altitude at that moment.
- **Occultations** give both contacts in local time, the altitude, and the edge of the Moon where each
  happens: a star vanishing behind the dark edge is a much easier sight than one at the bright edge. A
  contact that cannot be seen is marked. When the star only grazes the Moon, within 20" of its edge, the
  event says it may just miss it.
- **Remarkable** events are those worth going out for with the naked eye: two bright planets, a bright
  planet and a first-magnitude star, or the Moon and a bright planet less than 1° apart when they can
  be seen, and a bright planet or first-magnitude star hidden by the Moon. They are listed with high
  importance and announced by the [N11 notification](NOTIFICATIONS.md#trigger-ids).

The stars come from SIMBAD (CDS, Strasbourg), with their IAU names, in
`backend/catalogues/occultation_stars.json`. The file holds their position and proper motion, which the
calculation applies, so it does not go out of date; `scripts/build_occultation_stars.py` writes it.

**Checked against JPL DE421** over 2027 and 2028, from Paris, Cape Town and Reykjavik: separations within
11", the 42 contacts of a star with the edge of the Moon within 14 seconds. The relief of that edge, left
out, moves a contact by a few seconds more. The times of a planet are those of its centre: Jupiter takes
about a minute and a half to disappear.

### Special phenomena

**Module**: `backend/observation/special_phenomena.py`

**Class**: `SpecialPhenomenaService`

**Cache TTL**: 24 hours (`CACHE_TTL_SPECIAL_PHENOMENA`).

| Event | Description |
|-------|-------------|
| **Vernal equinox** | Sun crosses the celestial equator northward (≈ March 20) |
| **Summer solstice** | Longest day in the northern hemisphere (≈ June 21) |
| **Autumnal equinox** | Sun crosses the celestial equator southward (≈ September 22) |
| **Winter solstice** | Shortest day (≈ December 21) |
| **Zodiacal light window** | Best period to see the faint dust band in the ecliptic (western sky after dusk in spring, eastern sky before dawn in autumn) |
| **Milky Way core visibility** | Period when the galactic centre (Sagittarius) rises and sets in darkness |
| **Lunar X and V** | The next appearances over two months (event type `Lunar X`), from the same computation as the [Moon tonight](#the-moon-tonight-astroweathermoon_physicalpy) panel. The peak is the best moment to watch from the location; an appearance it cannot see is still listed, marked not visible, with low importance |

**Library**: `astropy` - `get_sun()` position for equinox/solstice crossing detection; `SkyCoord` for galactic-plane altitudes.

**API**: `GET /api/events/phenomena`

### Solar system events (meteor showers, comets)

**Module**: `backend/observation/solar_system_events.py`

**Class**: `SolarSystemEventsService`

**Cache TTL**: 24 hours (`CACHE_TTL_SOLAR_SYSTEM_EVENTS`).

Contains the annual meteor showers of the IMO Working List (Table 5 of the
[IMO Meteor Shower Calendar 2026](https://www.imo.net/files/meteor-shower/cal2026.pdf)), each with:

| Field | Description |
|-------|-------------|
| `name` | Shower name |
| `peak_solar_longitude` | Solar longitude (J2000) of the maximum, from the IMO |
| `activity_start_*` / `activity_end_*` | IMO activity period, shown as "happening now" |
| `zenith_hourly_rate` | ZHR at the maximum (IMO) |
| `parent_body` | Comet or asteroid producing the shower |
| `radiant_ra` / `radiant_dec` | Radiant position (IMO) |
| `hemisphere` | `Northern`, `Southern`, or `both` |

The maximum (`peak_time`) is not stored as a date: each year it is computed as the instant the Sun
reaches the shower's solar longitude (astropy), so it stays right from year to year. For 2026 it
lands on the IMO calendar's dates, within minutes of its times (Geminids: December 14, about 14h UT).
To refresh the table, compare it with the latest IMO calendar's Table 5.

Showers included: Quadrantids, Lyrids, Eta Aquariids, Delta Aquariids (Southern), Perseids,
Draconids, Orionids, Leonids, Geminids, Ursids.

The same service adds **comet visibility windows** around each comet's perihelion, read from the live SkyTonight comet dataset (MPC); a short curated list is used only while that dataset is not built yet.

Radiant altitude is computed using `astropy` AltAz transforms at 02:00 local of the night nearest the maximum - a shower with a radiant below the horizon then is flagged as not visible from the configured location.

**API**: `GET /api/events/solarsystem`

### Upcoming events aggregator

**Module**: `backend/utils/events_aggregator.py`

`GET /api/events/upcoming` merges these three sources with the solar and lunar eclipses, aurora alerts, principal Moon phases (with the Full Moon details) and ISS / CSS passes and transits, and returns a single list sorted by date - used for the Calendar sub-tab. The push triggers N4 and N5 read the eclipse caches directly.

---

## Push notification triggers

These astrophotography events feed the push notification system (see [NOTIFICATIONS.md](NOTIFICATIONS.md)):

| Trigger | Event | Default lead |
|---------|-------|-------------|
| N4 | Lunar eclipse totality begins | 30 min |
| N5 | Solar eclipse maximum | 30 min |
| N6 | Astronomical darkness begins | 20 min |
| N10 | Best night of the week (off by default) | days ahead |
| N11 | Remarkable sky event: close conjunction, planet or bright star hidden by the Moon, Lunar X (off by default) | 12 hours |
| N12 | [New supernova or nova](SKYTONIGHT.md#new-supernovae-and-novae) observable tonight (off by default) | none |
