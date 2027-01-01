"""Tests for the framing simulator's target resolution and image cache (observation/sky_framing.py)."""

import math
import os
import sys
import types
from dataclasses import replace
from unittest.mock import MagicMock, patch

import pytest
import requests as _req_module

if 'psutil' not in sys.modules:
    sys.modules['psutil'] = types.ModuleType('psutil')

from equipment import equipment_profiles
from observation import object_info as oi
from observation import sky_framing
from skytonight.skytonight_models import SkyTonightCoordinates, SkyTonightTarget
from utils.file_cache import WritePruner

JPEG = b'\xff\xd8\xff\xe0 jpeg'


def _target(target_id, ra_hours, dec_degrees, category='deep_sky', object_type='Galaxy', name=None, size=None):
    return SkyTonightTarget(
        target_id=target_id,
        category=category,
        object_type=object_type,
        preferred_name=name or target_id,
        catalogue_names={'OpenNGC': name or target_id},
        coordinates=SkyTonightCoordinates(ra_hours=ra_hours, dec_degrees=dec_degrees),
        size_arcmin=size,
    )


def _patch_dataset(monkeypatch, targets):
    monkeypatch.setattr(
        sky_framing.skytonight_targets,
        'load_targets_dataset',
        lambda *_a, **_k: {'targets': targets},
    )


@pytest.fixture(autouse=True)
def _reset_hips2fits_backoff(monkeypatch):
    """Keep one test's simulated CDS failure from backing off the next one.

    The backoff is a module-level dict mirrored to a file shared by every worker; both
    are isolated here, as in test_object_info.
    """
    oi._backoff_until.clear()
    monkeypatch.setattr(oi, '_load_backoff_state', lambda: {})
    monkeypatch.setattr(oi, '_save_backoff_state', lambda: None)
    yield
    oi._backoff_until.clear()


# ---------------------------------------------------------------------------
# resolve_target
# ---------------------------------------------------------------------------


def test_resolve_target_from_dataset_returns_degrees_size_and_image_key(monkeypatch):
    """A dataset target resolves to degrees, its apparent size and the image key."""
    _patch_dataset(monkeypatch, [_target('NGC0224', 0.712314, 41.26875, name='M 31', size=177.8)])

    result = sky_framing.resolve_target('M31')

    assert result['supported'] is True
    assert result['target_id'] == 'NGC0224'
    assert result['name'] == 'M 31'
    assert result['ra_deg'] == pytest.approx(10.68471)
    assert result['dec_deg'] == pytest.approx(41.26875)
    assert result['size_arcmin'] == pytest.approx(177.8)
    assert result['image_key'] == '10.684710_41.268750'


def test_resolve_target_returns_the_outline_of_an_elongated_object(monkeypatch):
    """The minor axis and position angle come along with the size, for the ellipse."""
    target = replace(
        _target('NGC3031', 9.92588, 69.0653, name='M 81', size=21.63), size_minor_arcmin=11.25, position_angle_deg=157.0
    )
    _patch_dataset(monkeypatch, [target])

    result = sky_framing.resolve_target('M 81')

    assert (result['size_minor_arcmin'], result['position_angle_deg']) == (11.25, 157.0)


def test_resolve_target_drops_the_outline_without_a_size(monkeypatch):
    """An outline without a major axis is meaningless and is not returned."""
    target = replace(_target('NGC1', 1.0, 10.0, size=None), size_minor_arcmin=3.0, position_angle_deg=10.0)
    _patch_dataset(monkeypatch, [target])

    result = sky_framing.resolve_target('NGC1')

    assert (result['size_minor_arcmin'], result['position_angle_deg']) == (None, None)


def test_resolve_target_matches_exact_target_id(monkeypatch):
    """The dataset target id is accepted as an identifier."""
    _patch_dataset(monkeypatch, [_target('NGC7000', 20.98, 44.33, name='North America Nebula')])

    assert sky_framing.resolve_target('NGC7000')['name'] == 'North America Nebula'


@pytest.mark.parametrize('size', [None, 0.0, -3.0])
def test_resolve_target_reports_unknown_size_as_none(monkeypatch, size):
    """A missing or non-positive catalogue size is reported as unknown, never as zero."""
    _patch_dataset(monkeypatch, [_target('NGC1', 1.0, 10.0, size=size)])

    assert sky_framing.resolve_target('NGC1')['size_arcmin'] is None


@pytest.mark.parametrize('category', ['bodies', 'comets'])
def test_resolve_target_rejects_moving_dataset_targets(monkeypatch, category):
    """A planet or a comet has no fixed background: it is reported as a moving target."""
    _patch_dataset(monkeypatch, [_target('mover', 5.0, 20.0, category=category, name='Mover')])

    result = sky_framing.resolve_target('Mover')

    assert result == {'supported': False, 'reason': 'moving_target', 'name': 'Mover'}


def test_resolve_target_without_coordinates_is_not_found(monkeypatch):
    """A dataset target that carries no coordinates cannot be framed."""
    target = _target('NGC2', 1.0, 10.0, name='No coords')
    target = SkyTonightTarget(
        target_id=target.target_id,
        category=target.category,
        object_type=target.object_type,
        preferred_name=target.preferred_name,
        catalogue_names=target.catalogue_names,
        coordinates=None,
    )
    _patch_dataset(monkeypatch, [target])

    result = sky_framing.resolve_target('No coords')

    assert result['supported'] is False and result['reason'] == 'not_found'


def test_resolve_target_falls_back_to_simbad_without_size(monkeypatch):
    """An object outside the dataset is resolved through SIMBAD, with an unknown size."""
    _patch_dataset(monkeypatch, [])
    monkeypatch.setattr(
        sky_framing.object_info,
        '_resolve_via_simbad',
        lambda *_a, **_k: {'id': 'Vega', 'name': 'Vega', 'type': 'Star', 'ra': 279.2347, 'dec': 38.7837},
    )

    result = sky_framing.resolve_target('Vega')

    assert result['supported'] is True
    assert result['ra_deg'] == pytest.approx(279.2347)
    assert result['size_arcmin'] is None
    assert result['image_key'] == '279.234700_38.783700'


def test_resolve_target_simbad_moving_object_is_rejected(monkeypatch):
    """A SIMBAD hit typed as a solar-system object is reported as a moving target."""
    _patch_dataset(monkeypatch, [])
    monkeypatch.setattr(
        sky_framing.object_info,
        '_resolve_via_simbad',
        lambda *_a, **_k: {'name': 'Ceres', 'type': 'Minor Planet', 'ra': 10.0, 'dec': 5.0},
    )

    result = sky_framing.resolve_target('Ceres')

    assert result == {'supported': False, 'reason': 'moving_target', 'name': 'Ceres'}


@pytest.mark.parametrize(
    'resolved',
    [
        None,
        {'name': 'X', 'ra': None, 'dec': 5.0},
        {'name': 'X', 'ra': 'abc', 'dec': 5.0},
        {'name': 'X', 'ra': 10.0, 'dec': 95.0},
    ],
)
def test_resolve_target_unusable_simbad_answer_is_not_found(monkeypatch, resolved):
    """No answer, missing, unparsable or out-of-range coordinates all end as not found."""
    _patch_dataset(monkeypatch, [])
    monkeypatch.setattr(sky_framing.object_info, '_resolve_via_simbad', lambda *_a, **_k: resolved)

    result = sky_framing.resolve_target('X')

    assert result == {'supported': False, 'reason': 'not_found', 'name': 'X'}


# ---------------------------------------------------------------------------
# image filename
# ---------------------------------------------------------------------------


def test_image_filename_round_trips():
    """A generated filename parses back to its coordinates and field of view."""
    filename = sky_framing.image_filename(10.684708, 41.26875, 4.0)

    assert filename == '10.684708_41.268750_4.00.jpg'
    assert sky_framing.parse_image_filename(filename) == (10.684708, 41.26875, 4.0)


def test_parse_image_filename_accepts_every_ladder_step():
    """Every allowed field of view survives the filename round trip."""
    for fov in sky_framing.FOV_LADDER_DEG:
        parsed = sky_framing.parse_image_filename(sky_framing.image_filename(0.0, -45.5, fov))
        assert parsed == (0.0, -45.5, fov)


def test_the_widest_background_holds_a_very_wide_lens():
    """A full-frame sensor behind a 14 mm lens fits in the widest background, whatever its rotation."""
    diagonal = equipment_profiles.angular_field_deg(math.hypot(36.0, 24.0), 14.0)
    assert sky_framing.FOV_LADDER_DEG[-1] > diagonal
    assert list(sky_framing.FOV_LADDER_DEG) == sorted(sky_framing.FOV_LADDER_DEG)


@pytest.mark.parametrize(
    'filename',
    [
        'not-a-filename.jpg',
        '../../etc/passwd',
        '10.684708_41.268750.jpg',  # object-image shape, no field of view
        '10.684708_41.268750_4.00.png',
        '10.684708_41.268750_4.0.jpg',  # one decimal only
        '10.684708_41.268750_4.01.jpg',  # not a ladder step
        '10.684708_41.268750_90.00.jpg',  # between two steps of the ladder
        '10.684708_41.268750_150.00.jpg',  # beyond the ladder
        '400.000000_41.268750_4.00.jpg',
        '10.684708_95.000000_4.00.jpg',
    ],
)
def test_parse_image_filename_rejects_invalid_names(filename):
    """Malformed names, out-of-range coordinates and free fields of view are refused."""
    assert sky_framing.parse_image_filename(filename) is None


def test_parse_image_filename_wraps_exact_360_boundary():
    """A right ascension rounded up to the literal 360.000000 wraps to 0."""
    assert sky_framing.parse_image_filename('360.000000_5.000000_1.00.jpg') == (0.0, 5.0, 1.0)


# ---------------------------------------------------------------------------
# ensure_cached_image
# ---------------------------------------------------------------------------


def test_ensure_cached_image_fetches_once_with_requested_field(monkeypatch, tmp_path):
    """A missing image is downloaded at the requested field and size, then written to the cache."""
    monkeypatch.setattr(sky_framing, 'FRAMING_IMAGE_CACHE_DIR', str(tmp_path))
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.content = JPEG

    with patch('observation.object_info.requests.get', return_value=mock_resp) as mock_get:
        result = sky_framing.ensure_cached_image(10.684708, 41.26875, 4.0)

    expected_path = os.path.join(str(tmp_path), '10.684708_41.268750_4.00.jpg')
    assert result == expected_path
    mock_get.assert_called_once()
    url = mock_get.call_args.args[0]
    assert 'fov=4.000' in url
    assert f'width={sky_framing.IMAGE_SIZE_PX}' in url and f'height={sky_framing.IMAGE_SIZE_PX}' in url
    assert 'projection=TAN' in url
    assert mock_get.call_args.kwargs['timeout'] == (oi.CONNECT_TIMEOUT, 30)
    with open(expected_path, 'rb') as f:
        assert f.read() == JPEG


def test_ensure_cached_image_serves_from_disk_without_network(monkeypatch, tmp_path):
    """An image already in the cache is returned without calling CDS."""
    monkeypatch.setattr(sky_framing, 'FRAMING_IMAGE_CACHE_DIR', str(tmp_path))
    cached = tmp_path / '10.684708_41.268750_4.00.jpg'
    cached.write_bytes(b'already-cached')

    with patch('observation.object_info.requests.get') as mock_get:
        result = sky_framing.ensure_cached_image(10.684708, 41.26875, 4.0)

    assert result == str(cached)
    mock_get.assert_not_called()


def test_ensure_cached_image_returns_none_on_upstream_failure(monkeypatch, tmp_path):
    """A CDS failure yields None and leaves no partial file behind."""
    monkeypatch.setattr(sky_framing, 'FRAMING_IMAGE_CACHE_DIR', str(tmp_path))

    with patch('observation.object_info.requests.get', side_effect=_req_module.RequestException('timeout')):
        result = sky_framing.ensure_cached_image(10.684708, 41.26875, 4.0)

    assert result is None
    assert os.listdir(str(tmp_path)) == []


def test_ensure_cached_image_respects_shared_hips2fits_backoff(monkeypatch, tmp_path):
    """After CDS and every HiPS mirror failed once, the next image makes no request at all."""
    monkeypatch.setattr(sky_framing, 'FRAMING_IMAGE_CACHE_DIR', str(tmp_path))

    with patch('observation.object_info.requests.get', side_effect=_req_module.RequestException('down')) as mock_get:
        assert sky_framing.ensure_cached_image(10.0, 20.0, 1.0) is None
        calls_after_first_image = mock_get.call_count
        assert sky_framing.ensure_cached_image(30.0, 40.0, 2.0) is None

    assert calls_after_first_image > 0
    assert mock_get.call_count == calls_after_first_image


def test_ensure_cached_image_falls_back_to_hips_mirror(monkeypatch, tmp_path):
    """When hips2fits fails, the background is rendered from a mirror at the requested field and size."""
    monkeypatch.setattr(sky_framing, 'FRAMING_IMAGE_CACHE_DIR', str(tmp_path))
    rendered = []

    def fake_render(base_url, ra, dec, fov, size, timeout=None):
        rendered.append((base_url, ra, dec, fov, size))
        return b'mirror-jpeg'

    with patch('observation.object_info.requests.get', side_effect=_req_module.RequestException('down')):
        with patch('observation.hips_cutout.render_cutout', side_effect=fake_render):
            result = sky_framing.ensure_cached_image(10.684708, 41.26875, 4.0)

    assert result == os.path.join(str(tmp_path), '10.684708_41.268750_4.00.jpg')
    assert rendered == [(oi.DSS2_HIPS_MIRRORS[0][1], 10.684708, 41.26875, 4.0, sky_framing.IMAGE_SIZE_PX)]
    with open(result, 'rb') as f:
        assert f.read() == b'mirror-jpeg'


# ---------------------------------------------------------------------------
# prune_cache
# ---------------------------------------------------------------------------


def test_prune_cache_trims_the_framing_directory(monkeypatch, tmp_path):
    """prune_cache applies the shared size cap to the framing image directory."""
    monkeypatch.setattr(sky_framing, 'FRAMING_IMAGE_CACHE_DIR', str(tmp_path))
    for index in range(3):
        path = tmp_path / f'{index}.jpg'
        path.write_bytes(b'x' * 100)
        os.utime(path, (1000 + index, 1000 + index))

    assert sky_framing.prune_cache(max_bytes=250) == 1
    assert sorted(os.listdir(str(tmp_path))) == ['1.jpg', '2.jpg']


def test_cache_is_pruned_every_few_writes(monkeypatch, tmp_path):
    """The size check runs once every few downloads, not on each one."""
    monkeypatch.setattr(sky_framing, 'FRAMING_IMAGE_CACHE_DIR', str(tmp_path))
    calls = []
    monkeypatch.setattr(sky_framing, '_pruner', WritePruner(lambda: calls.append(1), 2))
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.content = JPEG

    with patch('observation.object_info.requests.get', return_value=mock_resp):
        sky_framing.ensure_cached_image(1.0, 1.0, 1.0)
        assert calls == []
        sky_framing.ensure_cached_image(2.0, 2.0, 1.0)

    assert calls == [1]
