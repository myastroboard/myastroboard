"""Tests for scripts/build_occultation_stars.py, and for the catalogue it wrote."""

import importlib.util
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import requests

ROOT = Path(__file__).resolve().parents[2]

_SPEC = importlib.util.spec_from_file_location(
    'build_occultation_stars', ROOT / 'scripts' / 'build_occultation_stars.py'
)
assert _SPEC is not None and _SPEC.loader is not None
build = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(build)


def _row(hip: int = 65474, ra: float = 201.2982473, dec: float = -11.1613194, v: float = 0.97) -> dict[str, Any]:
    """Spica, as SIMBAD answers."""
    return {
        'main_id': '* alf Vir',
        'hip': f'HIP  {hip}',
        'ra': ra,
        'dec': dec,
        'pmra': -42.35,
        'pmdec': -30.67,
        'plx_value': 13.06,
        'coo_bibcode': '2007A&A...474..653V',
        'v': v,
    }


def test_ecliptic_latitude_of_known_stars():
    """Values of the Hipparcos catalogue: Spica south of the ecliptic, Regulus almost on it."""
    assert build.ecliptic_latitude(201.2982, -11.1613) == pytest.approx(-2.06, abs=0.01)
    assert build.ecliptic_latitude(152.0930, 11.9672) == pytest.approx(0.46, abs=0.01)
    assert build.ecliptic_latitude(0.0, 90.0) == pytest.approx(66.5607, abs=0.001)


def test_select_stars_keeps_those_the_moon_can_reach():
    """Sirius is bright but far from the path of the Moon."""
    stars = build.select_stars([_row(32349, 101.2872, -16.7161, -1.46), _row()])
    assert stars == [
        {
            'name': 'Spica',
            'hip': 65474,
            'magnitude': 0.97,
            'ra_deg': 201.2982473,
            'dec_deg': -11.1613194,
            'pm_ra_mas_yr': -42.35,
            'pm_dec_mas_yr': -30.67,
            'reference': '2007A&A...474..653V',
        }
    ]


def test_select_stars_refuses_a_star_without_a_name():
    """Lowering the limit brings new stars: each needs its IAU name, never a made-up one."""
    with pytest.raises(KeyError):
        build.select_stars([_row(hip=1)])


def test_fetch_rows_goes_on_to_the_mirror(monkeypatch):
    answer = MagicMock()
    answer.json.return_value = {'metadata': [{'name': 'hip'}, {'name': 'v'}], 'data': [['HIP 65474', 0.97]]}
    asked = []

    def post(url, **kwargs):
        asked.append(url)
        if len(asked) == 1:
            raise requests.ConnectionError('down')
        return answer

    monkeypatch.setattr(build.requests, 'post', post)
    assert build.fetch_rows() == [{'hip': 'HIP 65474', 'v': 0.97}]
    assert asked == list(build.SIMBAD_TAP_URLS[:2])


def test_fetch_rows_gives_up_when_no_server_answers(monkeypatch):
    monkeypatch.setattr(build.requests, 'post', MagicMock(side_effect=requests.Timeout('slow')))
    with pytest.raises(RuntimeError):
        build.fetch_rows()


def test_main_writes_the_catalogue(monkeypatch, tmp_path):
    output = tmp_path / 'stars.json'
    monkeypatch.setattr(build, 'OUTPUT_FILE', str(output))
    monkeypatch.setattr(build, 'fetch_rows', lambda: [_row()])
    assert build.main() == 0
    assert [star['name'] for star in json.loads(output.read_text(encoding='utf-8'))['stars']] == ['Spica']


def test_the_committed_catalogue_follows_the_rules():
    """One entry per named star, all within reach of the Moon, brightest first."""
    stars = json.loads((ROOT / 'backend' / 'catalogues' / 'occultation_stars.json').read_text(encoding='utf-8'))[
        'stars'
    ]
    assert {star['hip']: star['name'] for star in stars} == build.IAU_NAMES
    assert len(stars) == len(build.IAU_NAMES)
    magnitudes = [star['magnitude'] for star in stars]
    assert magnitudes == sorted(magnitudes) and magnitudes[-1] <= build.MAX_MAGNITUDE
    for star in stars:
        assert abs(build.ecliptic_latitude(star['ra_deg'], star['dec_deg'])) <= build.MAX_ECLIPTIC_LATITUDE_DEG
        assert star['reference']
