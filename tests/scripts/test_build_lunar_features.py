"""Tests for scripts/build_lunar_features.py: reading the IAU gazetteer table and keeping the
near-side features the "Moon tonight" panel can point at."""

import importlib.util
import io
import json
import struct
import zipfile
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]

_SPEC = importlib.util.spec_from_file_location('build_lunar_features', ROOT / 'scripts' / 'build_lunar_features.py')
assert _SPEC is not None and _SPEC.loader is not None
build = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(build)

FIELDS = [('name', 30), ('clean_name', 30), ('code', 2), ('approval', 20), ('center_lon', 10), ('center_lat', 10)]
FIELDS.append(('diameter', 8))


def _dbf(rows: list[dict[str, str]]) -> bytes:
    """A dBase III table holding *rows*, as the gazetteer ships it."""
    header_length = 32 + 32 * len(FIELDS) + 1
    record_length = 1 + sum(size for _name, size in FIELDS)
    header = bytearray(32)
    header[0] = 3
    header[4:8] = struct.pack('<I', len(rows))
    header[8:12] = struct.pack('<HH', header_length, record_length)
    descriptors = bytearray()
    for name, size in FIELDS:
        descriptor = bytearray(32)
        descriptor[: len(name)] = name.encode('ascii')
        descriptor[11] = ord('C')
        descriptor[16] = size
        descriptors += descriptor
    records = bytearray()
    for row in rows:
        records += b' '
        for name, size in FIELDS:
            records += row.get(name, '').encode('utf-8').ljust(size)[:size]
    return bytes(header + descriptors + b'\x0d' + records)


def _row(name: str, code: str = 'AA', lon: str = '10', lat: str = '5', diameter: str = '50', **fields: str):
    row = {
        'name': name,
        'clean_name': name,
        'code': code,
        'approval': 'Adopted by IAU',
        'center_lon': lon,
        'center_lat': lat,
        'diameter': diameter,
    }
    row.update(fields)
    return row


class TestReadDbf:
    def test_rows_come_back_as_stripped_strings(self):
        rows = build.read_dbf(_dbf([_row('Tycho', lon='348.8', lat='-43.3', diameter='85.3')]))
        assert rows == [
            {
                'name': 'Tycho',
                'clean_name': 'Tycho',
                'code': 'AA',
                'approval': 'Adopted by IAU',
                'center_lon': '348.8',
                'center_lat': '-43.3',
                'diameter': '85.3',
            }
        ]


class TestSelectFeatures:
    def test_near_side_adopted_features_largest_first(self):
        """Longitudes become east-positive in [-180, 180); craters are sorted by size."""
        rows = [
            _row('Copernicus', lon='339.9', lat='9.6', diameter='96.1'),
            _row('Tycho', lon='348.8', lat='-43.3', diameter='85.3'),
            _row('Montes Apenninus', code='MO', diameter='0'),
        ]
        features = build.select_features(rows)
        assert [feature['name'] for feature in features] == ['Copernicus', 'Tycho', 'Montes Apenninus']
        assert features[0] == {'name': 'Copernicus', 'type': 'crater', 'lat': 9.6, 'lon': -20.1, 'diameter_km': 96.1}
        assert features[2]['type'] == 'mountain'

    @pytest.mark.parametrize(
        'row',
        [
            _row('Far side', lon='180'),
            _row('Small crater', diameter='12'),
            _row('Proposed', approval='Proposed'),
            _row('Dorsum', code='DO'),
            _row('Broken', lon='east'),
        ],
    )
    def test_features_the_panel_cannot_use_are_left_out(self, row: dict[str, str]):
        assert build.select_features([row]) == []

    def test_a_row_missing_a_coordinate_is_left_out(self):
        row = _row('Incomplete')
        del row['center_lat']
        assert build.select_features([row]) == []

    def test_the_plain_name_is_used_without_a_clean_name(self):
        assert build.select_features([_row('Plato', clean_name='')])[0]['name'] == 'Plato'

    def test_a_feature_without_diameter_counts_as_zero(self):
        assert build.select_features([_row('Sinus Iridum', code='SI', diameter='')])[0]['diameter_km'] == 0.0


class _Response:
    def __init__(self, content: bytes) -> None:
        self.content = content

    def raise_for_status(self) -> None:
        return None


def test_main_downloads_the_gazetteer_and_writes_the_catalogue(monkeypatch, tmp_path, capsys):
    """The zipped table is read and the kept features are written with their source."""
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, 'w') as handle:
        handle.writestr(build.DBF_NAME, _dbf([_row('Tycho', lon='348.8', diameter='85.3'), _row('Far', lon='170')]))
    requested: list[Any] = []

    def fake_get(url: str, headers: dict[str, str], timeout: int) -> _Response:
        requested.append((url, headers['User-Agent']))
        return _Response(archive.getvalue())

    output = tmp_path / 'lunar_features.json'
    monkeypatch.setattr(build.requests, 'get', fake_get)
    monkeypatch.setattr(build, 'OUTPUT_FILE', str(output))

    assert build.main() == 0
    assert requested == [(build.SOURCE_URL, build.USER_AGENT)]
    payload = json.loads(output.read_text(encoding='utf-8'))
    assert [feature['name'] for feature in payload['features']] == ['Tycho']
    assert payload['source'].endswith(build.SOURCE_URL)
    assert '1 features written' in capsys.readouterr().out
