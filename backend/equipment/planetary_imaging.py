"""Planetary imaging with one equipment combination: sampling, disc size, rotation limit, Moon mosaic.

Every number follows from the optics and from tonight's ephemeris, with textbook formulas:

- image scale: 206.265 * pixel (um) / focal length (mm) arcsec per pixel;
- resolution limit: the Rayleigh criterion 1.22 lambda / D at 550 nm, the middle of the visible band;
- full sampling (Nyquist): an incoherent optical system passes no spatial frequency above D / lambda
  cycles per radian, so a pixel must cover at most lambda / (2 D): the focal ratio is then
  f/D = 2 p / lambda (Goodman, *Introduction to Fourier Optics*, ch. 6). It is given at 550 nm and
  at 400 nm, the blue end where the cutoff is highest;
- rotation limit: a feature at the centre of the disc moves across the sky at 2 pi R cos(B) / P
  (R apparent radius, B latitude of the sub-Earth point, P rotation period from the IAU rotation
  rate). The limit is the time it takes to move by the resolution limit: past it, a single video
  blurs the detail it could resolve. Derotation software (WinJUPOS) lifts the limit;
- capture area (ROI): the object's extent with a margin, a suggestion rather than a measurement;
- Moon mosaic: the Moon's topocentric diameter against the field of view, with the overlap the
  framing simulator uses (``equipment.framing.estimate_mosaic_grid``).
"""

import math
from typing import Any

from equipment import equipment_profiles
from equipment.framing import estimate_mosaic_grid

ARCSEC_PER_RADIAN = 206264.806
RESOLUTION_WAVELENGTH_NM = 550.0
SAMPLING_WAVELENGTHS_NM = (550.0, 400.0)
# Saturn's A ring outer edge (Cassini, NASA Saturn fact sheet): 136,775 km, 2.27 equatorial radii.
SATURN_RING_OUTER_RADIUS_KM = 136775.0
SATURN_EQUATORIAL_RADIUS_KM = 60268.0
# Margin around the object for the suggested capture area: seeing wobble and drift during a video.
ROI_MARGIN = 0.5
# Camera ROIs are usually set in steps of 8 or 16 pixels; 16 suits both.
ROI_STEP_PX = 16
# A rotation limit beyond this is shown as "not limiting".
ROTATION_LIMIT_CAP_S = 3600.0


def image_scale_arcsec_per_px(pixel_size_um: float, focal_length_mm: float) -> float:
    """Sky angle covered by one pixel."""
    return ARCSEC_PER_RADIAN * pixel_size_um * 1e-3 / focal_length_mm


def rayleigh_limit_arcsec(aperture_mm: float, wavelength_nm: float = RESOLUTION_WAVELENGTH_NM) -> float:
    """Rayleigh resolution limit 1.22 lambda / D of a circular aperture."""
    return 1.22 * wavelength_nm * 1e-6 / aperture_mm * ARCSEC_PER_RADIAN


def nyquist_focal_ratio(pixel_size_um: float, wavelength_nm: float) -> float:
    """Focal ratio at which a pixel samples the optical cutoff frequency twice: f/D = 2 p / lambda."""
    return 2.0 * pixel_size_um * 1e3 / wavelength_nm


def rotation_limit_seconds(
    diameter_arcsec: float, rotation_period_hours: float, resolution_arcsec: float, sub_earth_lat_deg: float = 0.0
) -> float:
    """Time for a feature at the disc centre to move by ``resolution_arcsec`` as the planet turns."""
    radius = diameter_arcsec / 2.0
    speed = 2.0 * math.pi * radius * math.cos(math.radians(sub_earth_lat_deg)) / (rotation_period_hours * 3600.0)
    return resolution_arcsec / speed if speed > 0 else math.inf


def suggested_roi_px(extent_px: float, sensor_width_px: int | None, sensor_height_px: int | None) -> int:
    """Side of a square capture area holding the object with a margin, capped at the sensor's short side."""
    side = math.ceil(extent_px * (1.0 + ROI_MARGIN) / ROI_STEP_PX) * ROI_STEP_PX
    limits = [value for value in (sensor_width_px, sensor_height_px) if value]
    return min([side, *limits]) if limits else side


def resolve_optics(
    combination: dict[str, Any], telescope: dict[str, Any] | None, camera: dict[str, Any] | None, barlow: float
) -> dict[str, Any] | None:
    """Focal length, aperture and camera of a combination, with an extra Barlow; None when incomplete.

    The telescope's effective focal length already includes its own reducer or Barlow; ``barlow``
    multiplies it again (a Barlow added for planetary work). A camera-only combination uses its lens.
    """

    def positive(value: Any) -> float | None:
        try:
            number = float(value)
        except TypeError, ValueError, OverflowError:
            return None
        return number if number > 0 and math.isfinite(number) else None

    if not camera:
        return None
    pixel = positive(camera.get('pixel_size_um'))
    if telescope:
        focal = positive(telescope.get('effective_focal_length')) or positive(telescope.get('focal_length_mm'))
        aperture = positive(telescope.get('aperture_mm'))
    else:
        focal = positive(combination.get('lens_focal_length_mm'))
        ratio = positive(combination.get('lens_focal_ratio'))
        aperture = focal / ratio if focal and ratio else None
    if not (pixel and focal and aperture):
        return None
    width = positive(camera.get('resolution_width_px'))
    height = positive(camera.get('resolution_height_px'))
    sensor_w = positive(camera.get('sensor_width_mm'))
    sensor_h = positive(camera.get('sensor_height_mm'))
    return {
        'focal_length_mm': focal * barlow,
        'aperture_mm': aperture,
        'pixel_size_um': pixel,
        'width_px': int(width) if width else None,
        'height_px': int(height) if height else None,
        'sensor_width_mm': sensor_w,
        'sensor_height_mm': sensor_h,
    }


def _planet_row(planet: dict[str, Any], scale: float, resolution: float, optics: dict[str, Any]) -> dict[str, Any]:
    disc_px = planet['diameter_arcsec'] / scale
    extent_px = disc_px
    if planet['id'] == 'saturn':
        extent_px = disc_px * SATURN_RING_OUTER_RADIUS_KM / SATURN_EQUATORIAL_RADIUS_KM
    period = abs(planet.get('rotation_period_h') or 0.0)
    limit = (
        rotation_limit_seconds(planet['diameter_arcsec'], period, resolution, planet.get('sub_earth_lat_deg') or 0.0)
        if period
        else math.inf
    )
    return {
        'id': planet['id'],
        'visible': planet.get('visible', False),
        'diameter_arcsec': planet['diameter_arcsec'],
        'disc_px': round(disc_px, 1),
        'extent_px': round(extent_px, 1),
        'rotation_limit_s': round(limit) if limit < ROTATION_LIMIT_CAP_S else None,
        'roi_px': suggested_roi_px(extent_px, optics['width_px'], optics['height_px']),
    }


def build_imaging_plan(
    optics: dict[str, Any], planets: list[dict[str, Any]], moon_diameter_arcsec: float | None
) -> dict[str, Any]:
    """Sampling summary, one row per planet, and the Moon mosaic for one set of optics.

    ``planets`` are the rows of ``astroweather.planets_tonight`` (``id``, ``diameter_arcsec``,
    ``visible``, ``rotation_period_h``, ``sub_earth_lat_deg``).
    """

    scale = image_scale_arcsec_per_px(optics['pixel_size_um'], optics['focal_length_mm'])
    resolution = rayleigh_limit_arcsec(optics['aperture_mm'])
    focal_ratio = optics['focal_length_mm'] / optics['aperture_mm']
    sampling = [
        {
            'wavelength_nm': wavelength,
            'focal_ratio': round(nyquist_focal_ratio(optics['pixel_size_um'], wavelength), 1),
            'barlow': round(nyquist_focal_ratio(optics['pixel_size_um'], wavelength) / focal_ratio, 2),
        }
        for wavelength in SAMPLING_WAVELENGTHS_NM
    ]
    rows = []
    for planet in planets:
        if planet.get('diameter_arcsec'):
            rows.append(_planet_row(planet, scale, resolution, optics))

    moon: dict[str, Any] | None = None
    if moon_diameter_arcsec and optics['sensor_width_mm'] and optics['sensor_height_mm']:
        fov = equipment_profiles.calculate_fov(
            optics['focal_length_mm'], optics['sensor_width_mm'], optics['sensor_height_mm'], optics['pixel_size_um']
        )
        columns, rows_count = estimate_mosaic_grid(
            moon_diameter_arcsec / 60.0, fov.horizontal_fov_deg * 60.0, fov.vertical_fov_deg * 60.0
        )
        moon = {
            'diameter_arcmin': round(moon_diameter_arcsec / 60.0, 1),
            'disc_px': round(moon_diameter_arcsec / scale),
            'fov_h_arcmin': round(fov.horizontal_fov_deg * 60.0, 1),
            'fov_v_arcmin': round(fov.vertical_fov_deg * 60.0, 1),
            'columns': columns,
            'rows': rows_count,
        }
    return {
        'focal_length_mm': round(optics['focal_length_mm'], 1),
        'aperture_mm': round(optics['aperture_mm'], 1),
        'focal_ratio': round(focal_ratio, 1),
        'pixel_size_um': optics['pixel_size_um'],
        'image_scale_arcsec_per_px': round(scale, 3),
        'resolution_arcsec': round(resolution, 2),
        'sampling': sampling,
        'planets': rows,
        'moon': moon,
    }
