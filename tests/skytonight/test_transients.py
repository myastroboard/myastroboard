"""Which of the objects of the Transient Name Server are kept, how the list is updated, and how it is served."""

import threading
import time
from datetime import UTC, date, datetime, timedelta

import pytest
import requests

from cache import cache_store
from skytonight import tns_client, transients
from skytonight.skytonight_models import SkyTonightCoordinates, SkyTonightTarget
from tests.skytonight import tns_list
from utils import app_settings
from utils.constants import CACHE_TTL_TRANSIENTS

NOW = datetime(2027, 1, 1, 8, 0, tzinfo=UTC)


def _galaxy(name='NGC 3000', ra_deg=150.0, dec=2.5, size=6.0, kind='Galaxy'):
    return SkyTonightTarget(
        target_id=f'dso-{name}',
        category='deep_sky',
        object_type=kind,
        preferred_name=name,
        catalogue_names={'OpenNGC': name},
        coordinates=SkyTonightCoordinates(ra_hours=ra_deg / 15.0, dec_degrees=dec),
        size_arcmin=size,
    )


@pytest.fixture
def tns(monkeypatch):
    """A TNS serving the files put in ``tns.whole`` and ``tns.days``; ``tns.asked`` says what was downloaded."""

    class Tns:
        whole: bytes | Exception = tns_list.file([])
        days: dict[str, bytes | Exception] = {}
        asked: list[str] = []
        galaxies: list[SkyTonightTarget] = []

    served = Tns()
    served.days, served.asked, served.galaxies = {}, [], []

    def give(name, content):
        served.asked.append(name)
        if isinstance(content, Exception):
            raise content
        return content

    monkeypatch.setattr(tns_client, 'download_list', lambda name: give('whole', served.whole))
    monkeypatch.setattr(
        tns_client, 'download_day', lambda day, name: give(day.isoformat(), served.days.get(day.isoformat()))
    )
    monkeypatch.setattr(app_settings, 'get_tns_contact_name', lambda: 'Club Orion')
    monkeypatch.setattr(transients, 'load_targets_dataset', lambda: {'targets': served.galaxies})
    transients._store(None, 0.0)
    yield served
    transients._store(None, 0.0)


def _names(objects):
    return [item['name'] for item in objects]


class TestKinds:
    """The types of the TNS, in the few kinds that matter to an observer."""

    @pytest.mark.parametrize(
        ('type_', 'kind'),
        [
            ('', 'unclassified'),
            ('NA/Unknown', 'unclassified'),
            ('SN Ia', 'supernova'),
            ('SN Ibn/Icn', 'supernova'),
            ('SLSN-I', 'supernova'),
            ('Nova', 'nova'),
            ('CV', 'cataclysmic'),
            ('TDE-H-He', 'tidal_disruption'),
            ('LRN', 'other'),
            ('Supernova impostor', 'other'),
            ('AGN', None),
            ('Varstar', None),
            ('M dwarf', None),
            ('Galaxy', None),
        ],
    )
    def test_kind_of_a_type(self, tns, type_, kind):
        """Active galaxies and variable stars were there before: they are not news."""
        tns.whole = tns_list.file([tns_list.row(type=type_)])
        transients.update(NOW)
        objects = transients.current(NOW)['objects']
        assert [item['kind'] for item in objects] == ([kind] if kind else [])

    def test_radio_bursts_are_left_out(self, tns):
        """Nothing to see in a telescope."""
        tns.whole = tns_list.file([tns_list.row(name_prefix='FRB', type='FRB')])
        transients.update(NOW)
        assert transients.current(NOW)['objects'] == []


class TestChoice:
    """Bright ones, those on a galaxy worth a picture, and the nearby supernovae."""

    def _kept(self, tns, **cells):
        transients._store(None, 0.0)
        tns.whole = tns_list.file([tns_list.row(**cells)])
        transients.update(NOW)
        return transients.current(NOW)['objects']

    def test_bright_enough_by_itself(self, tns):
        """Magnitude 17 is the limit away from any galaxy we know."""
        assert self._kept(tns, discoverymag='17.0')
        assert not self._kept(tns, discoverymag='17.1')
        assert not self._kept(tns, discoverymag='')

    def test_fainter_on_a_galaxy(self, tns):
        """Down to 19.5 within the outline of a galaxy of the catalogue, which is then named."""
        tns.galaxies = [_galaxy(), _galaxy('M 42', kind='Nebula', size=90.0)]
        (found,) = self._kept(tns, discoverymag='19.5', declination=str(2.5 + 2.9 / 60))
        assert found['galaxy'] == 'NGC 3000'
        assert not self._kept(tns, discoverymag='19.6', declination=str(2.5 + 2.9 / 60))
        assert not self._kept(tns, discoverymag='18.0', declination=str(2.5 + 3.1 / 60))

    def test_a_galaxy_in_front_is_not_named(self, tns):
        """A supernova ten times farther is seen through the galaxy, not in it."""
        tns.galaxies = [_galaxy(size=60.0)]
        assert self._kept(tns, type='SN Ia', redshift='0.001')[0]['galaxy'] == 'NGC 3000'
        assert self._kept(tns, type='SN Ia', redshift='0.05')[0]['galaxy'] == ''

    def test_a_nearby_supernova_is_kept_however_faint(self, tns):
        """Found early at magnitude 19, it can reach 12 two weeks later."""
        assert self._kept(tns, type='SN II', redshift='0.0008', discoverymag='19.0')[0]['nearby'] is True
        assert not self._kept(tns, type='SN II', redshift='0.006', discoverymag='19.0')
        # A redshift of 0 or below is the one of a star of our own Galaxy, or a mistake
        assert not self._kept(tns, type='SN II', redshift='0', discoverymag='19.0')
        assert not self._kept(tns, type='CV', redshift='0.001', discoverymag='19.0')

    def test_how_long_an_object_stays(self, tns):
        """Three months for a supernova, one for what nobody has identified."""
        found = (NOW - timedelta(days=31)).strftime('%Y-%m-%d 00:00:00')
        assert self._kept(tns, type='SN Ia', discoverydate=found)
        assert not self._kept(tns, discoverydate=found)
        old = (NOW - timedelta(days=91)).strftime('%Y-%m-%d 00:00:00')
        assert not self._kept(tns, type='SN Ia', discoverydate=old)

    def test_what_an_entry_says(self, tns):
        """Position in hours, constellation, and the page of the object."""
        (found,) = self._kept(tns, name='2026ahvu', name_prefix='SN', type='SN Ia', discoverymag='14.26')
        assert found | {'news_at': ''} == {
            'id': 'transient-2026ahvu',
            'name': 'SN 2026ahvu',
            'page': '2026ahvu',
            'kind': 'supernova',
            'type': 'SN Ia',
            'redshift': None,
            'ra_hours': 10.0,
            'dec_degrees': 2.5,
            'discovered': '2026-12-20T01:02+00:00',
            'magnitude': 14.3,
            'filter': 'G-Gaia',
            'galaxy': '',
            'nearby': False,
            'other_names': 'ZTF26abcdefg, Gaia26abc',
            'constellation': 'Sextans',
            'news_at': '',
        }
        assert found['news_at'] == '2026-12-20T12:00+00:00'


class TestUpdate:
    """The whole list once, then only what is missing."""

    def _shown(self, now=NOW):
        return _names(transients.current(now)['objects'])

    def test_first_time_reads_the_whole_list(self, tns):
        """It is written just after midnight, so it covers the day before in full."""
        tns.whole = tns_list.file([tns_list.row()], day='2027-01-01')
        transients.update(NOW)
        assert tns.asked == ['whole']
        assert transients.current(NOW)['through'] == '2026-12-31'
        transients.update(NOW + timedelta(hours=3))
        assert tns.asked == ['whole'], 'nothing new to read until the next midnight'

    def test_then_the_missing_days_only(self, tns):
        """Each day adds, changes and removes; what it does not name stays."""
        tns.whole = tns_list.file(
            [tns_list.row('2026aa'), tns_list.row('2026ab'), tns_list.row('2026ac')], day='2026-12-30'
        )
        transients.update(NOW - timedelta(days=2))
        tns.asked.clear()
        tns.days = {
            '2026-12-30': tns_list.file([tns_list.row('2026ab', type='AGN')], day='2026-12-30'),
            '2026-12-31': tns_list.file(
                [
                    tns_list.row('2026ac', name_prefix='SN', type='SN Ia', lastmodified='2026-12-31 10:00:00'),
                    tns_list.row('2026ad', discoverydate='2026-12-31 01:00:00', lastmodified='2026-12-31 11:00:00'),
                ]
            ),
        }
        transients.update(NOW)
        assert tns.asked == ['2026-12-30', '2026-12-31']
        assert sorted(self._shown()) == ['AT 2026aa', 'AT 2026ad', 'SN 2026ac']
        assert transients.current(NOW)['through'] == '2026-12-31'

    def test_an_identification_is_news_a_new_measure_is_not(self, tns):
        """``news_at`` moves when a spectrum says what the object is, and only then."""
        tns.whole = tns_list.file([tns_list.row('2026aa'), tns_list.row('2026ab')], day='2026-12-31')
        transients.update(NOW - timedelta(days=1))
        tns.days = {
            '2026-12-31': tns_list.file(
                [
                    tns_list.row('2026aa', type='SN Ia', lastmodified='2026-12-31 10:00:00'),
                    tns_list.row('2026ab', discoverymag='14.0', lastmodified='2026-12-31 10:00:00'),
                ]
            )
        }
        transients.update(NOW)
        news = {item['page']: item['news_at'] for item in transients.current(NOW)['objects']}
        assert news == {'2026aa': '2026-12-31T10:00+00:00', '2026ab': '2026-12-20T12:00+00:00'}

    def test_yesterday_not_published_yet(self, tns):
        """Shortly after midnight: no error, no whole list, another look at the next turn."""
        tns.whole = tns_list.file([tns_list.row()], day='2026-12-31')
        transients.update(NOW - timedelta(days=1))
        tns.asked.clear()
        transients.update(NOW)
        assert tns.asked == ['2026-12-31']
        assert transients.current(NOW) | {'objects': []} == {
            'state': 'ready',
            'through': '2026-12-30',
            'stale': False,
            'failure': None,
            'objects': [],
        }

    def test_a_day_lost_for_good_reads_the_whole_list(self, tns):
        """An instance switched off for a while, or a day the TNS never published."""
        tns.whole = tns_list.file([tns_list.row()], day='2026-12-30')
        transients.update(NOW - timedelta(days=2))
        tns.asked.clear()
        tns.whole = tns_list.file([tns_list.row('2026zz')], day='2027-01-01')
        transients.update(NOW)
        assert tns.asked == ['2026-12-30', 'whole']
        assert self._shown() == ['AT 2026zz'], 'what the TNS withdrew is gone'

    @pytest.mark.parametrize(('days', 'asked'), [(6, 'whole'), (30, 'whole')])
    def test_the_whole_list_again(self, tns, days, asked):
        """Too many missing days, or a month since the last time."""
        tns.whole = tns_list.file([tns_list.row()], day='2026-12-01')
        transients.update(datetime(2026, 12, 1, 8, tzinfo=UTC))
        tns.asked.clear()
        transients.update(datetime(2026, 12, 1, 8, tzinfo=UTC) + timedelta(days=days + 1))
        assert tns.asked == [asked]

    def test_the_catalogue_came_after_the_list(self, tns):
        """A new instance: the faint ones on a galaxy were left out for want of a catalogue."""
        tns.whole = tns_list.file([tns_list.row(discoverymag='19')], day='2027-01-01')
        transients.update(NOW)
        assert self._shown() == []
        tns.galaxies = [_galaxy()]
        transients.update(NOW)
        assert tns.asked == ['whole', 'whole']
        assert transients.current(NOW)['objects'][0]['galaxy'] == 'NGC 3000'

    def test_another_day_than_the_one_asked_for(self, tns):
        """Never taken for the changes of that day."""
        tns.whole = tns_list.file([tns_list.row()], day='2026-12-31')
        transients.update(NOW - timedelta(days=1))
        tns.days = {'2026-12-31': tns_list.file([tns_list.row('2026zz')], day='2026-12-12')}
        with pytest.raises(transients.UpdateFailed):
            transients.update(NOW)
        found = transients.current(NOW)
        assert (found['failure'], found['through'], _names(found['objects'])) == (
            'unreadable',
            '2026-12-30',
            ['AT 2026abc'],
        )


class TestFailure:
    """A failure keeps the list, says why, and waits for the next turn."""

    @pytest.mark.parametrize(
        ('content', 'failure'),
        [
            (tns_client.TnsRefused('no'), 'refused'),
            (requests.ConnectionError('no network'), 'unreachable'),
            (b'<html>', 'unreadable'),
            (tns_list.file([tns_list.row()], day=None), 'unreadable'),
        ],
    )
    def test_reason(self, tns, content, failure):
        """Each has its own sentence for the admin."""
        tns.whole = content
        with pytest.raises(transients.UpdateFailed):
            transients.update(NOW)
        found = transients.current(NOW)
        assert (found['state'], found['failure'], found['objects']) == ('pending', failure, [])

    def test_the_tns_is_not_asked_again_at_once(self, tns):
        """The cache job of a failed update is as fresh as one of a good update."""
        tns.whole = requests.ConnectionError('no network')
        with pytest.raises(transients.UpdateFailed):
            transients.update(NOW)
        entry = cache_store.load_shared_cache_entry(transients.CACHE_NAME)
        assert cache_store.is_cache_valid(entry, CACHE_TTL_TRANSIENTS)

    def test_recovery(self, tns):
        """The next good update clears the reason."""
        tns.whole = requests.ConnectionError('no network')
        with pytest.raises(transients.UpdateFailed):
            transients.update(NOW)
        tns.whole = tns_list.file([tns_list.row()])
        transients.update(NOW)
        found = transients.current(NOW)
        assert (found['state'], found['failure']) == ('ready', None)

    def test_an_old_list_says_so(self, tns):
        """Shown, with its age: three days are normal, four are not."""
        tns.whole = tns_list.file([tns_list.row()], day='2026-12-30')
        transients.update(datetime(2026, 12, 30, 8, tzinfo=UTC))
        assert transients.current(NOW)['stale'] is False
        assert transients.current(NOW + timedelta(days=1))['stale'] is True


class TestContactName:
    """Nothing is downloaded, kept or shown without a name."""

    def test_off_without_a_name(self, tns, monkeypatch):
        """Off is the state of every new instance."""
        monkeypatch.setattr(app_settings, 'get_tns_contact_name', lambda: '')
        transients.update(NOW)
        assert tns.asked == []
        assert transients.current(NOW)['state'] == 'off'
        assert transients.find('SN 2026abc') is None

    def test_removing_the_name_forgets_the_list(self, tns):
        """And giving one again starts from the whole list."""
        transients.update(NOW)
        transients.contact_name_changed('')
        assert cache_store.load_shared_cache_entry(transients.CACHE_NAME)['data'] is None
        assert transients.current(NOW)['state'] == 'pending'

    def test_another_name_is_tried_at_the_next_turn(self, tns):
        """After a refusal the admin does not wait three hours to see whether the new name is accepted."""
        tns.whole = tns_client.TnsRefused('no')
        with pytest.raises(transients.UpdateFailed):
            transients.update(NOW)
        transients.contact_name_changed('Club Orion')
        entry = cache_store.load_shared_cache_entry(transients.CACHE_NAME)
        assert not cache_store.is_cache_valid(entry, CACHE_TTL_TRANSIENTS)

    def test_a_name_removed_during_the_download(self, tns, monkeypatch):
        """The list that arrives afterwards is not kept."""
        names = iter(['Club Orion', ''])
        monkeypatch.setattr(app_settings, 'get_tns_contact_name', lambda: next(names))
        transients.update(NOW)
        assert cache_store._transients_cache['data'] is None


class TestFind:
    """An object is found by any of the ways people write its name."""

    @pytest.mark.parametrize(
        'name', ['SN 2026ahvu', 'AT 2026ahvu', 'sn2026ahvu', ' SN-2026AHVU ', 'transient-2026ahvu']
    )
    def test_found(self, tns, name, monkeypatch):
        """An ``AT`` becomes an ``SN`` once it is confirmed: both names lead to it."""
        tns.whole = tns_list.file([tns_list.row('2026ahvu', name_prefix='SN', type='SN Ia')])
        transients.update(NOW)
        monkeypatch.setattr(transients, 'current', lambda now=None, real=transients.current: real(NOW))
        target = transients.find(name)
        assert (target.target_id, target.preferred_name, target.object_type) == (
            'transient-2026ahvu',
            'SN 2026ahvu',
            'Supernova',
        )
        assert target.size_arcmin is None and target.coordinates.ra_hours == 10.0

    @pytest.mark.parametrize('name', ['M 31', 'NGC 2026', '', None, 'SN 2026zzz', '2026ahvu'])
    def test_not_found(self, tns, name):
        """Names of other objects, and a transient that is not in the list."""
        assert transients.find(name) is None


def test_reading_while_the_list_changes(tns):
    """Requests read the list in several threads while the job replaces it: each one sees a whole list."""
    lists = {
        count: {
            **transients._EMPTY,
            'through': '2026-12-31',
            'objects': [
                {
                    'id': f'transient-{number}',
                    'kind': 'supernova',
                    'discovered': '2026-12-20T00:00+00:00',
                    'size': count,
                }
                for number in range(count)
            ],
        }
        for count in (3, 50)
    }
    transients._store(lists[3], time.time())
    start, errors = threading.Barrier(5), []

    def read():
        start.wait()
        for _ in range(200):
            objects = transients.current(NOW)['objects']
            if len(objects) not in lists or {item['size'] for item in objects} != {len(objects)}:
                errors.append(len(objects))

    threads = [threading.Thread(target=read) for _ in range(4)]
    for thread in threads:
        thread.start()
    start.wait()
    for turn in range(200):
        cache_store._transients_cache['data'] = lists[3 if turn % 2 else 50]
    for thread in threads:
        thread.join()
    assert errors == []


def test_days_are_utc_days():
    """The list follows the days of the TNS, whatever the timezone of the instance."""
    assert transients._age_days({'discovered': '2026-12-31T23:59+00:00'}, date(2027, 1, 1)) == 1
