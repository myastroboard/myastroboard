"""The best targets of a night ahead are those SkyTonight itself would compute that night."""

import datetime
from datetime import UTC
from zoneinfo import ZoneInfo

import astropy.units as u
import numpy as np
import pytest
from astropy.coordinates import AltAz, EarthLocation, SkyCoord

from skytonight import night_targets
from skytonight.skytonight_calculator import (
    _compute_target_result,
    _MoonInfo,
    _sample_times,
    location_sqm,
    observing_settings,
)
from skytonight.skytonight_models import SkyTonightCoordinates, SkyTonightTarget

OHP = {
    'id': 'ohp',
    'latitude': 43.9308,
    'longitude': 5.7133,
    'elevation': 650,
    'timezone': 'Europe/Paris',
    'bortle': 4,
    'horizon_profile': [],
}
# Haute-Provence, a winter night with a crescent Moon
NIGHT = datetime.date(2027, 1, 4)
CONSTRAINTS = {
    'altitude_constraint_min': 30,
    'altitude_constraint_max': 80,
    'airmass_constraint': 2,
    'size_constraint_min': 1,
    'size_constraint_max': 300,
    'moon_separation_min': 45,
    'moon_separation_use_illumination': True,
    'fraction_of_time_observable_threshold': 0.5,
}


def _target(name, ra, dec, magnitude=8.0, size=10.0, category='deep_sky'):
    return SkyTonightTarget(
        target_id=f'dso-{name}',
        category=category,
        object_type='Galaxy',
        preferred_name=name,
        catalogue_names={'Messier': name} if name.startswith('M') else {'OpenNGC': name},
        coordinates=SkyTonightCoordinates(ra_hours=ra, dec_degrees=dec),
        magnitude=magnitude,
        size_arcmin=size,
    )


def _catalogue(count=400):
    """A sky of made-up objects, from pole to pole."""
    random = np.random.default_rng(7)
    return [
        _target(
            f'{"M" if index % 7 == 0 else "N"}{index}',
            float(random.uniform(0, 24)),
            float(np.degrees(np.arcsin(random.uniform(-1, 1)))),
            float(random.uniform(4, 14)),
            float(random.uniform(0.5, 60)),
        )
        for index in range(count)
    ]


@pytest.fixture
def catalogue(monkeypatch):
    """Serve a made-up catalogue and default settings; returns the (mutable) list of its targets."""
    targets = _catalogue()
    config = {'skytonight': {'constraints': dict(CONSTRAINTS)}}
    monkeypatch.setattr(night_targets, 'load_targets_dataset', lambda: {'targets': targets, 'file_mtime_ns': 1})
    monkeypatch.setattr(night_targets, 'load_config', lambda: config)
    night_targets.clear_cache()
    yield targets
    night_targets.clear_cache()


def _full_run(targets, result, location=OHP):
    """What the nightly calculation gives for the same night: astropy AltAz for every target."""
    start, end = (datetime.datetime.fromisoformat(result[key]) for key in ('night_start', 'night_end'))
    site = EarthLocation(
        lat=location['latitude'] * u.deg, lon=location['longitude'] * u.deg, height=location['elevation'] * u.m
    )
    times = _sample_times(start, end)
    coordinates = SkyCoord(
        ra=[t.coordinates.ra_hours for t in targets] * u.hourangle,
        dec=[t.coordinates.dec_degrees for t in targets] * u.deg,
    )
    altitude, azimuth = np.empty((len(targets), len(times))), np.empty((len(targets), len(times)))
    for step, moment in enumerate(times):
        altaz = coordinates.transform_to(AltAz(obstime=moment, location=site))
        altitude[:, step], azimuth[:, step] = altaz.alt.deg, altaz.az.deg
    moon = _MoonInfo(times, site)
    constraints, name_order = observing_settings({'skytonight': {'constraints': dict(CONSTRAINTS)}}, location)
    rows = [
        _compute_target_result(
            target=target,
            times=times,
            altaz_values=altitude[index],
            location=site,
            moon=moon,
            constraints=constraints,
            night_start=start,
            night_end=end,
            lat=location['latitude'],
            lon=location['longitude'],
            az_values=azimuth[index],
            lst_hours=np.asarray(times.sidereal_time('apparent', longitude=site.lon).hour),
            times_local=[moment.astimezone(start.tzinfo) for moment in times.to_datetime(timezone=UTC)],
            preferred_name_order=name_order,
            sqm=location_sqm(location),
        )
        for index, target in enumerate(targets)
    ]
    return sorted((row for row in rows if row is not None), key=lambda row: -row['astro_score'])


@pytest.mark.parametrize(
    'horizon',
    [[], [{'az': 0, 'alt': 20}, {'az': 90, 'alt': 50}, {'az': 180, 'alt': 35}, {'az': 270, 'alt': 45}]],
    ids=['open horizon', 'custom horizon'],
)
def test_the_best_targets_are_those_of_a_full_calculation(catalogue, horizon):
    """Same targets, same scores, same order, same times as the nightly run for that date."""
    location = {**OHP, 'horizon_profile': horizon}
    result = night_targets.best_targets_for_night(location, NIGHT)
    expected = _full_run(catalogue, result, location)[: night_targets.MAX_TARGETS]
    assert len(expected) == night_targets.MAX_TARGETS
    for ours, theirs in zip(result['targets'], expected, strict=True):
        assert ours['target_id'] == theirs['target_id']
        assert ours['astro_score'] == pytest.approx(theirs['astro_score'], abs=2e-4)
        assert ours['observation']['max_altitude'] == pytest.approx(theirs['observation']['max_altitude'], abs=0.1)
        for key in ('max_altitude_time', 'rise_time', 'set_time', 'observable_hours'):
            assert ours['observation'][key] == theirs['observation'][key]


def test_the_night_asked_for_is_the_one_computed(catalogue):
    """Three months later other targets come first."""
    winter = night_targets.best_targets_for_night(OHP, NIGHT)
    spring = night_targets.best_targets_for_night(OHP, datetime.date(2027, 4, 4))
    assert winter['night_start'].startswith('2027-01-04T18')
    assert spring['night_start'].startswith('2027-04-04T2')
    assert [t['target_id'] for t in winter['targets']] != [t['target_id'] for t in spring['targets']]


def test_only_deep_sky_targets_inside_the_size_limits(catalogue):
    """A comet moves from one night to the next; a size outside the limits is refused as in SkyTonight."""
    catalogue[:] = [
        _target('M1', 5.0, 45.0, size=10.0),
        _target('M2', 5.0, 45.0, size=400.0),
        _target('M3', 5.0, 45.0, size=0.2),
        _target('M4', 5.0, 45.0, size=None),
        _target('M5', 5.0, 45.0, category='comets'),
    ]
    found = {target['target_id'] for target in night_targets.best_targets_for_night(OHP, NIGHT)['targets']}
    assert found == {'dso-M1', 'dso-M4'}


def test_the_night_in_progress_lasts_until_its_end():
    """After midnight it is still the night of the day before; once it is over, the coming one."""
    paris = ZoneInfo('Europe/Paris')
    evening = datetime.datetime(2027, 1, 4, 21, tzinfo=paris)
    assert night_targets.current_night_date(OHP, evening) == NIGHT
    assert night_targets.current_night_date(OHP, evening + datetime.timedelta(hours=7)) == NIGHT
    assert night_targets.current_night_date(OHP, evening + datetime.timedelta(hours=14)) == datetime.date(2027, 1, 5)


def test_the_night_of_a_day():
    """From one nautical twilight to the other, with the limits of the place; none in a white night."""
    config = {'skytonight': {'constraints': CONSTRAINTS}}
    night = night_targets.night_of(OHP, NIGHT, config)
    assert night is not None
    assert night.start.hour == 18 and night.end.hour == 7
    assert night.times_local[0] == night.start.replace(microsecond=0) and night.times_local[-1] <= night.end
    assert night.constraints['altitude_constraint_min'] == 30
    assert night_targets.night_of(OHP | {'latitude': 69.6}, datetime.date(2027, 6, 21), config) is None


def test_no_targets_without_a_nautical_night(catalogue):
    """Under the midnight sun SkyTonight has nothing to show either."""
    tromso = {**OHP, 'latitude': 69.65, 'longitude': 18.96, 'timezone': 'Europe/Oslo'}
    result = night_targets.best_targets_for_night(tromso, datetime.date(2027, 6, 21))
    assert result == {'date': '2027-06-21', 'night_start': None, 'night_end': None, 'targets': []}


def test_an_empty_catalogue(catalogue):
    catalogue.clear()
    assert night_targets.best_targets_for_night(OHP, NIGHT)['targets'] == []


def test_a_night_is_computed_once_until_the_place_changes(catalogue, monkeypatch):
    """Opening the same night again costs nothing; moving the preset gives the sky of its new position."""
    calls = []
    compute = night_targets._compute
    monkeypatch.setattr(
        night_targets, '_compute', lambda location, *args: calls.append(location) or compute(location, *args)
    )
    first = night_targets.best_targets_for_night(OHP, NIGHT)
    assert night_targets.best_targets_for_night(dict(OHP), NIGHT) is first
    assert len(calls) == 1
    night_targets.best_targets_for_night({**OHP, 'latitude': -24.6}, NIGHT)
    assert len(calls) == 2
