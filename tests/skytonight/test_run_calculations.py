"""Tests for skytonight_calculator.run_calculations() and load_calculation_results()."""

import os
from datetime import UTC, datetime
from unittest.mock import patch

from skytonight import skytonight_calculator as calc

load_calculation_results = calc.load_calculation_results
run_calculations = calc.run_calculations


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _fake_night():
    """Return a (start, end) pair one hour long, anchored in the past."""
    start = datetime(2026, 5, 28, 21, 0, 0, tzinfo=UTC)
    end = datetime(2026, 5, 28, 22, 0, 0, tzinfo=UTC)
    return start, end


_MINIMAL_CONFIG = {
    'location': {
        'name': 'Test',
        'latitude': 45.5,
        'longitude': -73.5,
        'elevation': 50.0,
        'timezone': 'UTC',
    },
    'skytonight': {'constraints': {}},
}


# ---------------------------------------------------------------------------
# run_calculations - no night window
# ---------------------------------------------------------------------------


def test_run_calculations_no_night_returns_night_found_false(monkeypatch, tmp_path):
    monkeypatch.setattr(calc, 'ensure_skytonight_directories', lambda: None)
    monkeypatch.setattr(calc, '_get_night_window', lambda lat, lon, tz: None)

    saved = {}

    def _capture_save(path, data):
        saved[os.path.basename(path)] = data

    monkeypatch.setattr(calc, 'save_json_file', _capture_save)

    result = run_calculations(_MINIMAL_CONFIG)

    assert result['night_found'] is False
    assert result['counts'] == {'deep_sky': 0, 'bodies': 0, 'comets': 0}


def test_run_calculations_no_night_writes_empty_category_files(monkeypatch):
    monkeypatch.setattr(calc, 'ensure_skytonight_directories', lambda: None)
    monkeypatch.setattr(calc, '_get_night_window', lambda lat, lon, tz: None)

    saved = {}

    def _capture_save(path, data):
        saved[os.path.basename(path)] = data

    monkeypatch.setattr(calc, 'save_json_file', _capture_save)

    run_calculations(_MINIMAL_CONFIG)

    # All four output files must be written
    assert 'calculation_results.json' in saved
    assert 'bodies_results.json' in saved
    assert 'comets_results.json' in saved
    assert 'dso_results.json' in saved

    assert saved['bodies_results.json']['bodies'] == []
    assert saved['comets_results.json']['comets'] == []
    assert saved['dso_results.json']['deep_sky'] == []

    meta = saved['calculation_results.json']['metadata']
    assert meta['night_start'] is None
    assert meta['night_end'] is None
    assert meta['night_hours'] == 0.0


def test_run_calculations_no_night_counts_all_zero(monkeypatch):
    monkeypatch.setattr(calc, 'ensure_skytonight_directories', lambda: None)
    monkeypatch.setattr(calc, '_get_night_window', lambda lat, lon, tz: None)
    monkeypatch.setattr(calc, 'save_json_file', lambda *a, **kw: None)

    result = run_calculations(_MINIMAL_CONFIG)
    for key in ('deep_sky', 'bodies', 'comets'):
        assert result['counts'][key] == 0


def test_run_calculations_with_explicit_location_skips_install_default_lookup(monkeypatch):
    """Callers (e.g. the scheduler running per-location) can pass a location
    dict directly - it must be used as-is instead of resolving the install
    default preset."""
    monkeypatch.setattr(calc, 'ensure_skytonight_directories', lambda: None)
    monkeypatch.setattr(calc, '_get_night_window', lambda lat, lon, tz: None)
    monkeypatch.setattr(calc, 'save_json_file', lambda *a, **kw: None)

    explicit_location = {
        'id': 'explicit-loc',
        'name': 'Explicit',
        'latitude': 10.0,
        'longitude': 20.0,
        'elevation': 0.0,
        'timezone': 'UTC',
    }

    result = run_calculations(_MINIMAL_CONFIG, location=explicit_location)

    assert result['night_found'] is False


# ---------------------------------------------------------------------------
# run_calculations - empty dataset with night window
# ---------------------------------------------------------------------------


class _FakeMoon:
    phase = 0.3
    ra_deg = 150.0
    dec_deg = -10.0


class _FakeTimes:
    """Minimal stand-in for an Astropy Time array used only for indexing."""

    isot = ['2026-04-01T20:00:00.000', '2026-04-01T20:15:00.000']

    def __init__(self):
        self._data = [
            datetime(2026, 5, 28, 21, 0, tzinfo=UTC),
            datetime(2026, 5, 28, 22, 0, tzinfo=UTC),
        ]

    def __len__(self):
        return len(self._data)

    def __getitem__(self, idx):
        return self._data[idx]

    def sidereal_time(self, *a, **kw):
        import types

        obj = types.SimpleNamespace()
        obj.hour = [0.0, 1.0]
        return obj

    def to_datetime(self, **kw):
        return self._data


def test_run_calculations_empty_dataset_returns_night_found_true(monkeypatch):
    monkeypatch.setattr(calc, 'ensure_skytonight_directories', lambda: None)
    monkeypatch.setattr(calc, '_get_night_window', lambda *a: _fake_night())
    monkeypatch.setattr(calc, '_get_astro_night_window', lambda *a: None)
    monkeypatch.setattr(calc, 'load_targets_dataset', lambda: {'targets': []})
    monkeypatch.setattr(calc, '_sample_times', lambda *a: _FakeTimes())
    monkeypatch.setattr(calc, '_MoonInfo', lambda times, location: _FakeMoon())
    monkeypatch.setattr(calc, '_clear_alttime_files', lambda *_a, **_k: None)
    monkeypatch.setattr(calc, 'save_json_file', lambda *a, **kw: None)

    result = run_calculations(_MINIMAL_CONFIG)

    assert result['night_found'] is True
    assert result['counts'] == {'deep_sky': 0, 'bodies': 0, 'comets': 0}


def test_run_calculations_empty_dataset_writes_final_files(monkeypatch):
    monkeypatch.setattr(calc, 'ensure_skytonight_directories', lambda: None)
    monkeypatch.setattr(calc, '_get_night_window', lambda *a: _fake_night())
    monkeypatch.setattr(calc, '_get_astro_night_window', lambda *a: None)
    monkeypatch.setattr(calc, 'load_targets_dataset', lambda: {'targets': []})
    monkeypatch.setattr(calc, '_sample_times', lambda *a: _FakeTimes())
    monkeypatch.setattr(calc, '_MoonInfo', lambda times, location: _FakeMoon())
    monkeypatch.setattr(calc, '_clear_alttime_files', lambda *_a, **_k: None)

    saved = {}

    def _capture(path, data):
        saved[os.path.basename(path)] = data

    monkeypatch.setattr(calc, 'save_json_file', _capture)

    run_calculations(_MINIMAL_CONFIG)

    # The final writes must mark in_progress=False
    assert saved['calculation_results.json']['metadata']['in_progress'] is False
    assert saved['bodies_results.json']['metadata']['in_progress'] is False
    assert saved['comets_results.json']['metadata']['in_progress'] is False
    assert saved['dso_results.json']['metadata']['in_progress'] is False


def test_run_calculations_comet_without_coordinates_is_skipped(monkeypatch):
    from skytonight.skytonight_models import SkyTonightTarget

    comet_no_coords = SkyTonightTarget(
        target_id='comet-nocoords',
        category='comets',
        object_type='Comet',
        preferred_name='TestComet',
        catalogue_names={'Comets': 'TestComet'},
        aliases=[],
        source_catalogues=['Comets'],
        translation_key='skytonight.type_comet',
        coordinates=None,
    )

    monkeypatch.setattr(calc, 'ensure_skytonight_directories', lambda: None)
    monkeypatch.setattr(calc, '_get_night_window', lambda *a: _fake_night())
    monkeypatch.setattr(calc, '_get_astro_night_window', lambda *a: None)
    monkeypatch.setattr(calc, 'load_targets_dataset', lambda: {'targets': [comet_no_coords]})
    monkeypatch.setattr(calc, '_sample_times', lambda *a: _FakeTimes())
    monkeypatch.setattr(calc, '_MoonInfo', lambda times, location: _FakeMoon())
    monkeypatch.setattr(calc, '_clear_alttime_files', lambda *_a, **_k: None)
    monkeypatch.setattr(calc, 'save_json_file', lambda *a, **kw: None)

    result = run_calculations(_MINIMAL_CONFIG)

    assert result['counts']['comets'] == 0


# ---------------------------------------------------------------------------
# load_calculation_results
# ---------------------------------------------------------------------------


def test_load_calculation_results_merges_split_files(monkeypatch):
    fake_meta = {'calculated_at': '2026-05-28T21:00:00+00:00', 'in_progress': False}

    def _fake_load(path, default=None):
        name = os.path.basename(path)
        if name == 'calculation_results.json':
            return {'metadata': fake_meta}
        if name == 'dso_results.json':
            return {'metadata': fake_meta, 'deep_sky': [{'target_id': 'dso-1'}]}
        if name == 'bodies_results.json':
            return {'metadata': fake_meta, 'bodies': [{'target_id': 'body-moon'}]}
        if name == 'comets_results.json':
            return {'metadata': fake_meta, 'comets': [{'target_id': 'comet-1'}]}
        return default or {}

    monkeypatch.setattr(calc, 'load_json_file', _fake_load)
    monkeypatch.setattr(calc, 'load_shared_json', _fake_load)

    combined = load_calculation_results()

    assert combined['metadata'] == fake_meta
    assert len(combined['deep_sky']) == 1
    assert len(combined['bodies']) == 1
    assert len(combined['comets']) == 1


def test_load_calculation_results_handles_missing_files(monkeypatch):
    monkeypatch.setattr(calc, 'load_json_file', lambda path, default=None: default or {})
    monkeypatch.setattr(calc, 'load_shared_json', lambda path, default=None: default or {})

    combined = load_calculation_results()

    assert combined['deep_sky'] == []
    assert combined['bodies'] == []
    assert combined['comets'] == []
    assert combined['metadata'] == {}


def test_load_calculation_results_falls_back_to_data_file_metadata(monkeypatch):
    """When calculation_results.json has no metadata, fall back to a data file's metadata."""
    fallback_meta = {'calculated_at': '2026-05-28T00:00:00+00:00', 'in_progress': False}

    def _fake_load(path, default=None):
        name = os.path.basename(path)
        if name == 'bodies_results.json':
            return {'metadata': fallback_meta, 'bodies': []}
        return default or {}

    monkeypatch.setattr(calc, 'load_json_file', _fake_load)
    monkeypatch.setattr(calc, 'load_shared_json', _fake_load)

    combined = load_calculation_results()

    assert combined['metadata'] == fallback_meta


# ---------------------------------------------------------------------------
# Merged from former test_coverage_edge_cases.py
# ---------------------------------------------------------------------------


def test_run_calculations_bortle_to_sqm_and_invalid_bortle(monkeypatch):
    from skytonight import skytonight_calculator as calc

    monkeypatch.setattr(calc, "ensure_skytonight_directories", lambda: None)
    monkeypatch.setattr(calc, "save_json_file", lambda *_a, **_k: None)
    monkeypatch.setattr(calc, "_get_night_window", lambda *_a, **_k: None)

    with patch("weather.sky_quality.bortle_to_sqm", return_value=21.2) as mock_conv:
        calc.run_calculations(
            {
                "locations": [
                    {
                        "id": "dflt",
                        "is_install_default": True,
                        "latitude": 1,
                        "longitude": 2,
                        "elevation": 0,
                        "timezone": "UTC",
                        "name": "x",
                        "bortle": 4,
                        "sqm": None,
                    }
                ],
                "skytonight": {},
            }
        )
        assert mock_conv.called

    result = calc.run_calculations(
        {
            "locations": [
                {
                    "id": "dflt",
                    "is_install_default": True,
                    "latitude": 1,
                    "longitude": 2,
                    "elevation": 0,
                    "timezone": "UTC",
                    "name": "x",
                    "bortle": "bad",
                    "sqm": None,
                }
            ],
            "skytonight": {},
        }
    )
    assert isinstance(result, dict)


def test_run_calculations_sqm_parse_success_and_failure(monkeypatch):
    from skytonight import skytonight_calculator as calc

    monkeypatch.setattr(calc, "ensure_skytonight_directories", lambda: None)
    monkeypatch.setattr(calc, "save_json_file", lambda *_a, **_k: None)
    monkeypatch.setattr(calc, "_get_night_window", lambda *_a, **_k: None)

    base_location = {
        "id": "dflt",
        "is_install_default": True,
        "latitude": 1,
        "longitude": 2,
        "elevation": 0,
        "timezone": "UTC",
        "name": "x",
        "bortle": None,
    }

    ok = dict(base_location)
    ok["sqm"] = "21.8"
    bad = dict(base_location)
    bad["sqm"] = "not-a-number"

    out1 = calc.run_calculations({"locations": [ok], "skytonight": {}})
    out2 = calc.run_calculations({"locations": [bad], "skytonight": {}})
    assert isinstance(out1, dict)
    assert isinstance(out2, dict)
