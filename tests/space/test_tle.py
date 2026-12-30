"""Tests for the check of downloaded orbital elements (space/tle.py)."""

import json
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from space import css_passes, iss_passes
from space.tle import TLE_MAX_BYTES, find_station_tle, is_station_tle
from tests.http_answers import HttpAnswer, answering
from tests.space.tle_lines import station_tle, with_checksum

ISS = 25544
CSS = 48274
# A published example, with a negative drag term
PUBLISHED = (
    '1 25544U 98067A   08264.51782528 -.00002182  00000-0 -11606-4 0  2927',
    '2 25544  51.6416 247.4627 0006703 130.5360 325.0288 15.72125391563537',
)


class TestIsStationTle:
    """Two intact lines, for the station that was asked for, with an orbit a station can have."""

    @pytest.mark.parametrize('lines', [PUBLISHED, station_tle(ISS), station_tle(ISS, revolutions='16.40000000')])
    def test_elements_of_the_station(self, lines):
        assert is_station_tle(*lines, ISS)
        assert not is_station_tle(*lines, CSS)

    def test_any_changed_digit_is_noticed(self):
        """The checksum covers the whole line."""
        for index, line in enumerate(PUBLISHED):
            for position, char in enumerate(line):
                if char.isdigit():
                    lines = list(PUBLISHED)
                    lines[index] = line[:position] + str((int(char) + 1) % 10) + line[position + 1 :]
                    assert not is_station_tle(*lines, ISS), (index, position)

    @pytest.mark.parametrize(
        'lines',
        [
            ('', ''),
            ('1 25544', '2 25544'),
            (PUBLISHED[1], PUBLISHED[0]),
            (PUBLISHED[0], station_tle(CSS)[1]),
            (PUBLISHED[0] + '0', PUBLISHED[1]),
            (PUBLISHED[0], PUBLISHED[1] + chr(10)),
            (PUBLISHED[0], PUBLISHED[1].replace('2', chr(0xB2))),
        ],
        ids=['empty', 'short', 'swapped', 'two-satellites', 'long', 'line-break', 'other-digits'],
    )
    def test_anything_else_than_a_pair_of_lines(self, lines):
        assert not is_station_tle(*lines, ISS)

    @pytest.mark.parametrize('revolutions', ['99.99999999', '17.10000000', '13.90000000', ' 1.00000000', ' 0.00000000'])
    def test_orbit_that_is_not_one_of_a_station(self, revolutions):
        """The time needed to search the passes grows with the number of revolutions a day."""
        assert not is_station_tle(*station_tle(ISS, revolutions=revolutions), ISS)

    def test_elongated_orbit(self):
        assert not is_station_tle(*station_tle(ISS, eccentricity='9999999'), ISS)

    @pytest.mark.parametrize(
        'line, field, value',
        [
            (2, '15.50000000', '        nan'),
            (2, '15.50000000', '1 .50000000'),
            (2, ' 51.6400', '5 1.6400'),
            (2, ' 51.6400', '........'),
            (2, '120.0000', '        '),
            (1, '26100.00000000', '26   .00000000'),
            (1, '26100.00000000', '2610000000000.'),
        ],
    )
    def test_field_that_is_not_a_number(self, line, field, value):
        """Refused even when the checksum of the line is right."""
        lines = list(station_tle(ISS))
        lines[line - 1] = with_checksum(lines[line - 1][:-1].replace(field, value))
        assert not is_station_tle(*lines, ISS)

    @pytest.mark.parametrize(
        'field, value', [(' 51.6400', '  0.0000'), ('120.0000', '  7.5000'), ('200.0000', ' 93.1000')]
    )
    def test_angles_of_any_length(self, field, value):
        """Short angles are aligned on their decimal point."""
        line1, line2 = station_tle(ISS)
        assert is_station_tle(line1, with_checksum(line2[:-1].replace(field, value, 1)), ISS)


class TestFindStationTle:
    """The pair of lines in what the services send."""

    def test_plain_text(self):
        """With or without the name of the station, and whatever comes before."""
        lines = '\r\n'.join(['OTHER', *station_tle(CSS), 'ISS (ZARYA)   ', *PUBLISHED, ''])
        assert find_station_tle(lines, ISS) == PUBLISHED
        assert find_station_tle(lines, CSS) == station_tle(CSS)

    def test_json(self):
        answer = {'name': 'ISS (ZARYA)', 'line1': PUBLISHED[0], 'line2': PUBLISHED[1]}
        assert find_station_tle(json.dumps(answer), ISS) == PUBLISHED

    @pytest.mark.parametrize(
        'answer',
        ['', '[]', 'null', '{}', '{"line1": null, "line2": 3}', '{"line1": "1 25544"}', '<html></html>', PUBLISHED[0]],
    )
    def test_nothing_usable(self, answer):
        assert find_station_tle(answer, ISS) is None


@pytest.mark.parametrize(
    'module, service, fetch, cache_file, number',
    [
        (iss_passes, iss_passes.ISSPassService, '_fetch_iss_tle', 'ISS_TLE_CACHE_FILE', ISS),
        (css_passes, css_passes.CSSPassService, '_fetch_css_tle', 'CSS_TLE_CACHE_FILE', CSS),
    ],
    ids=['iss', 'css'],
)
class TestStationServices:
    """Both services only compute with, and only store, elements that pass the check."""

    @pytest.fixture
    def station(self, module, service, fetch, cache_file, number, tmp_path, monkeypatch):
        """The fetch of the service, its cache file, and a way to plant what the file holds."""
        path = tmp_path / 'tle.json'
        monkeypatch.setattr(module, cache_file, str(path))

        def plant(lines, age_seconds=30 * 86400):
            path.write_text(
                json.dumps({'line1': lines[0], 'line2': lines[1], 'fetched_at': int(time.time()) - age_seconds})
            )

        return SimpleNamespace(
            fetch=getattr(service(48.8, 2.3, 35, 'Europe/Paris'), fetch),
            stored=lambda: json.loads(path.read_text()),
            plant=plant,
            number=number,
        )

    @pytest.fixture(
        params=['another-satellite', 'damaged', 'impossible-orbit', 'too-large', 'page'],
    )
    def unusable(self, request, number):
        """What a source may answer in place of the elements."""
        line1, line2 = station_tle(number)
        return {
            'another-satellite': HttpAnswer('\n'.join(station_tle(20580)).encode()),
            'damaged': HttpAnswer(f'{line1}\n{line2[:20]}9{line2[21:]}'.encode()),
            'impossible-orbit': HttpAnswer('\n'.join(station_tle(number, revolutions='99.00000000')).encode()),
            'too-large': HttpAnswer(b'x' * TLE_MAX_BYTES + f'\n{line1}\n{line2}'.encode()),
            'page': HttpAnswer(b'<html>maintenance</html>'),
        }[request.param]

    def test_the_next_source_is_asked(self, station, unusable):
        """An answer that cannot be used is a failed source, like one that does not answer."""
        good = station_tle(station.number, revision=2)
        with patch('requests.get', answering(unusable, HttpAnswer('\n'.join(good).encode()))):
            assert station.fetch() == good
        assert (station.stored()['line1'], station.stored()['line2']) == good

    def test_the_stored_elements_are_kept(self, station, unusable):
        """When no source is usable, the last good elements serve and stay stored."""
        good = station_tle(station.number, revision=1)
        station.plant(good)
        with patch('requests.get', answering(unusable)):
            assert station.fetch() == good
        assert (station.stored()['line1'], station.stored()['line2']) == good

    def test_stored_elements_are_checked_too(self, station):
        """An entry stored before the check existed is fetched again, however recent."""
        station.plant(station_tle(station.number, revolutions='99.00000000'), age_seconds=0)
        good = station_tle(station.number)
        with patch('requests.get', answering(HttpAnswer('\n'.join(good).encode()))):
            assert station.fetch() == good
