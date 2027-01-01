"""The name given to the Transient Name Server, what is downloaded from it, and how its lists are read."""

import json
import zipfile
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
import requests

from skytonight import tns_client
from tests.skytonight import tns_list
from utils import app_settings

SINCE = date(2026, 10, 3)


class TestContactName:
    """A name that says who runs this instance, or nothing at all."""

    @pytest.mark.parametrize(
        'name', ['Club Orion', 'Jo', 'Rémy Astronomie', 'Tommy Astrolabe', 'Amy Astrop', "Société d'astronomie du Gaià"]
    )
    def test_the_name_of_somebody_is_accepted(self, name):
        """People and clubs, whatever letters their name holds."""
        assert tns_client.normalize_contact_name(f'  {name} ') == name

    @pytest.mark.parametrize('name', ['', '   ', None])
    def test_no_name_turns_the_list_off(self, name):
        """An empty field is a choice, not an error."""
        assert tns_client.normalize_contact_name(name) == ''

    @pytest.mark.parametrize(
        'name',
        [
            'MyAstroBoard',
            'myastroboard',
            'MYASTRO',
            'myastrolab',
            'My Astro Board',
            'my-astro_board',
            'Club MyAstroBoard',
            'The myastroboard of Jo',
            'M.y.A.s.t.r.o',
            '\uff2d\uff59\uff21\uff53\uff54\uff52\uff4f',
            'My\u0410stroBoard',
            'Mý Áströ',
        ],
    )
    def test_the_name_of_the_application_is_refused(self, name):
        """Whatever the case, the spacing, the accents or the look-alike letters."""
        with pytest.raises(tns_client.ContactNameError) as refused:
            tns_client.normalize_contact_name(name)
        assert refused.value.key == 'settings.tns_name_application'

    @pytest.mark.parametrize(
        ('name', 'key'),
        [
            ('x' * 81, 'settings.tns_name_too_long'),
            ('X', 'settings.tns_name_invalid'),
            ('12345', 'settings.tns_name_invalid'),
            ('Jo\x00\x1b', 'settings.tns_name_invalid'),
            (['Jo'], 'settings.tns_name_invalid'),
        ],
    )
    def test_what_is_not_a_name_is_refused(self, name, key):
        """Too long, no letters, or characters a name does not have."""
        with pytest.raises(tns_client.ContactNameError) as refused:
            tns_client.normalize_contact_name(name)
        assert refused.value.key == key

    def test_a_name_is_one_line(self):
        """It goes in a header: a line break becomes a space like any other."""
        assert tns_client.normalize_contact_name('Jo\r\nX-Other: 1') == 'Jo X-Other: 1'

    def test_a_restored_name_is_checked_again(self, monkeypatch):
        """A backup is written as it is: a name it should not hold is as good as none."""
        monkeypatch.setattr(app_settings, 'get_tns_contact_name', lambda: 'MyAstroBoard')
        assert tns_client.contact_name() == ''
        monkeypatch.setattr(app_settings, 'get_tns_contact_name', lambda: 'Club Orion')
        assert tns_client.contact_name() == 'Club Orion'

    def test_the_marker_is_what_the_tns_asks_for(self):
        """``tns_marker`` then JSON, and plain ASCII: the name cannot end the header or the value."""
        marker = tns_client.user_agent('Zoé "}\\ Ø')
        assert marker.startswith('tns_marker{') and marker.isascii() and '\n' not in marker
        assert json.loads(marker.removeprefix('tns_marker')) == {'tns_id': 0, 'type': 'guest', 'name': 'Zoé "}\\ Ø'}


class TestDownload:
    """One request per file, with the name of the administrator and nothing else about the instance."""

    @pytest.fixture
    def answers(self, monkeypatch):
        """Serve the given status and content; returns the requests made."""
        asked = []
        answer = SimpleNamespace(status_code=200, content=b'list')

        def raise_for_status():
            if answer.status_code >= 400:
                raise requests.HTTPError(str(answer.status_code))

        def get(url, **options):
            asked.append((url, options))
            return answer

        answer.raise_for_status = raise_for_status
        monkeypatch.setattr(tns_client.outbound, 'get', get)
        return SimpleNamespace(asked=asked, answer=answer)

    def test_the_two_files(self, answers):
        """The whole list and the changes of one day, each at its address, limited in size and time."""
        assert tns_client.download_list('Club Orion') == b'list'
        assert tns_client.download_day(date(2026, 12, 31), 'Club Orion') == b'list'
        urls = [url for url, _options in answers.asked]
        assert urls == [
            'https://www.wis-tns.org/sites/default/files/tns_public_objects/tns_public_objects.csv.zip',
            'https://www.wis-tns.org/sites/default/files/tns_public_objects/tns_public_objects_20261231.csv.zip',
        ]
        for _url, options in answers.asked:
            assert options['headers'] == {'User-Agent': tns_client.user_agent('Club Orion')}
            assert options['max_bytes'] and options['seconds'] and options['timeout']

    @pytest.mark.parametrize('status', [401, 404, 410])
    def test_a_day_that_is_not_there(self, answers, status):
        """Not published yet, or not any more: no error for a day, one for the whole list."""
        answers.answer.status_code = status
        assert tns_client.download_day(date(2026, 12, 31), 'Jo') is None
        with pytest.raises(requests.RequestException):
            tns_client.download_list('Jo')

    def test_a_refusal_is_told_from_a_failure(self, answers):
        """403 is about who is asking; 500 is about the TNS."""
        answers.answer.status_code = 403
        with pytest.raises(tns_client.TnsRefused):
            tns_client.download_list('Jo')
        answers.answer.status_code = 500
        with pytest.raises(requests.HTTPError):
            tns_client.download_list('Jo')


class TestReading:
    """The list is read line by line, and only what can be used comes out of it."""

    def _read(self, content, since=SINCE):
        written_for, rows = tns_client.read_rows(content, since)
        return written_for, list(rows)

    def test_one_object(self):
        """Every value in its type; times are UTC."""
        content = tns_list.file(
            [tns_list.row('2026ahvu', name_prefix='SN', type='SN Ia', redshift='0.004', discoverymag='14.25')]
        )
        written_for, (found,) = self._read(content)
        assert written_for == date(2026, 12, 31)
        assert found == tns_client.TnsRow(
            prefix='SN',
            name='2026ahvu',
            type='SN Ia',
            ra_deg=150.0,
            dec_deg=2.5,
            redshift=0.004,
            discovered=datetime(2026, 12, 20, 1, 2, 3, tzinfo=UTC),
            magnitude=14.25,
            filter='G-Gaia',
            other_names='ZTF26abcdefg, Gaia26abc',
            reported=datetime(2026, 12, 20, 12, tzinfo=UTC),
            modified=datetime(2026, 12, 20, 12, tzinfo=UTC),
        )

    def test_old_objects_are_left_out(self):
        """Most of the list is years old."""
        rows = [tns_list.row('2024abc', discoverydate='2024-05-01 00:00:00'), tns_list.row('2026abc')]
        assert [found.name for found in self._read(tns_list.file(rows))[1]] == ['2026abc']

    def test_what_is_not_known_stays_unknown(self):
        """An empty cell, or the 0 that stands for "not measured", is not a magnitude of 0."""
        rows = [tns_list.row('2026aa', discoverymag=''), tns_list.row('2026ab', discoverymag='0', redshift='')]
        assert [(found.magnitude, found.redshift) for found in self._read(tns_list.file(rows))[1]] == [(None, None)] * 2

    @pytest.mark.parametrize(
        'cells',
        [
            {'name': '../../etc'},
            {'name': '2026<b>'},
            {'name_prefix': 'sn'},
            {'name_prefix': '"><script>'},
            {'ra': '361'},
            {'ra': 'nan'},
            {'declination': '-91'},
            {'declination': ''},
            {'discoverydate': '2026-12-99'},
        ],
    )
    def test_an_object_without_a_name_a_place_or_a_date_is_ignored(self, cells):
        """One bad line does not cost the others."""
        rows = [
            tns_list.row('2026aa', **cells) if 'name' not in cells else tns_list.row(**cells),
            tns_list.row('2026ab'),
        ]
        assert [found.name for found in self._read(tns_list.file(rows))[1]] == ['2026ab']

    def test_free_text_is_cut_to_plain_characters(self):
        """Names given by the surveys are shown to people: no markup, no control character, no endless text."""
        rows = [tns_list.row(type='SN <b>Ia</b>\x00', internal_names='<script>alert(1)</script>' + 'x' * 500)]
        found = self._read(tns_list.file(rows))[1][0]
        assert found.type == 'SN b Ia /b'
        assert '<' not in found.other_names and len(found.other_names) <= 60

    def test_a_list_without_its_date(self):
        """The date is None, and the caller decides; the objects are still read."""
        written_for, rows = self._read(tns_list.file([tns_list.row()], day=None))
        assert written_for is None and len(rows) == 1

    @pytest.mark.parametrize(
        'content',
        [
            b'',
            b'<html>Maintenance</html>',
            tns_list.packed('x', name='readme.txt'),
            tns_list.packed(tns_list.text([]), extra=('other.csv',)),
            tns_list.packed(tns_list.text([]), compression=zipfile.ZIP_LZMA),
            tns_list.packed(tns_list.text([], columns=['name', 'ra'])),
            tns_list.packed(''),
        ],
    )
    def test_anything_else_is_not_a_list(self, content):
        """A page of the site, another archive, or columns that changed: an error, never a list of nothing."""
        with pytest.raises(ValueError):
            self._read(content)

    def test_a_damaged_archive_fails_as_it_is_read(self):
        """The end is missing or altered: what was read before does not pass for the whole."""
        content = bytearray(tns_list.file([tns_list.row(f'2026a{chr(97 + index % 26)}') for index in range(400)]))
        middle = len(content) // 2
        content[middle : middle + 40] = bytes(40)
        with pytest.raises(ValueError):
            self._read(bytes(content))

    def test_an_archive_that_unpacks_without_end_is_stopped(self, monkeypatch):
        """A few kilobytes can unpack to gigabytes."""
        monkeypatch.setattr(tns_client, '_MAX_UNPACKED_BYTES', 100_000)
        content = tns_list.packed(tns_list.text([tns_list.row()]) + 'x' * 5_000_000)
        assert len(content) < 100_000
        with pytest.raises(ValueError):
            self._read(content)


def test_days_between():
    """Both ends included, nothing when the last one is before the first."""
    assert tns_client.days_between(date(2026, 12, 30), date(2027, 1, 1)) == [
        date(2026, 12, 30),
        date(2026, 12, 31),
        date(2027, 1, 1),
    ]
    assert tns_client.days_between(date(2027, 1, 2), date(2027, 1, 1)) == []
