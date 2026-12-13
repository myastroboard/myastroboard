"""Tests for the planetary imaging calculator (equipment/planetary_imaging.py).

Expected values are worked out by hand from the formulas in the module docstring.
"""

import math
import sys
import types

import pytest

if 'psutil' not in sys.modules:
    sys.modules['psutil'] = types.ModuleType('psutil')

from equipment import planetary_imaging as pi

# A 200 mm f/10 telescope with a 2.9 um, 1936 x 1096 camera (5.61 x 3.18 mm sensor).
_TELESCOPE = {'id': 'tel', 'aperture_mm': 200, 'focal_length_mm': 2000, 'effective_focal_length': 2000}
_CAMERA = {
    'id': 'cam',
    'pixel_size_um': 2.9,
    'resolution_width_px': 1936,
    'resolution_height_px': 1096,
    'sensor_width_mm': 5.61,
    'sensor_height_mm': 3.18,
}
_COMBINATION = {'id': 'combo', 'telescope_id': 'tel', 'camera_id': 'cam'}


def test_image_scale_is_206_pixel_over_focal_length():
    """2.9 um at 2000 mm covers 206.265 * 2.9 / 2000 = 0.299 arcsec per pixel."""
    assert pi.image_scale_arcsec_per_px(2.9, 2000) == pytest.approx(0.29908, abs=1e-5)


def test_rayleigh_limit_of_a_200_mm_aperture_at_550_nm():
    """1.22 * 550 nm / 200 mm = 3.355e-6 rad = 0.692 arcsec."""
    assert pi.rayleigh_limit_arcsec(200) == pytest.approx(0.6920, abs=1e-4)


def test_rayleigh_limit_scales_with_wavelength():
    """The limit is proportional to the wavelength."""
    assert pi.rayleigh_limit_arcsec(200, 400) == pytest.approx(pi.rayleigh_limit_arcsec(200) * 400 / 550)


def test_nyquist_focal_ratio_is_twice_pixel_over_wavelength():
    """A 2.9 um pixel samples the cutoff at f/10.5 at 550 nm and f/14.5 at 400 nm."""
    assert pi.nyquist_focal_ratio(2.9, 550) == pytest.approx(10.545, abs=1e-3)
    assert pi.nyquist_focal_ratio(2.9, 400) == pytest.approx(14.5)


def test_rotation_limit_of_jupiter_with_a_200_mm_aperture():
    """A 40 arcsec disc turning in 9.925 h moves its centre at 2 pi 20 / 35730 s: 0.692" takes 197 s."""
    limit = pi.rotation_limit_seconds(40.0, 9.925, pi.rayleigh_limit_arcsec(200))
    assert limit == pytest.approx(196.7, abs=0.2)


def test_rotation_limit_grows_with_the_sub_earth_latitude():
    """Seen from 60 degrees above the equator the centre moves half as fast, so the limit doubles."""
    equator = pi.rotation_limit_seconds(40.0, 9.925, 0.69)
    tilted = pi.rotation_limit_seconds(40.0, 9.925, 0.69, sub_earth_lat_deg=60.0)
    assert tilted == pytest.approx(2 * equator)


def test_rotation_limit_is_infinite_without_motion():
    """A pole-on view has no motion at the disc centre."""
    assert pi.rotation_limit_seconds(40.0, 9.925, 0.69, sub_earth_lat_deg=90.0) > 1e12
    assert pi.rotation_limit_seconds(0.0, 9.925, 0.69) == math.inf


def test_suggested_roi_adds_the_margin_and_rounds_to_16():
    """100 px plus 50 % is 150 px, rounded up to 160."""
    assert pi.suggested_roi_px(100, 1936, 1096) == 160


def test_suggested_roi_is_capped_by_the_sensor_short_side():
    """The capture area never exceeds what the sensor delivers."""
    assert pi.suggested_roi_px(1000, 1936, 1096) == 1096
    assert pi.suggested_roi_px(1000, None, None) == 1504


def test_resolve_optics_applies_the_extra_barlow():
    """The Barlow multiplies the telescope's effective focal length, never its aperture."""
    optics = pi.resolve_optics(_COMBINATION, _TELESCOPE, _CAMERA, 2.0)
    assert optics is not None
    assert optics['focal_length_mm'] == 4000
    assert optics['aperture_mm'] == 200
    assert optics['pixel_size_um'] == 2.9
    assert (optics['width_px'], optics['height_px']) == (1936, 1096)


def test_resolve_optics_uses_the_lens_of_a_camera_only_combination():
    """Without a telescope, the aperture is the lens focal length over its focal ratio."""
    combination = {'id': 'lens', 'lens_focal_length_mm': 135, 'lens_focal_ratio': 2.0}
    optics = pi.resolve_optics(combination, None, _CAMERA, 1.0)
    assert optics is not None
    assert optics['focal_length_mm'] == 135
    assert optics['aperture_mm'] == 67.5


@pytest.mark.parametrize(
    'telescope, camera',
    [
        (_TELESCOPE, None),
        (_TELESCOPE, {**_CAMERA, 'pixel_size_um': None}),
        ({**_TELESCOPE, 'aperture_mm': 0}, _CAMERA),
        ({'id': 'tel', 'aperture_mm': 200, 'focal_length_mm': 'abc'}, _CAMERA),
    ],
)
def test_resolve_optics_refuses_incomplete_equipment(telescope, camera):
    """A missing camera, pixel size, aperture or focal length gives no optics."""
    assert pi.resolve_optics(_COMBINATION, telescope, camera, 1.0) is None


def test_resolve_optics_leaves_unknown_sensor_size_empty():
    """A camera without resolution or sensor size still resolves, with those fields empty."""
    camera = {'pixel_size_um': 3.75}
    optics = pi.resolve_optics(_COMBINATION, _TELESCOPE, camera, 1.0)
    assert optics is not None
    assert optics['width_px'] is None
    assert optics['sensor_width_mm'] is None


def _plan(barlow: float = 1.0, planets: list | None = None, moon: float | None = 1860.0) -> dict:
    optics = pi.resolve_optics(_COMBINATION, _TELESCOPE, _CAMERA, barlow)
    assert optics is not None
    if planets is None:
        planets = [
            {'id': 'jupiter', 'diameter_arcsec': 40.0, 'visible': True, 'rotation_period_h': 9.925},
            {'id': 'saturn', 'diameter_arcsec': 18.0, 'visible': False, 'rotation_period_h': 10.656},
            {'id': 'venus', 'diameter_arcsec': 12.0, 'visible': True, 'rotation_period_h': -5832.4},
        ]
    return pi.build_imaging_plan(optics, planets, moon)


def test_imaging_plan_sampling_summary():
    """The plan states the scale, the resolution and the Barlow that reaches full sampling."""
    plan = _plan()
    assert plan['focal_ratio'] == 10.0
    assert plan['image_scale_arcsec_per_px'] == pytest.approx(0.299, abs=1e-3)
    assert plan['resolution_arcsec'] == pytest.approx(0.69, abs=0.01)
    assert plan['sampling'] == [
        {'wavelength_nm': 550.0, 'focal_ratio': 10.5, 'barlow': 1.05},
        {'wavelength_nm': 400.0, 'focal_ratio': 14.5, 'barlow': 1.45},
    ]


def test_imaging_plan_planet_rows():
    """Each planet gets its disc in pixels, its rotation limit and a capture area."""
    rows = {row['id']: row for row in _plan()['planets']}
    jupiter = rows['jupiter']
    assert jupiter['disc_px'] == pytest.approx(40.0 / 0.29908, abs=0.1)
    assert jupiter['rotation_limit_s'] == pytest.approx(197, abs=1)
    assert jupiter['roi_px'] == 208  # 133.7 px * 1.5 = 200.6, rounded up to 208
    assert jupiter['visible'] is True


def test_imaging_plan_counts_saturn_rings_in_the_extent():
    """Saturn's capture area holds the A ring, 2.27 times the globe."""
    saturn = next(row for row in _plan()['planets'] if row['id'] == 'saturn')
    assert saturn['extent_px'] == pytest.approx(saturn['disc_px'] * 136775 / 60268, abs=0.1)


def test_imaging_plan_slow_rotators_are_not_limited():
    """Venus's 243-day rotation never limits a video: no limit is given."""
    venus = next(row for row in _plan()['planets'] if row['id'] == 'venus')
    assert venus['rotation_limit_s'] is None


def test_imaging_plan_skips_planets_without_a_diameter():
    """A row with no diameter is left out rather than divided by zero."""
    plan = _plan(planets=[{'id': 'mars', 'diameter_arcsec': None}])
    assert plan['planets'] == []


def test_imaging_plan_moon_mosaic():
    """A 31' Moon in a 9.6' x 5.5' field needs a 4 x 7 mosaic with the framing overlap."""
    moon = _plan()['moon']
    assert moon['diameter_arcmin'] == 31.0
    assert moon['fov_h_arcmin'] == pytest.approx(9.6, abs=0.1)
    assert moon['fov_v_arcmin'] == pytest.approx(5.5, abs=0.1)
    assert moon['disc_px'] == round(1860.0 / pi.image_scale_arcsec_per_px(2.9, 2000))
    # Steps of 85 % of the field: (31 - 9.64) / 8.20 -> 3 + 1 columns, (31 - 5.47) / 4.65 -> 6 + 1 rows.
    assert (moon['columns'], moon['rows']) == (4, 7)


def test_imaging_plan_moon_fits_one_frame_at_short_focal_length():
    """A short lens frames the whole Moon in one panel."""
    optics = pi.resolve_optics({'lens_focal_length_mm': 135, 'lens_focal_ratio': 2.0}, None, _CAMERA, 1.0)
    assert optics is not None
    moon = pi.build_imaging_plan(optics, [], 1860.0)['moon']
    assert (moon['columns'], moon['rows']) == (1, 1)


def test_imaging_plan_without_moon_or_sensor_size():
    """No Moon diameter, or no sensor size, gives no mosaic."""
    assert _plan(moon=None)['moon'] is None
    optics = pi.resolve_optics(_COMBINATION, _TELESCOPE, {'pixel_size_um': 2.9}, 1.0)
    assert optics is not None
    assert pi.build_imaging_plan(optics, [], 1860.0)['moon'] is None
