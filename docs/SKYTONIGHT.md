# SkyTonight

SkyTonight is the built-in observability calculator. It computes, for every target in the dataset, which objects are worth imaging tonight - ranked by **AstroScore** - and exposes the results through a cached JSON API.

---

## Using SkyTonight

The SkyTonight tab shows the results of the last calculation, in sub-tabs:

| Sub-tab | What you do there |
|---|---|
| **Plot** | A map of the sky at any hour of tonight, with the best targets; filter by kind of object, AstroScore or constellation, and select a target to see its path ([Sky map](#sky-map)) |
| **Deep Sky Objects** | The ranked table: sort by AstroScore, filter by type, constellation, size, magnitude or equipment fit ([Advanced DSO filters](#advanced-dso-filters)); "Tonight for you" picks a few targets for your level ([BEGINNER_EXPERIENCE.md](BEGINNER_EXPERIENCE.md)) |
| **Beginner** | The curated starter list (can be hidden in My settings) |
| **Solar System Bodies**, **Comets** | The Moon, planets and comets observable tonight |
| **Supernovae and novae** | What has just appeared in the sky, once the administrator turned it on ([New supernovae and novae](#new-supernovae-and-novae)) |
| **Plan My Night** | Your timeline for tonight, built from the tables above ([PLAN_MY_NIGHT.md](PLAN_MY_NIGHT.md)) |
| **DSO not found?** | Search any object to see whether it passes tonight's constraints, and which one filters it out |

From a row you can open the target's altitude chart, add it to the Astrodex or to Plan My Night,
open its [visibility calendar](#target-visibility-calendar) and the
[framing simulator](#framing-simulator) from their icons, and open **More**: catalogue names,
transit time, the [best equipment combinations](#equipment-combination-recommendations) and the
Wishlist button.

The results are recomputed twice a day, before dusk and after dawn ([Scheduler](#scheduler)); after changing a constraint,
**Run SkyTonight Now** in App settings -> SkyTonight recomputes them at once.

---

### Sky map

The **Plot** sub-tab shows the sky at one moment of the night: north at the top, the zenith in the centre, the horizon
at the edge. It opens on the current time during the night, and on the middle of the night otherwise.

- **Time slider**: moves the whole sky through the night, in steps of 5 minutes. Positions between two calculated
  samples (about every 30 minutes) are interpolated.
- **Targets shown**: the best 50 by default, or 25, 100, or all of them. The Moon and the planets are always there as
  landmarks, whatever their score.
- **Marks**: the color and the shape give the kind of object, the size gives the AstroScore. A mark is faded when the
  target is too low to be observed.
- **Shaded ring**: what your horizon profile hides, or what is below the minimum altitude, whichever is higher.
- **Selected target**: click a mark or a row of the table. Its path is drawn with the hours, and its altitude chart is
  one click away.

The times of the samples are recorded by the calculation. Results from before this version have none: the map then shows
the middle of the night without the slider, until the next calculation.

## Advanced DSO filters

The Deep Sky Objects tab has a collapsible **Advanced filters** panel above the table. Unlike the
text / constellation / type / catalogue / difficulty filters (which run client-side over the rows
already on screen), these five run **server-side in `_build_dso_section_payload`, applied before the
`max_deep_sky_rows` truncation cut** - so a filtered result set is a genuine catalogue-wide search,
not a filter over the top N by AstroScore. They are passed as query params on
`GET /api/skytonight/data/dso` and debounced (~400 ms) with a spinner.

| Param | Filter | Notes |
|---|---|---|
| `size_min`, `size_max` | Angular size (arcmin) | A view filter *inside* the configured `size_constraint_min/max` band, which the panel shows as "within your configured N-M arcmin". |
| `sb_max` | Surface brightness threshold (mag/arcmin^2) | Keeps only targets at or brighter than the threshold (lower number = brighter). |
| `alt_window_min_deg` + `alt_window_start` + `alt_window_end` | Best altitude window | "above X deg between HHh and HHh". Evaluated against the row's `hourly_altitude` vector; the window may wrap past midnight. |
| `combination_id` + `fov_fit` | FOV fit | Needs a chosen equipment combination. Per row: `fov_fit: {fits, fill_pct}` with `fill_pct = size_arcmin / min(fov_h_arcmin, fov_v_arcmin)`. The guide camera is never part of FOV math; a camera-only combination uses its lens fields. |
| `combination_id` + `max_integration_h` | Estimated minimum integration time | Needs a chosen combination. See [EXPOSURE_CALC.md](EXPOSURE_CALC.md#estimated-minimum-integration-time). |

**Unknown values are never silently dropped.** A target with no magnitude or size (so no surface
brightness, no FOV fill, no integration estimate) stays in the result and is shown as unknown; a
size / SB / integration filter only excludes a target whose value is *present and fails*. The
response echoes `advanced_filters.size_band` and the resolved combination so the UI can label the
result set and state how many targets were considered after filtering.

### Saved filter views

The bar above the panel keeps named filter views: type a name and **Save the filters** to store the
current values of every DSO filter (the search text, Photo threshold, constellation, type, catalogue
and difficulty, and the whole advanced panel, combination included); pick a view in the list to
put them back and run both passes. Saving under an existing name updates that view; the bin
deletes the selected one.

The views live in the user's own preferences (`dso_saved_views`, see
[AUTHENTICATION.md](AUTHENTICATION.md#user-preferences)): they follow the account from one device to
another, are part of the personal data export and are deleted with the account. A user keeps up to
20 views. The server checks each one (unique id, a name of 1 to 60 characters, only the known filter
keys, each with the type and bounds of its input) and refuses the whole list otherwise. A select
value the current results no longer offer, such as a constellation not visible tonight, falls back
to "all".

---

## Moon-aware filter advice

*v1.10.* A one-line banner above the Deep Sky Objects table and in Plan My Night says what tonight's
Moon allows, for example "Moon at 85 % and up most of the night: favour emission nebulae with a
narrowband or dual-band filter, and keep galaxies for 28 Dec." A **Suits tonight's Moon** button in
the banner filters the table. It is **advice only**: the AstroScore is not changed.

**Shooting mode of a target** (`shooting_mode` on every DSO row, `backend/utils/moon_filter_advice.py`):

| Mode | Object types |
|---|---|
| `narrowband` | Emission nebula, HII region, planetary nebula, supernova remnant, Wolf-Rayet nebula |
| `broadband` | Galaxies and galaxy groups or clusters, open and globular clusters, reflection and dark nebulae, molecular clouds, stars, comets |
| `null` (undetermined) | Anything else ("Nebula", "Star cluster + Nebula", unknown type) |

When the type alone does not decide, the source catalogue does: Sharpless (HII regions) and Abell
planetary nebulae count as `narrowband`, Barnard (dark nebulae) and vdB (reflection nebulae) as
`broadband`. Otherwise the target stays undetermined: it is never guessed.

**Tonight's Moon** comes from the Moon planner of the active location (the same 23:00 illumination
as the phase calendar, and the hours of astronomical night with the Moon below the horizon):

| Level | Rule |
|---|---|
| `dark` | Illumination under 15 %, or the Moon below the horizon for the whole astronomical night |
| `partial` | At least 2 hours of astronomical night without the Moon |
| `moderate` | The Moon up most of the night, under 50 % |
| `moonlit` | The Moon up most of the night, 50 % or more |

Before the Moon planner has run for a location, only the illumination of the SkyTonight calculation
is known and the level comes from it alone.

"Tonight" is the night in progress until it ends, named after its evening: after midnight the advice
still describes that night, not the next evening. The end is the SkyTonight calculation's night;
without it, a local time before 06:00 still belongs to the night before.

**Suits tonight's Moon**: every target on a `dark` or `partial` night (broadband targets in the
Moon-free hours); under a `moderate` Moon, `narrowband` targets and `broadband` targets at least 90
degrees from the Moon; under a `moonlit` sky, `narrowband` targets only. Like the other advanced
filters it runs server-side (`moon_suited=true`) before the result-set cut, and needs a SkyTonight
calculation.

**Your equipment** (when a combination is chosen in the advanced filters, or the plan's own
combination in Plan My Night), on a `moderate` or `moonlit` night only:

- a mono camera with a narrowband filter: H-alpha copes best with moonlight and OIII worst
  (moonlight is scattered sunlight, strongest in the blue), so the H-alpha filter is named;
- a colour camera with a narrowband or dual-band filter (the `Dual-band` filter type, or
  `Narrowband`): that filter is named;
- no such filter: the banner says a narrowband or dual-band filter would help.

The **next moonless night** (illumination under 15 % at 23:00) is searched up to 35 days ahead.

**Origin of the thresholds.** They are rules of usage, not laws of physics, and are shown as
advice. 15 % is the app's existing "moonless" threshold (phase calendar, Moon planner). 50 %, about
a quarter Moon, is the usual point where imagers switch from broadband to narrowband while the Moon
is up. 2 hours is a short session's worth of subs. 90 degrees is where the scattered moonlight
gradient is weakest, as far as possible from the Moon. Narrowband imaging under a full Moon stays
worse than without a Moon: the banner never promises a result.

The Moon phase calendar marks the same nights: the moonless days are the **galaxy nights**, and the
days at 50 % or more the **narrowband nights** (`narrowband_night` on each day).

API: `GET /api/skytonight/moon-advice` ([API_ENDPOINTS.md](API_ENDPOINTS.md)).

## Altitude-vs-time chart

The chart button of a target (SkyTonight tables, Plan My Night, Observation Log, Notable Events)
opens one graph of the night: the target's altitude, the observable zone, the location's horizon
profile, and the nautical-but-not-astronomical twilight tinted. Around it, the chart also shows:

| Layer | Source | Shown when |
|---|---|---|
| **Moon** (dashed curve) | The Moon's own `body-moon_alttime.json`, written for the same location by the same calculation run | Both files share the exact same time samples (a file from another run is never drawn at the wrong time); never on the Moon's own graph |
| **Astro dusk / Astro dawn** (labelled dashed lines) | `night_astro_start` / `night_astro_end` of the file | Always, when known |
| **Now** (red line) | The browser's clock | The current time falls inside the night shown |
| **Clouds / Seeing strip** (above the plot) | The `astro_weather` cache of the location: `cloud_cover` (%), `seeing_pickering` (1 turbulent - 10 steady), and the app-wide `observation_score` (0-10) in the tooltip | The forecast covers the night; an hour the forecast lacks stays empty |

Cloud cells grow more opaque as cover rises; seeing cells go from red (1) to green (10). The
tooltip lists, for the hovered time, each curve and that hour's cloud cover, seeing and
observation score.

Nothing is computed or fetched for these layers: the route reads the Moon file and the cache that
already exist, and a missing or unreadable source only drops its layer. The API adds two fields to
the file's content: `moon_altitudes` (list aligned on `times_utc`, or `null`) and `conditions`
(list of `{time_utc, cloud_cover, seeing, score}`, any value `null` when unknown). The logic is in
`backend/skytonight/alttime_context.py`.

---

## New supernovae and novae

The **Supernovae and novae** sub-tab lists the stars that have just exploded or flared up, with where
each one is tonight from your active location. From a card you can open the altitude chart and the
[framing simulator](#framing-simulator), and add the object to Plan My Night, to the Astrodex or to the
Wishlist, like any other target.

The list comes from the [Transient Name Server](https://www.wis-tns.org) (TNS), the official register
where astronomers report these objects. Nothing in it is written by hand, and an object leaves the list
by itself.

### Turning it on

*App settings -> SkyTonight -> Supernovae and novae* asks for **the name of whoever runs the
instance**: yours, or your club's. The list, its notification and its banner do not exist until it is
given, and nothing is downloaded.

- **Why a name**: the TNS asks every program that reads its files to say who is using it.
  "MyAstroBoard", and any word that begins with "myastro", is refused whatever its case: every
  installation would carry the same name, and a problem with one of them could get them all blocked.
- **What is sent**: that name and the address of the server, every few hours ([PRIVACY.md](PRIVACY.md#third-parties)).
  The members never see the name.

### What is listed

About a hundred objects are reported every day, nearly all out of reach. The list keeps:

| Kept | Rule |
|---|---|
| Bright objects | Magnitude 17 or brighter when found |
| Objects on a known galaxy | Magnitude 19.5 or brighter, seen on a galaxy of the SkyTonight catalogues whose distance does not rule it out |
| Nearby supernovae | Redshift 0.005 at most (about 70 million light-years), same limit of 19.5: most become much brighter than they were when found |

Active galaxies, known variable stars and radio bursts are left out. A supernova, a nova or a tidal
disruption event stays 90 days after its discovery, anything else 30 days.

Each card gives the type, the galaxy, the constellation, and the height, the best moment and the
hours observable within your [constraints](#observability-constraints). The choices above the list
(magnitude, order, observable tonight only, faint ones on a known galaxy) start with what a small
telescope can reach.

### The magnitude is the one of the discovery

The files of the TNS give no later measure, so the brightness of tonight is **not known**: each
magnitude is shown with its date, and there is no AstroScore for these objects. "Not identified yet"
means that no spectrum has been published: some of these turn out to be asteroids or artefacts.

### Where else it shows

- **Notable Events**: a supernova or a nova of the last 30 days, observable tonight, and found at
  magnitude 13 or brighter or in a nearby galaxy.
- **Notification** `N12`, off by default, with its own magnitude limit ([NOTIFICATIONS.md](NOTIFICATIONS.md#trigger-ids)).

### How it is kept up to date

The `transients` cache job runs every 3 hours ([CACHE_SYSTEM.md](CACHE_SYSTEM.md)). It downloads the
whole list once (15 MB), then only the days that are missing (about 100 kB each), and the whole list
again every 30 days or after more than five missing days. A day is published shortly after midnight UT.

When the TNS cannot be read, the last list stays, App settings says why, and the sub-tab warns once it
is more than three days late. The list is the same for every location; the visibility is computed when
it is asked for. Code: `backend/skytonight/tns_client.py` (files), `transients.py` (what is kept) and
`transients_tonight.py` (one place, one night).

---

## Target visibility calendar

`GET /api/skytonight/visibility-calendar?target=<id_or_name>&year=<yyyy>` answers "when is this
object best this year?" for the user's active location. It is computed on demand (the SkyTonight
pipeline only ever covers *tonight*) and cached in a small bounded in-process LRU keyed
`(target, location, year)` - deliberately not a scheduler cache job, because the key space (any
target x any location) is unbounded and the underlying ephemeris changes only once a year.

**Deep-sky objects only.** Planets and comets move measurably over a year, so a fixed-RA calendar
is meaningless for them - the response returns `supported: false` with `reason: "moving_target"`.
`reason: "not_found"` means the identifier could not be resolved to coordinates (SkyTonight dataset
first, then a SIMBAD fallback for Astrodex items outside the dataset).

### Sampling scheme

- **24 sample nights**: the 1st and 15th of each month across the requested year. Two samples per
  month keep a single unlucky Moon phase from dominating the monthly figure.
- Per sample night, the Sun and Moon altitude grid (noon to noon local, 10-minute steps) is built
  once via the shared `astroweather.moon_planner.night_body_altitude_grid` helper (one Astropy AltAz
  transform per body).
- The **target's own altitude/azimuth is analytic**, from the hour angle
  `H = LST - RA` -> `alt = asin(sin(dec)*sin(lat) + cos(dec)*cos(lat)*cos(H))`, with LST from the
  same time grid. Arcminute accuracy at O(1) trig per sample.

### Constraint gates (kept in sync with the live calculator)

A sample step counts toward `observable_hours` when the Sun is below -18 deg (astronomical dark) and
the target sits between the effective altitude floor and `altitude_constraint_max`. The floor is the
stricter of `altitude_constraint_min`, the airmass-derived altitude
(`asin(1 / airmass_constraint)`), and the active location preset's custom `horizon_profile` at the
target's azimuth (same `_horizon_floor_array` helper the calculator uses).
`moonless_observable_hours` additionally requires the Moon below the horizon.

### Response shape

```
{
  target:   { id, name, type },
  location: { id, name },
  year, supported, reason?,
  months:  [ { month, dark_hours, observable_hours, moonless_observable_hours,
               max_altitude, moon_illumination_pct, score, bucket } ],   // 12 aggregates
  samples: [ { date, dark_hours, observable_hours, moonless_observable_hours,
               max_altitude, transit_local_time, moon_illumination_pct } ], // 24 raw nights
  constraints: { altitude_min, altitude_max, has_horizon_profile }
}
```

`score` is `moonless_observable_hours` normalized against the best month of the year (falling back to
`observable_hours` when the target is never moonless-observable); `bucket` is `score` mapped to
0-5 for the heatmap cell colour. The 24 raw samples drive the per-month tooltip.

---

## Year visibility heatmap

`GET /api/skytonight/visibility-heatmap` answers "which of these targets, and when?" for many
targets at once: one row per target, one column per week over the next 52 weeks, from tonight's
local date at the active location. Opened from the **Year heatmap of these targets** button under
the DSO table's advanced filters (the targets currently listed, filters applied, up to 60) and
from **Year at a glance** in the Wishlist ([SESSION_ANALYTICS.md](SESSION_ANALYTICS.md#wishlist)).

| Param | Meaning |
|---|---|
| `source=wishlist` | The caller's Wishlist, with the positions frozen when each item was added |
| `targets` | Comma-separated catalogue ids or names, resolved against the SkyTonight dataset only (no SIMBAD lookup, so a list of unknown names never becomes a burst of network calls) |

- **One sampled night per week.** Each cell is the target's observable hours that night, counted
  exactly like the [visibility calendar](#target-visibility-calendar): astronomical darkness, the
  altitude band and airmass limit, and the location's custom horizon. A switch counts only the
  hours with the Moon below the horizon.
- **Full Moon weeks** are flagged when a Full Moon (Astronomy Engine, dated in the location's
  timezone) falls within three days of the column's night: one column per lunation.
- **Shades** are absolute hours (none, 0-1, 1-3, 3-5, 5-7, more than 7 h), so two lists are
  comparable. The framed cell is each target's best week; rows are sorted by best week by default,
  which makes the grid read as a diagonal through the seasons.
- **Fixed targets only.** Planets, comets and targets without coordinates are listed under
  `unsupported` (`moving_target` / `not_found`) and never plotted. At most 60 rows; `truncated` is
  set when more were asked.
- **Cost.** The Sun / Moon grid of a night is the expensive part and is shared by every target, so
  60 rows cost the same 52 grids as one (a few seconds the first time). Grids are kept per site and
  date, and whole results per target list, in bounded in-process LRUs
  (`backend/observation/visibility_heatmap.py`); an empty list computes nothing.

Response: `weeks` (`date`, `full_moon`, `moon_illumination_pct`, `dark_hours`), `rows` (`id`,
`name`, `hours`, `moonless_hours`, `best_week`), `max_hours`, `constraints`, `start`,
`unsupported`, `truncated`, `max_targets`, `location_name`. A week whose grid could not be built
is `null` in every row: a gap, never a zero.

---

## Equipment combination recommendations

For any target, `POST /api/skytonight/combination-recommendations` rates how well each of the user's enabled and valid equipment combinations (own + shared, see [EQUIPMENT.md](EQUIPMENT.md#equipment-combinations)) suits that target, on a 1-5 scale.

Unlike AstroScore (which rates the *night*), this rates the *gear* - it runs on demand per target, independent of the scheduled calculation ([Scheduler](#scheduler)).

### Scoring factors

| Factor | Weight (no camera) | Weight (with camera) | Basis |
|---|---|---|---|
| Focal length vs. ideal range | 50% | 30% | Target apparent size/type -> an ideal focal-length band |
| Field-of-view match | - | 30% | Real sensor FOV (via `calculate_fov`) vs. target apparent size - only when the combination's camera has sensor dimensions |
| Aperture vs. brightness | 35% | 25% | Target magnitude -> ideal aperture range |
| Optical speed (f-ratio) | 15% | 15% | Faster f-ratios favor nebulae/wide-field targets |

A combination without a telescope but with `lens_focal_length_mm`/`lens_focal_ratio` set (e.g. a DSLR + lens on a star tracker) is scored the same way, using the lens specs in place of a telescope's optics. A combination that resolves neither a telescope nor usable lens specs is omitted from the results rather than scored arbitrarily.

Disabled or invalid combinations (see [EQUIPMENT.md](EQUIPMENT.md#disabling-equipment)) never appear in recommendations.

---

## Framing simulator

**What does my sensor see on this target?** The framing simulator shows a real image of the sky
around a deep-sky object with the sensor rectangle of an equipment combination drawn to scale. It
opens from the frame icon next to a target in the Deep Sky Objects table, from a Wishlist item, from
a Plan My Night entry, and as a **Framing** section in an Astrodex item detail.

- Select up to three combinations to compare them on the same image. One is selected on opening:
  from Plan My Night, the plan's own combination; otherwise the best fit - a *good fit* before a
  *tight* one, and among equals the one whose target fill is closest to 35% of the short side.
- Rotate the sensor (position angle, from north through east) and drag the frame - or use the
  arrow keys - to move it off the target. The coordinates of the frame centre are shown.
- A dashed outline marks the target's apparent size, when the catalogue gives one: an ellipse
  along the object's position angle when OpenNGC gives its minor axis and angle (most galaxies,
  for example M 81: 21.6' x 11.3' at 157 degrees), otherwise a circle of its largest dimension.
  These are catalogue sizes, often smaller than a deep stack reveals.
- The zoom buttons over the image step the background field down to the smallest one that still
  holds the rotated frame, for a sharper view of the target, and back up.
- Each selected combination gets a verdict from the ratio "target size / short side of the field":
  below 10% *small* (with the target's width in pixels), 10-60% *good fit*, 60-100% *tight*, above
  *larger than the field*. In that last case an approximate mosaic grid is given, assuming 15%
  overlap; only the target's longest dimension is known, so it is an upper bound for an elongated
  object and is labelled as an estimate.
- **Download image** saves the view as a PNG with the target name, the combinations and the image
  credit.

A combination appears when it is enabled and valid (own or shared), has a camera with sensor
dimensions and pixel size, and a focal length - the telescope's effective one, or the lens of a
camera-only combination. The other combinations are listed under the selector with what they lack
(`unframeable`: no camera, camera without sensor or pixel size, no focal length), with a link to
edit the user's own ones. A smart telescope saved without its built-in camera shows up there as
"no camera": add its camera from the camera presets (see
[EQUIPMENT.md](EQUIPMENT.md#bundles-smart-telescopes)). Planets and comets are not supported: they
move against the stars, so a fixed image of the sky does not apply (`supported: false`,
`reason: "moving_target"`).

The sensor is drawn as the camera delivers its images: width across, height up. A camera that
records in portrait (every Seestar) is stored with its short side as the width, so its frame opens
taller than wide; the rotation control turns it like any other.

### Sky image

The background is a 1000 px DSS2 colour cut-out from CDS hips2fits, north up and east left, in
gnomonic (TAN) projection centred on the target. A camera sensor is a gnomonic projection too, so
the frame is an exact rectangle on the image whatever the field of view.

The server downloads each image once and keeps it in `data/cache/framing_images/` (trimmed to
200 MiB, oldest first); the browser never calls CDS. To bound that cache, the field of view of a
background is one of a fixed ladder (0.25 to 120 degrees, enough for a 14 mm lens on a full-frame
camera): the page picks the smallest step that is about 1.6 times wider than the widest selected
frame, unless the zoom buttons chose another. The request carries the target's catalogue coordinates
and nothing about the user.

When CDS hips2fits cannot be reached, the server builds the same cut-out itself from the tiles of
the DSS2 colour HiPS published by mirror sites (ESA ESASky, MAST, CSIRO, China-VO - the list CDS
published during its November 2026 incident), tried in that order
(`object_info.DSS2_HIPS_MIRRORS`). `observation/hips_cutout.py` maps each output pixel to the sky,
finds its HEALPix NESTED pixel at the tile resolution hips2fits would use, and averages a 2x2
sub-pixel grid; the result matches hips2fits on the same field. The mirrors serve CDS's own tiles,
so the credit stays "DSS2 Color / CDS HiPS". The same fallback serves the object thumbnails
(`/api/object-image/<filename>`).

Each server (hips2fits and every mirror) is backed off for a few minutes after a failure, so an
unreachable one costs a single timeout. An answer that only refuses one request (400, or a page that
Wikipedia does not have) is not such a failure, here and for the SIMBAD and Wikipedia lookups: it
never pauses them for the other users. A service gone from its address (404) is one. When none answers, the frame is still drawn to scale on a
dark background, and image cards show a neutral placeholder.

### API

- `GET /api/skytonight/framing?target=<id_or_name>` - the resolved target (coordinates, apparent
  size), the image key and allowed fields of view, and one frame per usable combination: field of
  view, image scale, half extent in tangent-plane units, verdict, fill ratio, target size in pixels
  and the mosaic estimate. `default_combination_id` names the best fit.
- `GET /api/skytonight/framing/image/<ra>_<dec>_<fov>.jpg` - the cached background image.

Implementation: `backend/observation/sky_framing.py` (target resolution, image cache),
`backend/equipment/framing.py` (sensor geometry and verdict), `static/js/framing.js`.

---

## Architecture overview

```
Scheduler (backend/skytonight/skytonight_scheduler.py)
  └─ run_calculations()  (backend/skytonight/skytonight_calculator.py)
       ├─ load_targets_dataset()       <- DSOs (OpenNGC / OpenIC / Caldwell / Messier / Herschel400 / Pensack500 / LBN)
       ├─ load_comets_dataset()        <- MPC / JPL comets (auto-updated)
       ├─ Solar-system bodies          <- Skyfield ephemeris (de421.bsp)
       └─ Writes shared JSON to /data/skytonight/
              calculations/dso_results.json
              calculations/bodies_results.json
              calculations/comets_results.json
              calculations/skymap_data.json
              calculations/calculation_results.json   <- metadata-only "all done" signal
              outputs/<target_id>_alttime.json        <- altitude-vs-time graph data
```

The API (`blueprints/skytonight_api.py`) reads these JSON files; it never re-runs the heavy calculation per request.

---

## Scheduler

| Condition | Schedule |
|---|---|
| System clock is valid (NTP / correct date-time) | 1 hour after nautical dawn + 1 hour before nautical dusk + on first startup |
| System clock is invalid / unknown | Every 6 hours |

Multiple Gunicorn workers are protected by a file-level lock so only one worker runs the calculator at a time.

After a run that fails, or that leaves a location without results, the next automatic one waits 5 minutes,
then twice as long after each new failure, up to 1 hour. A manual trigger always starts at once.

---

## Target catalogues

| Catalogue | Source | Notes |
|---|---|---|
| OpenNGC | [PyOngc](https://github.com/mattiaverga/PyOngc) | NGC objects |
| OpenIC | [PyOngc](https://github.com/mattiaverga/PyOngc) | IC objects |
| Messier | subset of OpenNGC | flagged via `identifiers[0]` |
| Caldwell | subset of OpenNGC | extracted from PyOngc `other_identifiers` |
| Herschel 400 | static list in `skytonight_catalogue_builder.py` | Astronomical League H400 program - cross-ref tag injected on matching NGC records |
| Pensack 500 | `backend/catalogues/pensack500.json` | 502 NGC/IC objects - cross-ref tag injected on matching records |
| LBN | `backend/catalogues/lbn.json` | Lynds' Bright Nebulae - 94 cross-refs injected on matching NGC/IC records |
| GaryImm | `backend/catalogues/garyimm_crossrefs.json` + `garyimm_standalone.json` | Astrophotography list by Gary Imm - 133 cross-refs on existing NGC/IC records + 33 standalone objects with no NGC/IC ID (Arp groups, LBN/LDN standalone, etc.) + 34 tags on Sharpless/Barnard/vdB records (200 objects in all) |
| Arp | `backend/catalogues/arp.json` | Arp Atlas of Peculiar Galaxies - 120 NGC/IC cross-refs injected on matching records |
| Sharpless | `backend/catalogues/sharpless.json` | 313 HII emission nebulae (Sh2 catalogue, Sharpless 1959) - all standalone records |
| Barnard | `backend/catalogues/barnard.json` | 343 dark nebulae (Barnard 1927 catalogue) - all standalone records |
| vdB | `backend/catalogues/vdb.json` | 158 reflection nebulae (van den Bergh 1966 catalogue) - all standalone records |
| Abell PNe | `backend/catalogues/abell_pne.json` | 71 large planetary nebulae (Abell 1966 catalogue) - all standalone records |
| Abell Clusters | `backend/catalogues/abell_clusters.json` | 2,712 rich galaxy clusters (Abell, Corwin & Olowin 1989) - all standalone records, size bypassed (null) |
| Comets | [Minor Planet Center](https://minorplanetcenter.net/) / JPL SBDB | auto-refreshed |
| Planets / Moon / Sun | Skyfield `de421.bsp` | already computed elsewhere |

Cross-ref catalogues (Herschel400, Pensack500, LBN, GaryImm, Arp) add a `catalogue_names` entry and a `source_catalogues` tag to existing NGC/IC records; they never add new coordinates or change the preferred display name.  Standalone catalogues (GaryImm, Sharpless, Barnard, vdB, AbellPNe, AbellClusters) create new records for objects with no NGC/IC identifier.  Objects selected by Gary Imm in the Sharpless/Barnard/vdB catalogues receive both the catalogue tag and the GaryImm tag via `extra_catalogues`.

A few OpenNGC addendum objects are the same object as a standalone entry: B 33 and Barnard 33 (Horsehead
Nebula), C 9 and Sh2-155 (Cave Nebula), HCG 92 and Arp 319 (Stephan's Quintet). The builder folds the
standalone entry into the OpenNGC record, which keeps its id, position and name and gains the other designation.
A pair is found by a Barnard, Sharpless or vdB designation both sides carry, however each writes it (`B033` and
`Barnard 33`, `SH 2-155` and `Sh2-155`); a pair with no designation in common is listed in
`_SAME_OBJECT_STANDALONES`. A galaxy group stays a separate target from its member galaxies (the Leo Triplet
and NGC 3623, Arp 269 and NGC 4490), as the framing differs.

PyOngc 1.2.2 carries a few common names that upstream OpenNGC has since moved: the builder puts them on the
object SIMBAD gives them (`_COMMON_NAME_CORRECTIONS`): Flame Nebula on NGC 2024, not IC 434 (which keeps
OpenNGC's "Orion B"), and Cocoon Galaxy on NGC 4490, not NGC 4990.

Target names are preferred in this order: **CommonName -> Messier -> OpenNGC -> OpenIC -> Caldwell -> LBN -> Herschel400 -> Pensack500 -> GaryImm -> Arp -> Sharpless -> Barnard -> vdB -> AbellPNe -> AbellClusters**.

---

## Observability constraints

All constraints are always active (no on/off toggle).

| Parameter | Default | Description |
|---|---|---|
| `altitude_constraint_min` | 30° | Minimum altitude above horizon |
| `altitude_constraint_max` | 80° | Maximum altitude (avoids zenith blind spot) |
| `airmass_constraint` | 2.0 | ≈ 30°+ elevation |
| `size_constraint_min` | 0 arcmin | Minimum angular size (DSOs only); 0 = no lower limit |
| `size_constraint_max` | 300 arcmin | Maximum angular size (DSOs only) |
| `moon_separation_min` | 45° | Minimum angular distance from Moon |
| `moon_separation_use_illumination` | true | When enabled, overrides `moon_separation_min` with Moon illumination % -> degrees (1 % = 1°) |
| `fraction_of_time_observable_threshold` | 0.50 | DSOs must be within constraints for ≥ 50 % of the night, or for at least 1 hour (so a spring target that transits before dusk still appears) |
| `north_to_east_ccw` | false | Azimuth convention; false = clockwise (standard) |

> **Bodies** (planets, Moon) use a relaxed minimum fraction of **0.05** (≈ 22 min) instead of the DSO threshold, because a planet visible for 3 h in a 7 h night is still a prime target.

---

## AstroScore

AstroScore is a dimensionless number in **[0, 1]** that ranks targets by their suitability for astrophotography tonight from the configured location.

### Normalisation helper

All sub-scores use a linear clamp:

$$\text{normalise}(x, x_{\min}, x_{\max}) = \max\!\left(0,\;\min\!\left(1,\;\frac{x - x_{\min}}{x_{\max} - x_{\min}}\right)\right)$$

### 1 - Visibility score (weight 0.40)

Measures how well-placed the target is in the sky:

$$\text{scoreVisibility} = 0.5 \cdot \text{normalise}(\text{altMax},\;20°,\;90°) + 0.3 \cdot \text{normalise}(\text{obsHours},\;0\text{ h},\;8\text{ h}) + 0.2 \cdot \text{normalise}(\text{altMeridian},\;20°,\;90°)$$

| Input | Description |
|---|---|
| `alt_max` | Peak altitude reached during the night (degrees) |
| `obs_hours` | Total hours within all constraints |
| `alt_meridian` | Altitude at meridian transit (degrees) |

### 2 - Sky quality score (weight 0.25)

Penalises Moon interference:

$$\text{moonImpact} = \text{moonPhase} \times \left(1 - \frac{\text{angularDistMoon}}{180°}\right)$$

$$\text{scoreSky} = \max(0,\;1 - \text{moonImpact})$$

| Input | Description |
|---|---|
| `moon_phase` | Illuminated fraction of Moon disk, 0 (new) - 1 (full) |
| `angular_dist_moon` | Angular separation between target and Moon (degrees); defaults to 180° when unavailable |

### 3 - Object score (weight 0.25)

Rewards intrinsically bright, high-contrast targets using surface brightness:

$$\text{SB} \approx \text{magnitude} + 2.5 \times \log_{10}\!\left(\pi \times \left(\frac{\text{sizeArcmin}}{2}\right)^2\right)$$

$$\text{scoreObject} = 1 - \text{normalise}(\text{SB},\;12,\;22)$$

Inverting the normalisation means a **low SB value** (brighter, easier to image) -> **high score**.

| Range | Meaning |
|---|---|
| SB ≤ 12 | Very bright extended object -> score = 1.0 |
| SB = 17 | Mid-range -> score ≈ 0.5 |
| SB ≥ 22 | Very faint/diffuse -> score = 0.0 |

When magnitude or size data are unavailable, a neutral value of **0.5** is used.

### 4 - Comfort score (weight 0.10)

Rewards targets that are observable during convenient evening hours:

$$\text{timeBonus} = \begin{cases} 1.0 & \text{if the observable window starts between 21:00 and 01:59} \\ 0.5 & \text{if it starts between 02:00 and 03:59} \\ 0.0 & \text{otherwise} \end{cases}$$

$$\text{scoreComfort} = 0.5 \times \text{normalise}(\text{obsHoursInWindow},\;0\text{ h},\;6\text{ h}) + 0.5 \times \text{timeBonus}$$

`obs_hours_in_window` is currently the target's total observable hours for the night (the calculator passes the same value as for the visibility score).

### 5 - Final weighted sum

$$\text{astroScore} = 0.40 \times \text{scoreVisibility} + 0.25 \times \text{scoreSky} + 0.25 \times \text{scoreObject} + 0.10 \times \text{scoreComfort}$$

### 6 - Bonuses

Applied after the weighted sum, before final clamping:

| Condition | Bonus |
|---|---|
| Planet at opposition (`is_planet=True` AND `is_opposition=True`) | +0.20 |
| Object in Messier catalogue | +0.05 |

The final value is clamped to **[0.0, 1.0]** and rounded to 4 decimal places.

### Score interpretation

| AstroScore | Interpretation |
|---|---|
| 0.85 - 1.00 | Exceptional - ideal conditions |
| 0.65 - 0.84 | Good - recommended target |
| 0.45 - 0.64 | Average - worth imaging if nothing better |
| < 0.45 | Poor - significant limitation (moon, low altitude, faint object) |

### Difficulty rating

Alongside AstroScore, every target also gets a static `difficulty_score` (0-100) and `difficulty`
label (`beginner` / `intermediate` / `advanced`), computed once per calculation run from
magnitude, angular size, and surface brightness. Unlike AstroScore, difficulty does not depend on
location, date, or Bortle class - the same object is always the same difficulty everywhere. It
powers the SkyTonight difficulty filter/badges, the "Tonight for you" recommendations panel, and
the Beginner Catalog. Full model and thresholds: [BEGINNER_EXPERIENCE.md](BEGINNER_EXPERIENCE.md).

---

## Light Pollution Integration

AstroScore includes an optional light pollution penalty based on your site's **Bortle class** or a direct **SQM** (Sky Quality Meter) reading.

### Configuration

Set your site's Bortle class in **App settings -> Locations -> (edit a preset) -> Sky quality**:

- **Bortle Class** (dropdown 1-9): choose the class that matches your observing site. You can look up your location on [lightpollutionmap.info](https://www.lightpollutionmap.info) using the *World Atlas* layer.
- **SQM** (optional, mag/arcsec²): enter if you have a real SQM-meter reading. This overrides the Bortle midpoint estimate and gives more precise weighting.

Leaving both fields empty disables the feature entirely - AstroScore behaves exactly as before.

### How it affects AstroScore

The LP factor is applied to the **sky score** component (weight 0.25) of AstroScore, which already accounts for moon phase and angular distance. The combined factor degrades the sky score in proportion to your light pollution level.

Different object types respond differently to light pollution:

| Object type | LP sensitivity | Notes |
|---|---|---|
| Galaxy | 1.0 (full) | Very sensitive to sky gradient |
| Nebula | 0.85 | Broadband is affected |
| Cluster | 0.50 | Moderately affected |
| Comet | 0.70 | Moderately affected |
| Asteroid | 0.60 | Moderately affected |
| Planet | 0.05 | Effectively immune |
| Moon | 0.00 | Completely immune |
| Any other type | 0.80 | Default |

The factor is `1 - sensitivity x (1 - base)`, with `base = normalise(SQM, 17, 22)^1.5`. At a Bortle 5 (suburban) site a galaxy keeps about 60 % of its sky score (Bortle 2: about 91 %, so a third less), while a planet keeps 98 %.

### API

`GET /api/skyquality` returns the current sky quality configuration:

```json
{
  "bortle": 5,
  "sqm": 20.55,
  "sqm_source": "bortle_midpoint",
  "light_pollution_factor": 0.5196,
  "description": "Suburban"
}
```

`sqm_source` is one of `"user_measured"`, `"bortle_midpoint"`, or `"not_configured"`.

---

- **Barnard dark nebulae**: Barnard (1927), VizieR VII/220A
- **van den Bergh reflection nebulae**: van den Bergh (1966), VizieR VII/21
- **Abell planetary nebulae**: Abell (1966), ApJS 12, 391; coordinates from SIMBAD (CDS, Strasbourg)
- **Abell galaxy clusters**: Abell, Corwin & Olowin (1989), ApJS 70, 1; VizieR VII/110A
- **Minor Planet Center comet elements**: [minorplanetcenter.net](https://minorplanetcenter.net/)
- **JPL Small-Body Database**: [NASA JPL](https://ssd.jpl.nasa.gov/tools/sbdb_lookup.html)
- **Skyfield ephemeris**: DE421 / DE430 via [Skyfield](https://rhodesmill.org/skyfield/)
- **Astropy**: coordinate transforms, moon illumination

---

## Output files

All paths are relative to `/data/skytonight/`.

| File | Description |
|---|---|
| `calculations/dso_results.json` | Deep-sky objects passing all constraints, sorted by AstroScore desc. Each entry also carries `surface_brightness` (mean mag/arcmin^2 from integrated magnitude + catalogue size, or `null`) and `hourly_altitude` (a compact `[{h, alt}]` vector, altitude linearly interpolated to the top of each local hour spanned by the night grid) - both feed the v1.4 advanced DSO filters without re-reading per-target alttime files |
| `calculations/bodies_results.json` | Solar-system bodies (planets, Moon, etc.) |
| `calculations/comets_results.json` | Comets from MPC |
| `calculations/skymap_data.json` | Sky map trajectory data: `times_utc`, and `az` / `alt` arrays on the same samples per visible target |
| `calculations/calculation_results.json` | Metadata-only file written last; signals that all calculation files are complete |
| `outputs/<id>_alttime.json` | Altitude-vs-time series for the popup chart (15-min resolution) |
| `runtime/scheduler_status.json` | Scheduler run state, progress, last duration |
| `logs/last_calculation.log` | Last run log lines (JSONL format: one entry per phase), shown in *App settings -> Logs* |

---

## API endpoints

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/skytonight/scheduler/status` | Scheduler status, progress, last run time - limited to the caller's locations ([details](LOCATIONS.md#what-an-account-sees)) |
| `POST` | `/api/skytonight/scheduler/trigger` | Manually trigger a recalculation (admin) |
| `GET` | `/api/skytonight/dataset/status` | Dataset build status and catalogue counts |
| `POST` | `/api/skytonight/dataset/rebuild` | Force a dataset rebuild |
| `GET` | `/api/skytonight/data/dso` | Deep-sky results for the UI (reactive, per-section) - optional `?catalogue=` filter, plus the [advanced filters](#advanced-dso-filters) |
| `GET` | `/api/skytonight/data/bodies` | Solar-system body results (reactive, per-section) |
| `GET` | `/api/skytonight/data/comets` | Comet results (reactive, per-section) |
| `GET` | `/api/skytonight/data/transients` | [New supernovae and novae](#new-supernovae-and-novae) with their visibility tonight |
| `GET` | `/api/skytonight/transients/highlights` | The remarkable ones observable tonight, three at most |
| `POST` | `/api/skytonight/combination-recommendations` | Rate the user's equipment combinations (1-5) for one target |
| `GET` | `/api/skytonight/visibility-calendar` | 12-month visibility calendar for one fixed deep-sky target - see [Target visibility calendar](#target-visibility-calendar) |
| `GET` | `/api/skytonight/framing` | Framing simulator data for one fixed deep-sky target - see [Framing simulator](#framing-simulator) |
| `GET` | `/api/skytonight/framing/image/<filename>` | Cached DSS2 background image of the framing simulator |
| `GET` | `/api/skytonight/alttime/<id>` | Altitude-time data for one target |
| `GET` | `/api/skytonight/skymap` | Sky map trajectory data |
| `GET` | `/api/skytonight/log` | Last calculation log content (JSONL), every location included (admin) |

Full parameter details: [API_ENDPOINTS.md](API_ENDPOINTS.md)

---

## Source references

- **New supernovae and novae**: [Transient Name Server](https://www.wis-tns.org), the official IAU mechanism for reporting astronomical transients
- **OpenNGC / OpenIC**: Mattia Verga, [PyOngc](https://github.com/mattiaverga/PyOngc), CC BY-SA 4.0
- **Herschel 400**: [Astronomical League Herschel 400 Observing Program](https://www.astroleague.org/herschel-400-observing-program/)
- **Pensack 500**: original list by Pensack, [Cloudy Nights - 500 Best DSO List](https://www.cloudynights.com/forums/topic/472872-500-best-dso-list)
- **LBN cross-refs**: Lynds' Bright Nebulae catalogue, YAML source via [uptonight](https://github.com/mawinkler/uptonight)
- **GaryImm**: astrophotography list compiled by Gary Imm, YAML source via [uptonight](https://github.com/mawinkler/uptonight)
- **Arp Atlas of Peculiar Galaxies**: Halton Arp (1966); NGC/IC cross-refs from NASA/IPAC Extragalactic Database (NED)
- **Sharpless catalogue**: Sharpless (1959), VizieR VII/20
