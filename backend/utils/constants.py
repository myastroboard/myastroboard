"""
Shared constants and configuration for MyAstroBoard backend
Centralizes commonly used values to avoid duplication and ensure consistency
"""

import os

# Directory paths
DEFAULT_DATA_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'data'))
DATA_DIR = os.environ.get('DATA_DIR', DEFAULT_DATA_DIR)
DATA_DIR_CACHE = os.path.join(DATA_DIR, 'cache')
IERS_CACHE_FILE = os.path.join(DATA_DIR_CACHE, 'iers', 'finals2000A.all')
SKYTONIGHT_DIR = os.environ.get('SKYTONIGHT_DIR', os.path.join(DATA_DIR, 'skytonight'))
SKYTONIGHT_CATALOGUES_DIR = os.path.join(SKYTONIGHT_DIR, 'catalogues')
SKYTONIGHT_DATASET_FILE = os.path.join(SKYTONIGHT_CATALOGUES_DIR, 'targets.json')
SKYTONIGHT_CALCULATIONS_DIR = os.path.join(SKYTONIGHT_DIR, 'calculations')

# File paths
LOG_FILE = os.path.join(DATA_DIR, 'myastroboard.log')
CONDITIONS_FILE = os.path.join(DATA_DIR_CACHE, 'conditions.json')
CONFIG_DIR = os.path.join(SKYTONIGHT_DIR, 'configs')
OUTPUT_DIR = os.path.join(SKYTONIGHT_DIR, 'outputs')
SKYTONIGHT_OUTPUT_DIR = os.path.join(SKYTONIGHT_DIR, 'outputs')
SKYTONIGHT_LOGS_DIR = os.path.join(SKYTONIGHT_DIR, 'logs')
SKYTONIGHT_RUNTIME_DIR = os.path.join(SKYTONIGHT_DIR, 'runtime')
SKYTONIGHT_CALCULATION_LOG_FILE = os.path.join(SKYTONIGHT_LOGS_DIR, 'last_calculation.log')
SKYTONIGHT_SCHEDULER_STATUS_FILE = os.path.join(SKYTONIGHT_RUNTIME_DIR, 'scheduler_status.json')
SKYTONIGHT_SCHEDULER_TRIGGER_FILE = os.path.join(SKYTONIGHT_RUNTIME_DIR, 'scheduler_trigger')
SKYTONIGHT_SCHEDULER_LOCK_FILE = os.path.join(SKYTONIGHT_RUNTIME_DIR, 'scheduler.lock')

# API/Service URLs
URL_OPENMETEO = "https://api.open-meteo.com/v1/forecast"

# Multi-location profiles (v1.2)
# Hard cap on admin-created location presets. NOT admin-configurable: every
# self-hosted install shares the same free, keyless Open-Meteo/7Timer capacity
# pool, so this is a collective-good constraint (avoid provider-side blacklisting),
# not a per-install tuning knob. Full rate-limit derivation: docs/LOCATIONS.md.
MAX_LOCATIONS = 5

# Session Analytics wishlist (v1.5)
# Hard cap on wishlist entries per user. The wishlist's "next visibility window" sort
# folds every item through one shared per-night ephemeris grid, so the cost is linear in
# this number; 500 keeps that pass and the JSON file bounded without being a limit a real
# observing wishlist runs into.
MAX_WISHLIST_ITEMS = 500

# Multi-night imaging projects (v1.10)
# Hard cap on projects per user. A project is a commitment of many nights, so even a busy
# imager runs a handful at once; the cap bounds the weekly visibility pass (26 sampled
# nights folded over every project) and the stored document.
MAX_IMAGING_PROJECTS = 100

# Server-side debounce for the SkyTonight live-conditions fetch (use_cache=False
# Open-Meteo call). Bounds the worst-case per-location call rate
# See docs/LOCATIONS.md "Rate-limit analysis".
SKYTONIGHT_LIVE_CONDITIONS_DEBOUNCE_SECONDS = 300

# Cache configuration
CACHE_TTL = 1800  # seconds (legacy default, prefer per-job TTLs below)
CACHE_SCHEDULER_INTERVAL_SECONDS = 300  # 5 minutes

# Per-job cache TTLs - each cache is refreshed only when its own TTL expires.
# The scheduler polls every ~5 min but only runs a job if its TTL has elapsed.
CACHE_TTL_MOON_REPORT = 7200  # 2 hours - moon phase changes gradually (~0.5%/h)
CACHE_TTL_DARK_WINDOW = 7200  # 2 hours - derived from moon report (same TTL)
CACHE_TTL_MOON_PLANNER = 7200  # 2 hours - 7-night forecast, daily precision
CACHE_TTL_SUN_REPORT = 21600  # 6 hours - sunrise/sunset changes ~1 min/day
CACHE_TTL_BEST_WINDOW = 10800  # 3 hours - observation window changes slowly
CACHE_TTL_SOLAR_ECLIPSE = 86400  # 24 hours - next event is months away
CACHE_TTL_LUNAR_ECLIPSE = 86400  # 24 hours - next event is months away
CACHE_TTL_HORIZON_GRAPH = 21600  # 6 hours - daily arc computed for the full day
CACHE_TTL_AURORA = 3600  # 1 hour  - geomagnetic forecast updates hourly
CACHE_TTL_ISS_PASSES = 21600  # 6 hours - 20-day window, stable predictions
CACHE_TTL_CSS_PASSES = 21600  # 6 hours - 20-day window, stable predictions
CACHE_TTL_PLANETARY_EVENTS = 86400  # 24 hours - 365-day planetary forecast
CACHE_TTL_SPECIAL_PHENOMENA = 86400  # 24 hours - annual events (equinoxes, etc.)
CACHE_TTL_SOLAR_SYSTEM_EVENTS = 86400  # 24 hours - annual events (meteor showers, etc.)
CACHE_TTL_SIDEREAL_TIME = 3600  # 1 hour  - hourly precision is sufficient
CACHE_TTL_SEEING_FORECAST = 21600  # 6 hours - 7Timer API resolution
CACHE_TTL_PLANETS_TONIGHT = 3600  # 1 hour  - tonight's planets; moves to the next night soon after dawn

# New supernovae and novae - the TNS writes its list once a day, shortly after 0:00 UTC. A turn with
# nothing missing asks it nothing; after a failure this is also how long before it is asked again.
CACHE_TTL_TRANSIENTS = 10800  # 3 hours

# IERS-A Earth-orientation data - covers ~1 year ahead from download date; 21-day TTL is well within that window
CACHE_TTL_IERS = 1814400  # 21 days

# Spaceflight cache TTLs (Launch Library 2 free tier: ~15 req/h - keep calls minimal)
CACHE_TTL_SPACEFLIGHT_LAUNCHES = 7200  # 2 hours - free tier ~15 req/h; 3 endpoints per cycle → max 2 cycles/h
CACHE_TTL_SPACEFLIGHT_ASTRONAUTS = 21600  # 6 hours - crew changes are rare
CACHE_TTL_SPACEFLIGHT_EVENTS = 7200  # 2 hours - free tier budget; events timeline changes slowly

# Weather API configuration
WEATHER_CACHE_TTL = 3600  # seconds (1 hour)
CACHE_TTL_WEEK_OUTLOOK = 10800  # 3 hours - seven nights ahead; one Open-Meteo request per location and refresh
CACHE_TTL_ASTRO_WEATHER = 1800  # 30 min - jet-stream-aware astro analysis; matches Open-Meteo hourly resolution

# Version update check configuration
VERSION_UPDATE_CACHE_TTL = 14400  # seconds (4 hours)
OPENMETEO_RETRY_COUNT = 2
OPENMETEO_BACKOFF_FACTOR = 0.5

# Astronomical constants (angles in degrees)
ASTRONOMICAL_NIGHT_ALTITUDE = -18  # Sun altitude for astronomical night
NAUTICAL_TWILIGHT_ALTITUDE = -12  # Sun altitude for nautical twilight
CIVIL_TWILIGHT_ALTITUDE = -6  # Sun altitude for civil twilight
MOON_ILLUMINATION_THRESHOLD = 15  # Percentage - moon considered "low" below this
MOON_ALTITUDE_PRACTICAL = 5  # Degrees - minimum moon altitude for visibility
WIND_TRACKING_THRESHOLD = 15.0  # km/h - wind speed that affects mount tracking
ASTRO_BEST_PERIOD_MIN_DURATION_HOURS = 2.0  # Hide short windows that are not practical for setup/imaging

# Logging configuration
LOG_MAX_BYTES = 10 * 1024 * 1024  # 10MB
LOG_BACKUP_COUNT = 5
LOG_LEVEL = os.environ.get('LOG_LEVEL', 'WARNING').upper()  # Global log level for file output
CONSOLE_LOG_LEVEL = os.environ.get('CONSOLE_LOG_LEVEL', 'WARNING').upper()  # Console log level

# SkyTonight dataset configuration
SKYTONIGHT_PREFERRED_NAME_ORDER = [
    'CommonName',
    'Messier',
    'OpenNGC',
    'OpenIC',
    'Caldwell',
    'LBN',
    'Herschel400',
    'Pensack500',
    'GaryImm',
    'Arp',
    'Sharpless',
    'Barnard',
    'vdB',
    'AbellPNe',
    'AbellClusters',
]
