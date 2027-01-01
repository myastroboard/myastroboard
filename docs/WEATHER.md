# Weather & Conditions

The Weather tab provides atmospheric conditions specifically analysed for astronomical observation and astrophotography. It combines two independent data sources: **Open-Meteo** for standard meteorological data and **7Timer** for seeing and transparency forecasts.

---

## Tab layout

| Location | Content |
|----------|---------|
| **Weather tab -> Weather** | Hourly weather forecast cards (temperature, humidity, wind, clouds, precipitation), each with a quality label from `observation_score` |
| **Weather tab -> Seeing** | 7Timer astronomical seeing and transparency forecast |
| **Weather tab -> Observation Conditions** | A fast go / no-go scan of the coming night: a hero "Night score" chart (the `observation_score` line, colour-banded, best-window caption), then a "Sky" chart (cloud cover total + layers, fog, precipitation) and an "Atmosphere & tracking" chart (seeing, transparency, mount stability, lifted index). Window = now to ~2 h past dawn, minimum 6 h. Reads `/api/weather/astro-analysis`. |
| **Astrophotography tab -> Astrophotography** | Current conditions, the "Score de la Nuit" hourly timeline, horizon graph, best observation periods, weather alerts and the advanced hour-by-hour analysis charts |

---

## Weather alerts

**Module**: `backend/weather/weather_astro.py` (alert generation)

Alerts are generated from the astro analysis of the Open-Meteo data, for the **next 6 hours**
(`AstroWeatherAnalyzer._generate_weather_alerts()`). Each alert carries the first hour that
triggers it:

| Alert | Severity | Trigger condition |
|-------|----------|-------------------|
| Dew warning | high | Dew risk `CRITICAL`: temperature within 1 °C of the dew point |
| Wind warning | high | Mount tracking impact `CRITICAL`: 10 m wind above 25 km/h |
| Seeing warning | medium | Pickering seeing estimate 3 or less |
| Transparency warning | medium | `transparency_score` 30 or less |

Alerts are translated using the i18n system (`?lang=`) and served by `GET /api/weather/alerts`. They
show as a warning icon in the navbar (a click lists them) and in the *Weather Alerts* card of the
Astrophotography tab.

---

## Open-Meteo weather forecast

**Source**: [Open-Meteo](https://open-meteo.com/) - free, no API key required.

**Cache TTL**: 1 hour (`WEATHER_CACHE_TTL` in `utils/constants.py`).

**Module**: `backend/weather/weather_openmeteo.py`

### Variables fetched

| Variable | Use |
|----------|-----|
| `temperature_2m` | Temperature at 2 m (°C / °F) |
| `relative_humidity_2m` | Relative humidity (%) |
| `dew_point_2m` | Dew point - distance from ambient drives fog/dew warning |
| `precipitation_probability` | Rain/snow probability (%) |
| `cloud_cover` | Total cloud cover (%) |
| `cloud_cover_low` | Low-altitude clouds (0-3 km) |
| `cloud_cover_mid` | Mid-altitude clouds (3-8 km) |
| `cloud_cover_high` | High-altitude clouds (cirrus, 8+ km) |
| `wind_speed_10m` | Surface wind speed |
| `wind_direction_10m` | Surface wind direction |
| `surface_pressure` | Atmospheric pressure (hPa) |
| `visibility` | Horizontal visibility (km) |
| `wind_speed_80m`, `120m` | Upper-atmosphere wind for jet-stream analysis |

### Cloud layer discrimination

The three cloud-cover layers help astrophotographers distinguish:
- **Low clouds** (fog, stratus) - completely block imaging.
- **Mid clouds** (altocumulus) - usually opaque, block imaging.
- **High clouds** (cirrus) - thin and sometimes transparent; imaging may still be possible.

Total cloud cover is shown as the primary go/no-go indicator.

The astro analysis turns the three layers into `cloud_discrimination`, the share of sky left clear
(`clear_sky_percent()`). The layers stack, so their clear fractions multiply; each layer blocks its
cover times its opacity (`CLOUD_LAYER_OPACITY`: low 1.0, mid 0.6, high 0.3). An overcast low
layer gives 0 whatever the layers above it, and 100 % cirrus alone gives 70. The transparency
score uses the same clear-sky share for its cloud term.

### Rate-limiting behaviour

Open-Meteo free tier allows a limited number of concurrent requests. `weather/weather_openmeteo.py` implements two protections:

| Guard | Behaviour |
|-------|-----------|
| Single-flight lock | Only one concurrent call is made for the hourly forecast |
| Global concurrency cooldown | If a "Too many concurrent requests" error is received, **all** Open-Meteo callers back off for 90 seconds (`_GLOBAL_CONCURRENCY_COOLDOWN`) |

When rate-limited, the API returns the **last successful response** (stale-while-error) to avoid empty screens.

---

## Astro weather analysis

**Module**: `backend/weather/weather_astro.py`

**Class**: `AstroWeatherAnalyzer`

This module transforms raw Open-Meteo variables into astrophotography-specific metrics. It calculates conditions for up to 48 hours and caches results for 30 minutes (in-process), and the cache scheduler additionally keeps a 24 h analysis warm per location in the `astro_weather` shared cache (see `docs/CACHE_SYSTEM.md`).

### The observation score (single source of truth)

`observation_score` (0-10) is the one overall astrophotography-quality number in the app. It is
computed in one place, `weather_astro.observation_scores()`:

```
components = [seeing_pickering*10, transparency_score, cloud_discrimination, tracking_stability_score]   # each 0-100
blended    = 0.5 * average(components) + 0.5 * min(components)
observation_score = blended * dew_factor(dew_risk_score) * precipitation_factor / 10
```

- **The weakest component weighs half** (`OBSERVATION_SCORE_WEAKEST_WEIGHT`). A night is only as
  good as its worst factor: with a plain average, three fair components (seeing 6, clear sky 76 %,
  tracking 60) hid a poor transparency and the hour read "good".
- `seeing_pickering` is 1-10; the other three components are **0-100** (so `transparency_score`, `cloud_discrimination` and `tracking_stability_score` must all stay on that scale - a component accidentally left on a 0-1 scale silently contributes almost nothing).
- `dew_factor` lowers the score by up to 20 % (`DEW_PENALTY_MAX`) when the dew risk score is
  below 50: 0.92 at a high risk (score 30), 0.84 at a critical one (score 10). Dew is handled with a
  heater band, so it is a penalty, not a veto.
- `precipitation_factor` (0-1) is a multiplicative veto, not an averaged component.

The [week outlook](ASTROPHOTOGRAPHY.md#week-outlook-weatherweek_outlookpy) averages it over the dark hours of
each coming night.

The label every screen puts on it is the same: 8 and up excellent, 6 good, 4 fair, 2 poor, below
that bad. The "best observation periods" are the night hours with a score of 7 or more.

It is shown, unchanged, by the navbar sky widget pill, the location switcher, the Weather tab's hourly cards (served on `/api/weather/forecast` as `condition`, x10 to a 0-100 range) and the "Score de la Nuit" hourly cards. `weather/weather_openmeteo.py` no longer derives its own overall score.

### Seeing estimate (Pickering scale)

The seeing estimate is derived from wind speed at multiple altitudes and atmospheric stability proxies available from Open-Meteo:

| Pickering | Quality | Conditions |
|-----------|---------|------------|
| 1-3 | Poor | Strong winds, turbulent atmosphere |
| 4-5 | Fair | Moderate conditions |
| 6-7 | Good | Suitable for deep-sky imaging |
| 8-9 | Very good | Suitable for planetary imaging |
| 10 | Perfect | Exceptional stability |

> **Note**: This is a *model-derived* estimate. For high-resolution planetary imaging, cross-check with the 7Timer seeing forecast below.

### Transparency (limiting magnitude)

`transparency_score` (0-100) is estimated from cloud cover, humidity, and visibility, and is then mapped linearly onto a limiting magnitude between `MAGNITUDE_LIMIT_ZENITH_MIN` (4.0) and `MAGNITUDE_LIMIT_ZENITH_MAX` (8.0):

$$m_\text{lim} = m_{\text{lim,zenith}} - \Delta(\text{cloud},\, \text{humidity},\, \text{visibility})$$

| mag/arcsec² | Sky quality |
|-------------|-------------|
| ≥ 7.5 | Excellent dark sky |
| 6.5 - 7.4 | Good |
| 5.5 - 6.4 | Average suburban |
| ≤ 5.0 | Light-polluted / cloudy |

### Dew point warning

Each hour gets a dew risk from the spread between temperature and dew point (`analyze_dew_point_alerts()`): `CRITICAL` at 1 °C or less, `HIGH` at 2 °C or less, `MODERATE` at 4 °C, `LOW` at 8 °C, `MINIMAL` above. A `CRITICAL` hour in the next 6 hours raises the dew alert ([Weather alerts](#weather-alerts)); `HIGH` and `CRITICAL` also lower the observation score (`dew_factor`). Dew on optics ends a session; plan dew heaters accordingly.

### Jet stream impact

Wind speed at 80 m and 120 m altitude is used as a proxy for jet-stream influence. High upper-atmosphere winds correlate with poor seeing even when the surface is calm.

### Best astro period

`AstroWeatherAnalyzer._find_best_observation_periods()` keeps the night hours (inside the
astronomical night computed by SkyTonight, when available) whose `observation_score` is 7 or more,
groups consecutive ones into periods, drops the periods shorter than 2 hours
(`ASTRO_BEST_PERIOD_MIN_DURATION_HOURS`) and returns at most five, best average score first.

These "best period" cards are displayed in the Astrophotography tab.

---

## 7Timer seeing forecast

**Source**: [7Timer ASTRO product](https://www.7timer.info/)

**Cache TTL**: 6 hours (`CACHE_TTL_SEEING_FORECAST`). On a fetch failure, the cache is left
untouched (previous good forecast keeps being served) instead of being overwritten with a
failure marker - a transient 7Timer outage no longer blanks the tab for the full TTL window,
since the next 5-minute scheduler tick retries once the existing entry's TTL naturally elapses.

**Module**: `backend/astroweather/seeing_forecast_7timer.py`

**Class**: `SeeingForecastService`

7Timer's ASTRO product returns eight fields per 3-hourly timepoint: `seeing`, `transparency`,
`cloudcover`, `lifted_index`, `rh2m` (humidity), `wind10m` (direction + speed class), `temp2m`
and `prec_type`. All of them are decoded and surfaced - not just seeing - and combined into a
single composite `quality_score` (0-10) per timeslot.

### Seeing scale (7Timer)

| Value | Label | FWHM | Notes |
|-------|-------|------|-------|
| 1 | Excellent | < 0.5 arcsec | Perfect for planetary imaging |
| 2 | Very Good | 0.5 - 0.75 arcsec | Excellent planetary detail |
| 3 | Good | 0.75 - 1 arcsec | Very good for planetary imaging |
| 4 | Moderate | 1 - 1.25 arcsec | Fair for planetary imaging |
| 5 | Fair | 1.25 - 1.5 arcsec | Usable with reduced fine detail |
| 6 | Poor | 1.5 - 2 arcsec | Poor conditions |
| 7 | Very Poor | 2 - 2.5 arcsec | Unsuitable for high-res imaging |
| 8 | Bad | > 2.5 arcsec | Unsuitable for planetary imaging |

### Transparency scale (7Timer)

7Timer's transparency field is the atmospheric extinction, in magnitudes per air mass, on a 1-8
scale where the lower the better (1 = less than 0.3 mag per air mass, the clearest air). So that the
whole application reads transparency one way only, `_to_app_transparency()` flips it on reception
(`9 - raw`): everywhere in MyAstroBoard - the forecast, the composite score, the icon colours, the
Observation Log ("8 = best") and Session Analytics - transparency runs from **1 = worst to 8 = best**.

| Value | Label shown by MyAstroBoard | Mag per air mass | 7Timer raw value |
|-------|-------|-------------------|---|
| 1 | Very Poor | > 1 | 8 |
| 2 | Poor | 0.85 - 1 | 7 |
| 3 | Below Average | 0.7 - 0.85 | 6 |
| 4 | Average | 0.6 - 0.7 | 5 |
| 5 | Above Average | 0.5 - 0.6 | 4 |
| 6 | Good | 0.4 - 0.5 | 3 |
| 7 | Very Good | 0.3 - 0.4 | 2 |
| 8 | Excellent | < 0.3 | 1 |

### Cloud cover scale (7Timer)

1-9 scale, 1 = clearest (0-6% cover), 9 = fully overcast (94-100% cover).

### Wind speed scale (7Timer, 10m)

1-8 scale from calm (< 0.3 m/s) to hurricane (> 32.6 m/s), paired with a compass direction.

### Composite quality score

Each forecast point's `quality_score` (0-10, higher is better) combines four of the raw 7Timer
fields:

| Component | Weight | Why |
|-----------|--------|-----|
| Seeing | 35% | 7Timer's own astronomy-specific model output (not a proxy) |
| Transparency | 30% | Same - 7Timer's own model output |
| Cloud cover | 25% | Strongest remaining go/no-go signal |
| Wind speed | 10% | Tracking-stability proxy |

Active precipitation (`prec_type` != `none`) is a hard multiplicative veto (score × 0.1) rather
than an averaged component, the same convention used by `weather_astro.py`'s
`precipitation_factor`: rain or snow shouldn't be masked by otherwise-clear metrics.
`lifted_index` is decoded and exposed but not scored, since 7Timer's `seeing` value already
folds atmospheric stability into its own model.

The Seeing sub-tab renders this as an hourly timeline in the same visual style as the
Astrophotography tab's "Score de la Nuit" (`night-score-timeline`): one card per timeslot with
the combined score, a quality badge, and an icon row for every underlying metric (seeing,
transparency, cloud cover, wind, humidity, precipitation).

### Best windows

Two "best window" cards are computed from the forecast:

- **Best Seeing Window** - longest consecutive run with `seeing` ≤ 3 (Good or better),
  unchanged from the original seeing-only definition - still the relevant metric for planetary
  imagers.
- **Best Overall Window** - longest consecutive run with `quality_score` ≥ 6 (Good or better),
  reflecting the full picture (seeing + transparency + clouds + wind).

---

## Data sources

- **Open-Meteo**: [open-meteo.com](https://open-meteo.com/) - free, open-source weather API; no account required.
- **7Timer**: [7timer.info](https://www.7timer.info/) - free astronomical weather service based on GFS model data; no account required.

---

## API endpoints

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/api/weather/forecast` | Full hourly weather forecast from Open-Meteo; each hour's `condition` is the unified `observation_score` x10, merged from the `astro_weather` cache |
| `GET` | `/api/weather/astro-analysis` | Astrophotography metrics (seeing, transparency, best period); the 24 h / default-language request is served from the `astro_weather` cache |
| `GET` | `/api/weather/astro-current` | Current-hour astrophotography conditions snapshot (served from the `astro_weather` cache when warm) |
| `GET` | `/api/weather/alerts` | Active weather alerts list |
| `GET` | `/api/seeing-forecast` | 7Timer seeing and transparency time-series |
| `GET` | `/api/week-outlook` | The next seven nights, each scored over its dark hours with the same observation score (see [ASTROPHOTOGRAPHY.md](ASTROPHOTOGRAPHY.md#week-outlook-weatherweek_outlookpy)) |
