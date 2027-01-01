"""The week outlook over HTTP: the coming nights from the cache, and the targets of one of them."""

import datetime
import time
from datetime import UTC
from zoneinfo import ZoneInfo

import pytest

from blueprints import weather as weather_blueprint
from cache import cache_store

LOCATION = {'id': 'week-site', 'name': 'Site', 'latitude': 43.93, 'longitude': 5.71, 'timezone': 'Europe/Paris'}


def _stored(now):
    """A stored outlook whose first night is already over."""
    nights = []
    for offset in range(-1, 7):
        start = now + datetime.timedelta(days=offset, hours=6)
        nights.append(
            {
                'date': start.date().isoformat(),
                'start': start.isoformat(),
                'end': (start + datetime.timedelta(hours=8)).isoformat(),
                'dark_hours': 8.0,
                'moonless_hours': 4.0,
                'available': True,
                'score': 9.0 if offset == 2 else 4.0,
                'verdict': 'clear',
            }
        )
    return {'timezone': 'Europe/Paris', 'generated_at': now.isoformat(), 'nights': nights}


@pytest.fixture
def location(monkeypatch):
    monkeypatch.setattr('utils.route_helpers.get_active_location', lambda _config, _user: dict(LOCATION))
    entry = cache_store.get_location_cache_entry('week_outlook', LOCATION['id'])
    monkeypatch.setitem(entry, 'data', None)
    monkeypatch.setitem(entry, 'timestamp', 0)
    return entry


class TestOutlook:
    def test_the_coming_nights_and_the_best_one(self, client_user, location):
        now = datetime.datetime.now(UTC)
        location.update(data=_stored(now), timestamp=time.time())
        body = client_user.get('/api/week-outlook').get_json()
        assert len(body['nights']) == 7
        assert body['best_date'] == body['nights'][2]['date']
        assert body['nights'][0]['confidence'] == 'forecast'

    def test_pending_until_the_first_calculation(self, client_user, location):
        response = client_user.get('/api/week-outlook')
        assert response.status_code == 202
        assert response.get_json()['status'] == 'pending'

    def test_an_error_is_not_detailed(self, client_user, location):
        location.update(data={'nights': ['broken']}, timestamp=time.time())
        response = client_user.get('/api/week-outlook')
        assert response.status_code == 500
        assert response.get_json() == {'error': 'Internal server error'}


class TestTargets:
    @pytest.fixture
    def asked(self, monkeypatch):
        """The nights whose targets were computed."""
        nights = []

        def _best(_location, night):
            nights.append(night)
            target = {
                'target_id': 'dso-1',
                'preferred_name': 'M 31',
                'astro_score': 0.9,
                'hourly_altitude': [1, 2, 3],
                'observation': {'max_altitude': 80.0, 'max_altitude_time': '20:15', 'azimuth': 12.0},
            }
            return {'date': night.isoformat(), 'night_start': 'a', 'night_end': 'b', 'targets': [target]}

        monkeypatch.setattr(weather_blueprint.night_targets, 'best_targets_for_night', _best)
        return nights

    def test_the_targets_of_a_night(self, client_user, location, asked):
        """Only what the detail of a night shows is sent."""
        night = datetime.datetime.now(ZoneInfo('Europe/Paris')).date() + datetime.timedelta(days=3)
        body = client_user.get(f'/api/week-outlook/{night}/targets').get_json()
        assert asked == [night]
        assert body['targets'][0]['preferred_name'] == 'M 31'
        assert body['targets'][0]['max_altitude_time'] == '20:15'
        assert 'hourly_altitude' not in body['targets'][0]
        assert 'observation' not in body['targets'][0]

    @pytest.mark.parametrize('offset', [-400, -2, 8, 4000])
    def test_a_night_outside_the_week_is_refused(self, client_user, location, asked, offset):
        """The calculation is only run for the nights the outlook shows."""
        night = datetime.datetime.now(ZoneInfo('Europe/Paris')).date() + datetime.timedelta(days=offset)
        assert client_user.get(f'/api/week-outlook/{night}/targets').status_code == 400
        assert asked == []

    @pytest.mark.parametrize('night', ['tomorrow', '2027-13-01', '2027-01-01T00:00', '..'])
    def test_a_malformed_date_is_refused(self, client_user, location, asked, night):
        assert client_user.get(f'/api/week-outlook/{night}/targets').status_code in (400, 404)
        assert asked == []

    def test_an_error_is_not_detailed(self, client_user, location, monkeypatch):
        def _fail(*_args):
            raise RuntimeError('secret path')

        monkeypatch.setattr(weather_blueprint.night_targets, 'best_targets_for_night', _fail)
        night = datetime.datetime.now(ZoneInfo('Europe/Paris')).date()
        response = client_user.get(f'/api/week-outlook/{night}/targets')
        assert response.status_code == 500
        assert response.get_json() == {'error': 'Internal server error'}


@pytest.mark.parametrize('path', ['/api/week-outlook', '/api/week-outlook/2027-01-04/targets'])
def test_the_outlook_needs_an_account(path):
    """It tells where the observer is: nothing of it goes to a visitor."""
    from app import app

    with app.test_client() as visitor:
        assert visitor.get(path).status_code == 401
