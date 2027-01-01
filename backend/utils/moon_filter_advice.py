"""Moon-aware filter advice (v1.10).

Three pure building blocks, shared by SkyTonight, Plan My Night and the Moon phase calendar
(kept in ``utils`` so none of them imports another feature):

- ``shooting_mode()``: whether a target is a broadband subject or one a narrowband or
  dual-band filter can still capture under a bright Moon, from its object type, with the
  source catalogue as a hint only when the type is ambiguous. Anything else is ``None``
  ("undetermined"): never a guess.
- ``filter_family()``: the family of an equipment filter, from its ``filter_type``.
- ``moon_level()`` / ``build_moon_advice()``: tonight's Moon in four levels, and the advice
  that goes with it, given the user's equipment.

The thresholds are rules of usage, not laws of physics, and are presented to the user as
advice; their origin is documented in docs/SKYTONIGHT.md (Moon-aware filter advice). The
AstroScore is deliberately left unchanged in this release.
"""

from typing import Any

NARROWBAND = 'narrowband'
BROADBAND = 'broadband'

# Below this illumination a night counts as moonless. Same value as the Moon phase
# calendar's "moonless" cells and the Moon planner's 'illumination' dark-window mode.
MOONLESS_ILLUMINATION_PERCENT = 15.0
# From about a quarter Moon up, broadband targets lose most of their contrast while the
# Moon is up; the usual practice is to switch to narrowband or dual-band imaging.
MOONLIT_ILLUMINATION_PERCENT = 50.0
# A Moon-free stretch of the astronomical night at least this long is worth planning a
# broadband target into (a short session's worth of subs).
MIN_MOONLESS_WINDOW_HOURS = 2.0
# Below a moderate Moon, a broadband target this far from the Moon is still worth it.
MODERATE_MOON_MIN_SEPARATION_DEG = 90.0
# Tolerance when comparing the Moon-free hours with the whole astronomical night (the
# planner samples every 10 minutes).
_FULL_NIGHT_TOLERANCE_HOURS = 0.25

# Levels returned by moon_level(), darkest first.
LEVEL_DARK = 'dark'
LEVEL_PARTIAL = 'partial'
LEVEL_MODERATE = 'moderate'
LEVEL_MOONLIT = 'moonlit'

# Object types of the SkyTonight dataset (OpenNGC wording), lower-cased.
_NARROWBAND_TYPES = frozenset(
    {
        'emission nebula',
        'hii ionized region',
        'planetary nebula',
        'supernova remnant',
        'wolf-rayet nebula',
    }
)
_BROADBAND_TYPES = frozenset(
    {
        'galaxy',
        'galaxy pair',
        'galaxy duo',
        'galaxy triplet',
        'galaxy group',
        'group of galaxies',
        'galaxy cluster',
        'open cluster',
        'globular cluster',
        'association of stars',
        'reflection nebula',
        'dark nebula',
        'molecular cloud',
        'star',
        'double star',
        'variable star',
        'supernova',
        'nova',
        'cataclysmic variable',
        'tidal disruption event',
        'comet',
    }
)
# Catalogues whose objects are of one kind by definition, used only when the object type
# alone does not decide ("Nebula", "Star cluster + Nebula", unknown type).
_NARROWBAND_CATALOGUES = frozenset({'Sharpless', 'AbellPNe'})  # HII regions, planetary nebulae
_BROADBAND_CATALOGUES = frozenset({'Barnard', 'vdB'})  # dark nebulae, reflection nebulae

# Equipment filter_type -> family. "Narrowband" also covers the dual-band filters typed
# that way before the "Dual-band" type existed.
FAMILY_NARROWBAND = 'narrowband'
FAMILY_DUAL_BAND = 'dual_band'
FAMILY_LIGHT_POLLUTION = 'light_pollution'
FAMILY_BROADBAND = 'broadband'
_FILTER_FAMILIES = {
    'narrowband': FAMILY_NARROWBAND,
    'h-alpha': FAMILY_NARROWBAND,
    'oiii': FAMILY_NARROWBAND,
    'sii': FAMILY_NARROWBAND,
    'dual-band': FAMILY_DUAL_BAND,
    'uhc': FAMILY_LIGHT_POLLUTION,
    'light pollution reduction': FAMILY_LIGHT_POLLUTION,
    'lrgb': FAMILY_BROADBAND,
    'luminance': FAMILY_BROADBAND,
    'rgb': FAMILY_BROADBAND,
    'broadband': FAMILY_BROADBAND,
}
_LINE_FAMILIES = (FAMILY_NARROWBAND, FAMILY_DUAL_BAND)


def shooting_mode(object_type: Any, source_catalogues: Any = None) -> str | None:
    """``'narrowband'``, ``'broadband'`` or ``None`` (undetermined) for one target."""
    kind = str(object_type or '').strip().lower()
    if kind in _NARROWBAND_TYPES:
        return NARROWBAND
    if kind in _BROADBAND_TYPES:
        return BROADBAND
    catalogues: set[str] = set()
    if isinstance(source_catalogues, (list, tuple, set)):
        catalogues = {str(name) for name in source_catalogues}
    if catalogues & _NARROWBAND_CATALOGUES:
        return NARROWBAND
    if catalogues & _BROADBAND_CATALOGUES:
        return BROADBAND
    return None


def filter_family(filter_type: Any) -> str | None:
    """The family of an equipment filter type, or ``None`` (solar, other, unknown)."""
    return _FILTER_FAMILIES.get(str(filter_type or '').strip().lower())


def moon_level(
    illumination_percent: float | None,
    moonless_hours: float | None = None,
    astro_night_hours: float | None = None,
) -> str | None:
    """Tonight's Moon in four levels, ``None`` without an illumination.

    - ``dark``: a thin Moon, or one that stays below the horizon all astronomical night;
    - ``partial``: a brighter Moon, but a Moon-free stretch of at least
      ``MIN_MOONLESS_WINDOW_HOURS``;
    - ``moderate``: up most of the night, below ``MOONLIT_ILLUMINATION_PERCENT``;
    - ``moonlit``: up most of the night, at or above it.
    """
    if illumination_percent is None:
        return None
    if illumination_percent < MOONLESS_ILLUMINATION_PERCENT:
        return LEVEL_DARK
    if moonless_hours is not None:
        # Without the night's length (a planner cache written before it was recorded), a whole
        # Moon-free night cannot be told apart from a stretch of it: the window still counts.
        if astro_night_hours and moonless_hours >= astro_night_hours - _FULL_NIGHT_TOLERANCE_HOURS:
            return LEVEL_DARK
        if moonless_hours >= MIN_MOONLESS_WINDOW_HOURS:
            return LEVEL_PARTIAL
    if illumination_percent >= MOONLIT_ILLUMINATION_PERCENT:
        return LEVEL_MOONLIT
    return LEVEL_MODERATE


def suits_tonight(mode: str | None, level: str | None, moon_separation_deg: Any = None) -> bool:
    """Whether a target suits tonight's Moon, for the "suits tonight's Moon" quick filter.

    Dark and partial nights suit every target (the broadband ones in the Moon-free hours).
    Under a moderate Moon, emission targets and broadband targets far enough from the
    Moon; under a moonlit sky, emission targets only. An undetermined target only passes
    on a dark or partial night.
    """
    if level in (None, LEVEL_DARK, LEVEL_PARTIAL):
        return True
    if mode == NARROWBAND:
        return True
    if level == LEVEL_MODERATE and mode == BROADBAND:
        try:
            return float(moon_separation_deg) >= MODERATE_MOON_MIN_SEPARATION_DEG
        except TypeError, ValueError:
            return False
    return False


def is_mono_camera(sensor_type: Any) -> bool | None:
    """True for a mono sensor, False for a colour one, None when unknown."""
    text = str(sensor_type or '').lower()
    if 'mono' in text:
        return True
    if 'color' in text or 'colour' in text:
        return False
    return None


def equipment_advice(filters: list[dict[str, Any]], sensor_type: Any) -> dict[str, Any]:
    """What the user's equipment changes to a moonlit night's advice.

    ``filters`` are the combination's filters (``name``, ``filter_type``). Returns
    ``{'kind': ..., 'filter_name': ...}`` where ``kind`` is:

    - ``mono_line``: a mono camera with a narrowband filter: H-alpha copes best with
      moonlight, OIII worst (moonlight is scattered sunlight, strongest in the blue);
    - ``line``: a colour camera (or unknown) with a narrowband or dual-band filter;
    - ``no_line``: no narrowband or dual-band filter in the combination.
    """
    line_filters = [item for item in filters if filter_family(item.get('filter_type')) in _LINE_FAMILIES]
    if not line_filters:
        return {'kind': 'no_line', 'filter_name': None}
    preferred = next(
        (item for item in line_filters if str(item.get('filter_type') or '').lower() == 'h-alpha'), line_filters[0]
    )
    kind = 'mono_line' if is_mono_camera(sensor_type) else 'line'
    return {'kind': kind, 'filter_name': str(preferred.get('name') or '') or None}


def build_moon_advice(
    illumination_percent: float | None,
    moonless_hours: float | None,
    astro_night_hours: float | None,
    next_dark_date: str | None,
    equipment: dict[str, Any] | None,
) -> dict[str, Any]:
    """The advice payload for tonight; the sentence itself is built by the browser from i18n keys."""
    level = moon_level(illumination_percent, moonless_hours, astro_night_hours)
    show_equipment = level in (LEVEL_MODERATE, LEVEL_MOONLIT) and equipment is not None
    return {
        'available': level is not None,
        'level': level,
        'illumination_percent': round(illumination_percent, 1) if illumination_percent is not None else None,
        'moonless_hours': round(moonless_hours, 1) if moonless_hours is not None else None,
        'astro_night_hours': round(astro_night_hours, 1) if astro_night_hours is not None else None,
        'next_dark_date': next_dark_date if level in (LEVEL_MODERATE, LEVEL_MOONLIT) else None,
        'equipment': equipment if show_equipment else None,
        'thresholds': {
            'moonless_illumination_percent': MOONLESS_ILLUMINATION_PERCENT,
            'moonlit_illumination_percent': MOONLIT_ILLUMINATION_PERCENT,
            'min_moonless_window_hours': MIN_MOONLESS_WINDOW_HOURS,
            'moderate_moon_min_separation_deg': MODERATE_MOON_MIN_SEPARATION_DEG,
        },
    }
