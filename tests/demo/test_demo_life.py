"""Tests for demo/demo_life.py: the seeded demo account and its nightly plans and logs."""

import io
import json
import os
import sys
import types
from datetime import UTC, date, datetime, timedelta, timezone

import pytest

if 'psutil' not in sys.modules:
    sys.modules['psutil'] = types.ModuleType('psutil')

from PIL import Image

import app  # noqa: F401 - loads the backend path and the app factory
from demo import demo_life
from equipment import equipment_profiles
from observation import astrodex, imaging_projects, observation_sessions, plan_my_night, wishlist
from skytonight.skytonight_models import SkyTonightCoordinates, SkyTonightTarget
from utils.auth import user_manager
from utils.repo_config import get_install_default_location, load_config, save_config

# name -> (type, constellation, ra_hours, dec_degrees, size_arcmin)
_FAKE_TARGETS = {
    'M31': ('Galaxy', 'And', 0.71, 41.27, 190.0),
    'M42': ('Nebula', 'Ori', 5.59, -5.39, 85.0),
    'M45': ('Open Cluster', 'Tau', 3.79, 24.12, 110.0),
    'NGC 7000': ('Emission Nebula', 'Cyg', 20.98, 44.33, 120.0),
    'M13': ('Globular Cluster', 'Her', 16.69, 36.46, 20.0),
    'M27': ('Planetary Nebula', 'Vul', 19.99, 22.72, 8.0),
    'M51': ('Galaxy', 'CVn', 13.50, 47.20, 11.0),
    'M8': ('Emission Nebula', 'Sgr', 18.06, -24.38, 45.0),
    'M33': ('Galaxy', 'Tri', 1.56, 30.66, 70.0),
    'IC 1805': ('Emission Nebula', 'Cas', 2.55, 61.45, 60.0),
    'NGC 2237': ('Emission Nebula', 'Mon', 6.53, 5.0, 80.0),
    'M101': ('Galaxy', 'UMa', 14.05, 54.35, 28.0),
}


def _fake_find_target(name):
    spec = _FAKE_TARGETS.get(name)
    if spec is None:
        return None
    object_type, constellation, ra, dec, size = spec
    catalogue = 'Messier' if name.startswith('M') else ('OpenIC' if name.startswith('IC') else 'OpenNGC')
    return SkyTonightTarget(
        target_id=f'dso-{name.lower().replace(" ", "")}',
        category='deep_sky',
        object_type=object_type,
        preferred_name=name,
        catalogue_names={catalogue: name},
        constellation=constellation,
        size_arcmin=size,
        coordinates=SkyTonightCoordinates(ra_hours=ra, dec_degrees=dec),
    )


def _fake_download(ra, dec, size_deg, size_px, local_path, label, timeout=None):
    buffer = io.BytesIO()
    Image.new('RGB', (16, 16), (10, 20, 40)).save(buffer, format='JPEG')
    with open(local_path, 'wb') as handle:
        handle.write(buffer.getvalue())
    return True


@pytest.fixture
def demo_env(monkeypatch, tmp_path):
    """Demo mode on, a fake target dataset, survey images written locally, results in tmp."""
    monkeypatch.setenv('DEMO_MODE', 'true')
    monkeypatch.delenv('DEMO_USERNAME', raising=False)
    monkeypatch.setattr(demo_life.skytonight_targets, 'find_target', _fake_find_target)
    monkeypatch.setattr(demo_life, 'download_dss_image', _fake_download)
    images = tmp_path / 'images'
    monkeypatch.setattr(astrodex, 'ASTRODEX_IMAGES_DIR', str(images))
    monkeypatch.setattr(astrodex, 'ensure_astrodex_directories', lambda: images.mkdir(exist_ok=True))
    results = tmp_path / 'dso_results.json'
    monkeypatch.setattr(demo_life, 'get_dso_results_file', lambda location_id=None: str(results))
    return results


def _row(name, score, size, hours=6.0, object_type=None):
    spec = _FAKE_TARGETS.get(name, ('Galaxy', 'And', 1.0, 40.0, size))
    return {
        'target_id': f'dso-{name.lower().replace(" ", "")}',
        'preferred_name': name,
        'catalogue_names': {'OpenNGC': name},
        'object_type': object_type or spec[0],
        'constellation': spec[1],
        'magnitude': 8.0,
        'size_arcmin': size,
        'coordinates': {'ra_hours': spec[2], 'dec_degrees': spec[3]},
        'observation': {'observable_hours': hours},
        'astro_score': score,
        'difficulty': 'beginner',
    }


def _write_results(path, night_start, rows):
    night_end = night_start + timedelta(hours=11)
    path.write_text(
        json.dumps(
            {
                'metadata': {
                    'night_found': True,
                    'night_start': night_start.isoformat(),
                    'night_end': night_end.isoformat(),
                    'night_hours': 11.0,
                    'location_id': 'loc-demo',
                    'location_name': 'Observatoire de Haute-Provence',
                },
                'deep_sky': rows,
            }
        ),
        encoding='utf-8',
    )


def _night_rows():
    """Rows that fit each setup: small ones for the refractor, larger ones for the Seestar."""
    return [
        _row('NGC 891', 0.95, 13.0),
        _row('NGC 6946', 0.93, 11.0),
        _row('NGC 2403', 0.90, 21.0),
        _row('NGC 7293', 0.92, 16.0),
        _row('IC 1396', 0.88, 30.0),
        _row('NGC 281', 0.86, 35.0),
        _row('M38', 0.85, 21.0),
        _row('Jupiter', 0.99, 0.6, object_type='Planet'),
    ]


def _demo_user():
    return user_manager.get_user_by_username('demo')


# ---------------------------------------------------------------------------
# Location
# ---------------------------------------------------------------------------


def test_apply_demo_location_sets_the_observatory_on_a_fresh_install():
    """A fresh install (no location configured yet) gets the demo observatory."""
    config = load_config()
    config['location_configured'] = False
    save_config(config)

    assert demo_life.apply_demo_location() is True
    config = load_config()
    preset = get_install_default_location(config)
    assert preset['name'] == 'Observatoire de Haute-Provence'
    assert preset['latitude'] == pytest.approx(43.9308)
    assert config['location_configured'] is True


def test_apply_demo_location_leaves_a_configured_install_alone():
    """An admin's own location is never overwritten."""
    config = load_config()
    config['location_configured'] = True
    before = dict(get_install_default_location(config))
    save_config(config)

    assert demo_life.apply_demo_location() is False
    assert get_install_default_location(load_config())['name'] == before['name']


# ---------------------------------------------------------------------------
# Target choice
# ---------------------------------------------------------------------------


def test_field_of_view_accounts_for_the_reducer():
    """The refractor's 0.85x reducer widens its field compared with the bare focal length."""
    smart = demo_life.field_of_view_deg(demo_life._setup_by_key('smart'))
    refractor = demo_life.field_of_view_deg(demo_life._setup_by_key('refractor'))
    # The Seestar records in portrait: 3.2 x 5.6 mm behind 250 mm, narrow across and tall.
    assert smart == (pytest.approx(0.7334, abs=1e-4), pytest.approx(1.2834, abs=1e-4))
    assert refractor[0] == pytest.approx(1.2706, abs=1e-4)  # 11.31 mm behind 510 mm


def test_pick_targets_keeps_fitting_observable_unknown_targets_by_score():
    """Too small, too large, too briefly visible, moving or excluded targets are skipped."""
    setup = demo_life._setup_by_key('refractor')  # short side about 76 arcmin
    rows = [
        _row('Tiny', 0.99, 2.0),
        _row('Huge', 0.98, 200.0),
        _row('Brief', 0.97, 20.0, hours=1.0),
        _row('Jupiter', 0.96, 20.0, object_type='Planet'),
        _row('Captured', 0.95, 20.0),
        _row('Third', 0.70, 20.0),
        _row('First', 0.90, 20.0),
        _row('Second', 0.80, 20.0),
        _row('Fourth', 0.60, 20.0),
        {'preferred_name': 'No size', 'astro_score': 0.99},
    ]
    picks = demo_life.pick_targets(rows, setup, exclude={'captured'})
    assert [row['preferred_name'] for row in picks] == ['First', 'Second', 'Third']


def test_acquisition_and_rating_are_stable_and_bounded():
    """The illustrative figures repeat for a target and stay within the planned time."""
    setup = demo_life._setup_by_key('refractor')
    frames, minutes = demo_life._acquisition(setup, 'M51', 120)
    assert (frames, minutes) == demo_life._acquisition(setup, 'M51', 120)
    assert 0.7 * 120 - 3 <= minutes <= 0.96 * 120
    assert frames == int(minutes * 60 // 180)
    assert demo_life._acquisition(setup, 'M51', 'not a number') == demo_life._acquisition(setup, 'M51', None)
    assert demo_life._rating('M51') in (3.5, 4.0, 4.5, 5.0)


# ---------------------------------------------------------------------------
# Seed
# ---------------------------------------------------------------------------


def test_run_once_seeds_an_empty_demo_account(demo_env):
    """Equipment, an Astrodex with a picture per target, and a wishlist; no plan without results."""
    demo_life.run_once(today=date(2026, 11, 11))
    user = _demo_user()
    combinations = equipment_profiles.load_user_combinations(user.user_id)['items']
    assert {item['name'] for item in combinations} == {
        demo_life._combination_name(setup) for setup in demo_life.DEMO_SETUPS
    }

    items = astrodex.load_user_astrodex(user.user_id, user.username)['items']
    assert len(items) == len(demo_life.DEMO_ASTRODEX_SEED)
    for item in items:
        assert item['type'] != 'Unknown'
        assert len(item['pictures']) == 1
        picture = item['pictures'][0]
        assert picture['notes'] == demo_life.DEMO_PICTURE_NOTE
        assert picture['frames'] > 0
        assert os.path.isfile(os.path.join(astrodex.ASTRODEX_IMAGES_DIR, picture['filename']))
        assert picture['filename'].startswith(f'{user.user_id}_')

    names = {item['name'] for item in wishlist.load_user_wishlist(user.user_id, user.username)['items']}
    assert names == set(demo_life.DEMO_WISHLIST_SEED)
    assert plan_my_night.load_user_plan(user.user_id, user.username, combinations[0]['id']).get('plan') is None


def test_run_once_does_not_seed_twice(demo_env):
    """A second check leaves an already seeded account as it is."""
    demo_life.run_once()
    demo_life.run_once()
    user = _demo_user()
    assert len(astrodex.load_user_astrodex(user.user_id, user.username)['items']) == len(demo_life.DEMO_ASTRODEX_SEED)
    assert len(equipment_profiles.load_user_combinations(user.user_id)['items']) == len(demo_life.DEMO_SETUPS)


def test_run_once_leaves_a_hand_prepared_account_alone(demo_env):
    """An account with its own equipment (none matching the demo setups) gets no generated data."""
    user = user_manager.create_user('demo', 'prepared', 'user')
    telescope = equipment_profiles.create_telescope(
        user.user_id, {'name': 'Mine', 'telescope_type': 'refractor', 'aperture_mm': 100, 'focal_length_mm': 700}
    )
    equipment_profiles.create_combination(user.user_id, {'name': 'My rig', 'telescope_id': telescope['id']})
    _write_results(demo_env, datetime.now(UTC) + timedelta(hours=2), _night_rows())

    demo_life.run_once()
    assert astrodex.load_user_astrodex(user.user_id, user.username)['items'] == []
    assert len(equipment_profiles.load_user_combinations(user.user_id)['items']) == 1


def test_seed_skips_targets_without_a_survey_image(demo_env, monkeypatch):
    """When no survey server answers, the item is still added, without a picture."""
    monkeypatch.setattr(demo_life, 'download_dss_image', lambda *args, **kwargs: False)
    demo_life.run_once()
    user = _demo_user()
    items = astrodex.load_user_astrodex(user.user_id, user.username)['items']
    assert items and all(item['pictures'] == [] for item in items)


def test_seed_skips_unknown_targets(demo_env, monkeypatch):
    """A seed target missing from the dataset is skipped, the others are added."""
    monkeypatch.setattr(
        demo_life.skytonight_targets, 'find_target', lambda name: None if name == 'M42' else _fake_find_target(name)
    )
    demo_life.run_once()
    user = _demo_user()
    names = {item['name'] for item in astrodex.load_user_astrodex(user.user_id, user.username)['items']}
    assert 'M42' not in names
    assert len(names) == len(demo_life.DEMO_ASTRODEX_SEED) - 1


# ---------------------------------------------------------------------------
# Every night
# ---------------------------------------------------------------------------


def _plans(user):
    combinations = equipment_profiles.load_user_combinations(user.user_id)['items']
    return {
        item['name']: plan_my_night.load_user_plan(user.user_id, user.username, item['id']).get('plan')
        for item in combinations
    }


def test_tonight_gets_one_plan_per_setup_from_the_results(demo_env):
    """Each setup gets a plan for tonight, with fitting targets, and no target twice."""
    night_start = datetime.now(UTC) + timedelta(hours=2)
    _write_results(demo_env, night_start, _night_rows())
    demo_life.run_once()

    plans = _plans(_demo_user())
    assert all(plan is not None for plan in plans.values())
    all_names = []
    for plan in plans.values():
        assert plan['plan_date'] == plan_my_night.plan_date_for(night_start)
        assert 1 <= len(plan['entries']) <= 3
        assert all(entry['name'] != 'Jupiter' for entry in plan['entries'])
        all_names += [entry['name'] for entry in plan['entries']]
    assert len(all_names) == len(set(all_names))


def test_tonight_plans_are_not_rebuilt_on_the_same_night(demo_env):
    """A second check on the same night keeps the plans untouched."""
    _write_results(demo_env, datetime.now(UTC) + timedelta(hours=2), _night_rows())
    demo_life.run_once()
    first = _plans(_demo_user())
    demo_life.run_once()
    assert _plans(_demo_user()) == first


def test_a_night_written_in_another_offset_keeps_its_plans(demo_env):
    """A night whose written date is not the server's local date is still the night of its plans."""
    start = datetime.now(UTC) + timedelta(hours=2)
    server_date = start.astimezone().date()
    # 26 hours apart, the two offsets never both show the server's date.
    written = next(
        start.astimezone(timezone(timedelta(hours=hours)))
        for hours in (14, -12)
        if start.astimezone(timezone(timedelta(hours=hours))).date() != server_date
    )
    _write_results(demo_env, written, _night_rows())
    demo_life.run_once()
    user = _demo_user()
    first = _plans(user)

    demo_life.run_once()

    assert _plans(user) == first
    assert observation_sessions.get_user_sessions(user.user_id) == []
    assert all(plan['plan_date'] == server_date.isoformat() for plan in first.values())


def test_next_night_logs_the_previous_plan_and_plans_again(demo_env):
    """The finished plan becomes a logged session, its best target joins the Astrodex."""
    first_night = datetime.now(UTC) + timedelta(hours=2)
    _write_results(demo_env, first_night, _night_rows())
    demo_life.run_once()
    user = _demo_user()
    first_plans = _plans(user)
    planned = {entry['name'] for plan in first_plans.values() for entry in plan['entries']}

    _write_results(demo_env, first_night + timedelta(days=1), _night_rows() + [_row('NGC 7331', 0.94, 10.0)])
    demo_life.run_once()

    sessions = observation_sessions.get_user_sessions(user.user_id)
    assert len(sessions) == len(demo_life.DEMO_SETUPS)
    for session in sessions:
        assert session['notes'] == demo_life.DEMO_SESSION_NOTE
        assert session['entries']
        assert all(entry['frame_count'] > 0 and entry['integration_minutes'] > 0 for entry in session['entries'])
        assert any(entry.get('astrodex_item_id') for entry in session['entries'])

    astrodex_names = {item['name'] for item in astrodex.load_user_astrodex(user.user_id, user.username)['items']}
    assert len(astrodex_names & planned) == len(demo_life.DEMO_SETUPS)

    for plan in _plans(user).values():
        assert plan['plan_date'] == plan_my_night.plan_date_for(first_night + timedelta(days=1))
        assert not {entry['name'] for entry in plan['entries']} & astrodex_names


def test_constellations_are_stored_as_full_names(demo_env):
    """The Astrodex keeps the form's lowercase full name, plans and logs the full name the UI translates."""
    first_night = datetime.now(UTC) + timedelta(hours=2)
    _write_results(demo_env, first_night, _night_rows())
    demo_life.run_once(today=date(2026, 11, 11))
    user = _demo_user()

    by_name = {item['name']: item for item in astrodex.load_user_astrodex(user.user_id, user.username)['items']}
    assert by_name['M31']['constellation'] == 'andromeda'
    assert by_name['M51']['constellation'] == 'canes venatici'
    for plan in _plans(user).values():
        assert all(entry['constellation'] == 'Andromeda' for entry in plan['entries'])

    _write_results(demo_env, first_night + timedelta(days=1), _night_rows())
    demo_life.run_once()
    for session in observation_sessions.get_user_sessions(user.user_id):
        assert all(entry['constellation'] == 'Andromeda' for entry in session['entries'])
    logged = [
        item
        for item in astrodex.load_user_astrodex(user.user_id, user.username)['items']
        if item['name'] not in _FAKE_TARGETS
    ]
    assert logged and all(item['constellation'] == 'andromeda' for item in logged)


def test_a_check_expands_constellations_stored_as_abbreviations(demo_env):
    """Records written before the fix (IAU abbreviations) are expanded by the next check."""
    demo_life.run_once()
    user = _demo_user()
    item = astrodex.load_user_astrodex(user.user_id, user.username)['items'][0]
    astrodex.update_astrodex_item(user.user_id, item['id'], {'constellation': 'Ori'})
    # Recent, as the same check deletes the nights older than DEMO_HISTORY_DAYS
    recent = (date.today() - timedelta(days=5)).isoformat()
    session = observation_sessions.create_session(user.user_id, user.username, {'date': recent})
    data = observation_sessions.load_user_sessions(user.user_id, user.username)
    stored = next(s for s in data['sessions'] if s['id'] == session['id'])
    stored['entries'] = [{'id': 'e1', 'name': 'NGC 891', 'constellation': 'And'}]
    observation_sessions.save_user_sessions(user.user_id, data, username=user.username)

    demo_life.run_once()

    assert astrodex.get_astrodex_item(user.user_id, item['id'])['constellation'] == 'orion'
    sessions = observation_sessions.load_user_sessions(user.user_id, user.username)['sessions']
    entry = next(s for s in sessions if s['id'] == session['id'])['entries'][0]
    assert entry['constellation'] == 'Andromeda'


def test_seed_pictures_missing_after_an_outage_are_retried_a_few_per_check(demo_env, monkeypatch):
    """Seeded items left without a picture get it on later checks, three per check."""
    monkeypatch.setattr(demo_life, 'download_dss_image', lambda *args, **kwargs: False)
    demo_life.run_once(today=date(2026, 11, 11))
    monkeypatch.setattr(demo_life, 'download_dss_image', _fake_download)
    user = _demo_user()

    def with_picture():
        items = astrodex.load_user_astrodex(user.user_id, user.username)['items']
        return [item for item in items if item['pictures']]

    demo_life.run_once()
    assert len(with_picture()) == demo_life._PICTURE_RETRIES_PER_CHECK
    for _ in range(len(demo_life.DEMO_ASTRODEX_SEED)):
        demo_life.run_once()
    items = with_picture()
    assert len(items) == len(demo_life.DEMO_ASTRODEX_SEED)
    m31 = next(item for item in items if item['name'] == 'M31')
    picture = m31['pictures'][0]
    assert picture['notes'] == demo_life.DEMO_PICTURE_NOTE
    assert picture['device'] == demo_life._combination_name(demo_life._setup_by_key('smart'))
    assert picture['date'] == demo_life._seed_date(date.fromisoformat(m31['created_at'][:10]), 0).isoformat()
    frames, _ = demo_life._acquisition(demo_life._setup_by_key('smart'), 'M31', 90)
    assert picture['frames'] == frames


def test_retry_stops_at_the_first_failed_download(demo_env, monkeypatch):
    """While the survey servers stay down, a check makes one attempt, not one per item."""
    calls = []

    def failing(*args, **kwargs):
        calls.append(args)
        return False

    monkeypatch.setattr(demo_life, 'download_dss_image', failing)
    demo_life.run_once()
    calls.clear()
    demo_life.run_once()
    assert len(calls) == 1


def test_logged_picture_missing_after_an_outage_is_retried_and_linked(demo_env, monkeypatch):
    """An item added from a logged night gets its picture later, linked back to the log entry."""
    first_night = datetime.now(UTC) + timedelta(hours=2)
    _write_results(demo_env, first_night, _night_rows())
    demo_life.run_once()
    monkeypatch.setattr(demo_life, 'download_dss_image', lambda *args, **kwargs: False)
    _write_results(demo_env, first_night + timedelta(days=1), _night_rows())
    demo_life.run_once()
    monkeypatch.setattr(demo_life, 'download_dss_image', _fake_download)
    user = _demo_user()

    demo_life.run_once()

    for session in observation_sessions.get_user_sessions(user.user_id):
        entry = next(entry for entry in session['entries'] if entry.get('astrodex_item_id'))
        item = astrodex.get_astrodex_item(user.user_id, entry['astrodex_item_id'])
        assert len(item['pictures']) == 1
        assert entry['astrodex_picture_id'] == item['pictures'][0]['id']
        assert item['pictures'][0]['date'] == observation_sessions.session_date_range(session)[0]


def test_picture_retry_skips_items_it_cannot_place(demo_env, monkeypatch):
    """An item that is neither a seed nor from a logged night is left alone."""
    demo_life.run_once()
    user = _demo_user()
    astrodex.create_astrodex_item(user.user_id, {'name': 'Hand added', 'type': 'Galaxy'}, username=user.username)
    calls = []
    monkeypatch.setattr(demo_life, 'download_dss_image', lambda *args, **kwargs: calls.append(args) or False)
    demo_life.run_once()
    assert calls == []


def test_no_results_means_no_plan_yet(demo_env):
    """Without tonight's SkyTonight results, the plans wait for the next check."""
    demo_env.write_text(json.dumps({'metadata': {'night_found': False}, 'deep_sky': []}), encoding='utf-8')
    demo_life.run_once()
    assert all(plan is None for plan in _plans(_demo_user()).values())


def test_run_safely_logs_instead_of_raising(demo_env, monkeypatch):
    """A failure in the background check never escapes the thread."""

    def explode(today=None):
        raise RuntimeError('boom')

    monkeypatch.setattr(demo_life, 'run_once', explode)
    demo_life.run_safely()


def test_run_once_stops_without_a_demo_account(demo_env, monkeypatch):
    """When the demo account cannot be created, there is nothing to do."""
    monkeypatch.setattr(demo_life.demo_mode, 'get_or_create_demo_user', lambda um: None)
    demo_life.run_once()
    assert user_manager.get_user_by_username('demo') is None


def test_start_runs_one_loop_per_process(monkeypatch):
    """Starting twice keeps a single background loop."""
    calls = []
    monkeypatch.setattr(demo_life, '_loop', lambda: calls.append(1) or demo_life._stop.wait(5))
    monkeypatch.setattr(demo_life, '_worker', None)
    demo_life._stop.clear()
    try:
        demo_life.start()
        demo_life.start()
    finally:
        demo_life.stop()
        demo_life._worker.join(timeout=5)
        demo_life._stop.clear()
    assert calls == [1]


def test_run_once_waits_for_the_target_dataset(demo_env, monkeypatch):
    """On a fresh install, nothing is created before the target dataset exists."""
    monkeypatch.setattr(demo_life.skytonight_targets, 'find_target', lambda name: None)
    demo_life.run_once()
    assert user_manager.get_user_by_username('demo') is None


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------


class _User:
    user_id = 'u-demo'
    username = 'demo'


def test_apply_demo_location_needs_an_install_location_with_an_id(monkeypatch):
    """Without an install location preset carrying an id, nothing is changed."""
    config = load_config()
    config['location_configured'] = False
    save_config(config)
    monkeypatch.setattr(demo_life, 'get_install_default_location', lambda config: {'name': 'No id'})

    assert demo_life.apply_demo_location() is False
    assert load_config()['location_configured'] is False


def test_ensure_equipment_skips_a_setup_whose_equipment_cannot_be_created(monkeypatch):
    """A telescope the store refuses leaves that setup out, the others are kept."""
    monkeypatch.setattr(demo_life.equipment_profiles, 'load_user_combinations', lambda user_id: {'items': []})
    monkeypatch.setattr(
        demo_life.equipment_profiles,
        'create_telescope',
        lambda user_id, data: None if data['name'] == 'Seestar S50' else {'id': 't-' + data['name']},
    )
    monkeypatch.setattr(demo_life.equipment_profiles, 'create_camera', lambda user_id, data: {'id': 'c'})
    monkeypatch.setattr(demo_life.equipment_profiles, 'create_combination', lambda user_id, data: {'id': 'k'})

    assert demo_life._ensure_equipment(_User()) == {'refractor': {'id': 'k'}}


def test_ensure_equipment_drops_a_combination_the_store_refuses(monkeypatch):
    """A combination that cannot be saved is not returned."""
    monkeypatch.setattr(demo_life.equipment_profiles, 'load_user_combinations', lambda user_id: {'items': []})
    monkeypatch.setattr(demo_life.equipment_profiles, 'create_telescope', lambda user_id, data: {'id': 't'})
    monkeypatch.setattr(demo_life.equipment_profiles, 'create_camera', lambda user_id, data: {'id': 'c'})
    monkeypatch.setattr(demo_life.equipment_profiles, 'create_combination', lambda user_id, data: None)

    assert demo_life._ensure_equipment(_User()) == {}


def test_catalogue_of_falls_back_to_the_first_catalogue_then_to_nothing():
    """The preferred name's catalogue wins; otherwise the first one; no names gives an empty string."""
    names = {'OpenNGC': 'NGC 224', 'Messier': 'M31'}
    assert demo_life._catalogue_of(names, 'M31') == 'Messier'
    assert demo_life._catalogue_of(names, 'Andromeda') == 'OpenNGC'
    assert demo_life._catalogue_of({}, 'M31') == ''
    assert demo_life._catalogue_of(None, 'M31') == ''


def test_seed_wishlist_skips_unknown_targets_and_adds_nothing_when_none_is_known(monkeypatch):
    """Unknown wishlist targets are skipped; with none known, the wishlist is not touched."""
    added = []
    monkeypatch.setattr(demo_life.wishlist, 'add_targets', lambda user_id, username, targets: added.append(targets))
    monkeypatch.setattr(
        demo_life.skytonight_targets, 'find_target', lambda name: _fake_find_target(name) if name == 'M33' else None
    )
    demo_life._seed_wishlist(_User())
    assert [[target['name'] for target in batch] for batch in added] == [['M33']]

    added.clear()
    monkeypatch.setattr(demo_life.skytonight_targets, 'find_target', lambda name: None)
    demo_life._seed_wishlist(_User())
    assert added == []


def _tonight(monkeypatch, night_date='2026-11-12'):
    metadata = {'night_start': f'{night_date}T18:00:00+00:00', 'night_end': f'{night_date}T23:00:00+00:00'}
    monkeypatch.setattr(demo_life, '_load_tonight', lambda: (metadata, []))
    monkeypatch.setattr(demo_life.astrodex, 'load_user_astrodex', lambda user_id, username: {'items': []})
    return metadata


def test_refresh_tonight_skips_a_setup_without_its_combination(monkeypatch):
    """Only the setups that have a combination are planned."""
    _tonight(monkeypatch)
    seen = []
    monkeypatch.setattr(
        demo_life.plan_my_night,
        'load_user_plan',
        lambda user_id, username, combination_id: seen.append(combination_id) or {'plan': None},
    )
    monkeypatch.setattr(demo_life, 'pick_targets', lambda rows, setup, exclude: [])

    demo_life.refresh_tonight(_User(), {'refractor': {'id': 'k-refractor'}})

    assert seen == ['k-refractor']


def test_refresh_tonight_clears_an_empty_old_plan_without_logging_it(monkeypatch):
    """An old plan with no entries is cleared, never logged; no fitting target means no new plan."""
    _tonight(monkeypatch)
    monkeypatch.setattr(
        demo_life.plan_my_night,
        'load_user_plan',
        lambda user_id, username, combination_id: {'plan': {'plan_date': '2026-11-11', 'entries': []}},
    )
    cleared, logged, built = [], [], []
    monkeypatch.setattr(
        demo_life.plan_my_night, 'clear_plan', lambda user_id, username, combination_id: cleared.append(combination_id)
    )
    monkeypatch.setattr(demo_life, '_log_plan', lambda *args: logged.append(args))
    monkeypatch.setattr(demo_life, '_build_plan', lambda *args: built.append(args))
    monkeypatch.setattr(demo_life, 'pick_targets', lambda rows, setup, exclude: [])

    demo_life.refresh_tonight(_User(), {'smart': {'id': 'k-smart'}})

    assert cleared == ['k-smart']
    assert logged == []
    assert built == []


def test_refresh_tonight_does_not_log_a_plan_dated_tonight_or_later(monkeypatch):
    """A plan with entries but not older than tonight (clock moved back) is cleared, not logged."""
    _tonight(monkeypatch, night_date='2026-11-12')
    monkeypatch.setattr(
        demo_life.plan_my_night,
        'load_user_plan',
        lambda user_id, username, combination_id: {'plan': {'plan_date': '2026-11-13', 'entries': [{'name': 'M1'}]}},
    )
    logged = []
    monkeypatch.setattr(demo_life.plan_my_night, 'clear_plan', lambda *args, **kwargs: None)
    monkeypatch.setattr(demo_life, '_log_plan', lambda *args: logged.append(args))
    monkeypatch.setattr(demo_life, 'pick_targets', lambda rows, setup, exclude: [])

    demo_life.refresh_tonight(_User(), {'smart': {'id': 'k-smart'}})

    assert logged == []


def test_build_plan_keeps_the_added_order_when_the_optimizer_has_none(monkeypatch):
    """No optimized order: the plan is left in the order the targets were added."""
    added, applied = [], []
    monkeypatch.setattr(demo_life.plan_my_night, 'create_or_add_target', lambda **kwargs: added.append(kwargs))
    monkeypatch.setattr(demo_life.plan_my_night, 'compute_optimized_schedule', lambda *args: {'order': []})
    monkeypatch.setattr(demo_life.plan_my_night, 'apply_optimized_schedule', lambda *args: applied.append(args))
    metadata = {'night_start': '2026-11-12T18:00:00+00:00', 'night_end': '2026-11-13T05:00:00+00:00'}

    demo_life._build_plan(
        _User(), metadata, demo_life._setup_by_key('smart'), {'id': 'k', 'name': 'Rig'}, [_row('M31', 0.9, 190.0)]
    )

    assert [item['item_data']['name'] for item in added] == ['M31']
    assert added[0]['duration_hours'] == 0.0
    assert applied == []


def _session_with(monkeypatch, entries, session=True):
    stored = {'id': 's1', 'entries': entries}
    monkeypatch.setattr(
        demo_life.observation_sessions,
        'create_session_from_plan',
        lambda user_id, username, plan, link_project=None: {'id': 's1'} if session else None,
    )
    monkeypatch.setattr(
        demo_life.observation_sessions, 'load_user_sessions', lambda user_id, username: {'sessions': [stored]}
    )
    monkeypatch.setattr(demo_life.observation_sessions, 'save_user_sessions', lambda *args, **kwargs: None)
    links = []
    monkeypatch.setattr(demo_life.observation_sessions, 'link_entry_to_astrodex', lambda *args: links.append(args))
    added = []
    monkeypatch.setattr(demo_life, '_add_to_astrodex', lambda *args, **kwargs: added.append(args) or (None, None))
    return stored, links, added


_PLAN = {'plan_date': '2026-11-11'}


def test_log_plan_stops_when_no_session_can_be_created(monkeypatch):
    """No session created: nothing is filled and nothing joins the Astrodex."""
    stored, links, added = _session_with(monkeypatch, [{'id': 'e1', 'name': 'M31'}], session=False)

    demo_life._log_plan(_User(), _PLAN, demo_life._setup_by_key('smart'), {'id': 'k'}, set())

    assert 'frame_count' not in stored['entries'][0]
    assert added == []


def test_log_plan_does_not_add_a_best_target_already_in_the_astrodex(monkeypatch):
    """The session is still filled, but a best target already captured is not added again."""
    stored, links, added = _session_with(monkeypatch, [{'id': 'e1', 'name': 'M 31', 'ra': 0.7, 'dec': 41.0}])

    demo_life._log_plan(_User(), _PLAN, demo_life._setup_by_key('smart'), {'id': 'k'}, {'m31'})

    assert stored['notes'] == demo_life.DEMO_SESSION_NOTE
    assert stored['entries'][0]['frame_count'] > 0
    assert added == []


def test_log_plan_skips_a_best_target_without_coordinates(monkeypatch):
    """A best entry with no usable coordinates cannot get a survey picture: it is not added."""
    stored, links, added = _session_with(monkeypatch, [{'id': 'e1', 'name': 'M31', 'ra': 'n/a', 'dec': 41.0}])

    demo_life._log_plan(_User(), _PLAN, demo_life._setup_by_key('smart'), {'id': 'k'}, set())

    assert added == []


def test_log_plan_does_not_link_when_the_astrodex_item_cannot_be_created(monkeypatch):
    """The Astrodex refused the item: the entry is not linked and the target stays unknown."""
    stored, links, added = _session_with(monkeypatch, [{'id': 'e1', 'name': 'M31', 'ra': 0.7, 'dec': 41.0}])
    in_astrodex = set()

    demo_life._log_plan(_User(), _PLAN, demo_life._setup_by_key('smart'), {'id': 'k'}, in_astrodex)

    assert len(added) == 1
    assert links == []
    assert in_astrodex == set()


def test_add_to_astrodex_returns_nothing_when_the_item_is_refused(monkeypatch):
    """The Astrodex store refused the item: no picture is downloaded."""
    monkeypatch.setattr(demo_life.astrodex, 'create_astrodex_item', lambda *args, **kwargs: None)
    downloads = []
    monkeypatch.setattr(demo_life, '_download_picture', lambda *args: downloads.append(args))

    result = demo_life._add_to_astrodex(
        _User(),
        {'name': 'M31'},
        ra_deg=10.7,
        dec_deg=41.3,
        setup=demo_life._setup_by_key('smart'),
        combination={'id': 'k'},
        when=date(2026, 11, 11),
        frames=10,
        integration_minutes=1.5,
        rating=4.0,
    )

    assert result == (None, None)
    assert downloads == []


def _unreadable_image(monkeypatch, remove_fails):
    def _strip(data):
        raise ValueError('not an image')

    monkeypatch.setattr(demo_life, 'strip_image_metadata', _strip)
    if remove_fails:
        monkeypatch.setattr(demo_life.os, 'remove', lambda path: (_ for _ in ()).throw(OSError('locked')))


def test_download_picture_drops_an_unreadable_survey_image(demo_env, monkeypatch):
    """A downloaded file that is not a valid image is deleted and no picture is recorded."""
    _unreadable_image(monkeypatch, remove_fails=False)

    assert demo_life._download_picture('u1', 10.0, 41.0, 1.0) is None
    assert os.listdir(astrodex.ASTRODEX_IMAGES_DIR) == []


def test_download_picture_survives_a_file_that_cannot_be_deleted(demo_env, monkeypatch):
    """Even when the unreadable file cannot be removed, the call returns no picture instead of raising."""
    _unreadable_image(monkeypatch, remove_fails=True)

    assert demo_life._download_picture('u1', 10.0, 41.0, 1.0) is None


def test_logged_picture_needs_a_known_combination_and_coordinates():
    """An entry whose combination is gone or whose coordinates are unusable cannot be retried."""
    combinations = {'smart': {'id': 'k-smart', 'name': 'Smart'}}
    session = {'combination_id': 'k-smart', 'nights': [{'id': 'n1', 'date': '2026-11-02'}]}
    entry = {'night_id': 'missing', 'ra': 1.0, 'dec': 40.0, 'frame_count': 3}

    picture = demo_life._logged_picture((session, entry), combinations)
    assert picture['when'] == date(2026, 11, 2)
    assert picture['setup']['key'] == 'smart'
    assert demo_life._logged_picture(({**session, 'combination_id': 'gone'}, entry), combinations) is None
    assert demo_life._logged_picture((session, {**entry, 'ra': None}), combinations) is None


def test_history_older_than_the_window_is_removed_but_the_seed_stays(demo_env):
    """Old logged nights and the items they added go; the seed and recent nights stay."""
    demo_life.run_once()
    user = _demo_user()
    later = date.today() + timedelta(days=demo_life.DEMO_HISTORY_DAYS + 1)
    old_item = astrodex.create_astrodex_item(
        user.user_id, {'name': 'NGC 891', 'type': 'Galaxy'}, username=user.username
    )
    picture = astrodex.add_picture_to_item(user.user_id, old_item['id'], {'filename': f'{user.user_id}_old.jpg'})
    picture_path = os.path.join(astrodex.ASTRODEX_IMAGES_DIR, picture['filename'])
    with open(picture_path, 'wb') as handle:
        handle.write(b'jpeg')
    old_session = observation_sessions.create_session(user.user_id, user.username, {'date': '2026-01-01'})
    recent_session = observation_sessions.create_session(
        user.user_id, user.username, {'date': (later - timedelta(days=5)).isoformat()}
    )

    demo_life.run_once(today=later)

    names = {item['name'] for item in astrodex.load_user_astrodex(user.user_id, user.username)['items']}
    assert names == {name for name, _ in demo_life.DEMO_ASTRODEX_SEED}
    assert not os.path.exists(picture_path)
    session_ids = {session['id'] for session in observation_sessions.get_user_sessions(user.user_id)}
    assert old_session['id'] not in session_ids
    assert recent_session['id'] in session_ids


def test_history_pruning_keeps_records_without_a_date(demo_env, monkeypatch):
    """An item or a session with no date is never taken for an old one."""
    demo_life.run_once()
    user = _demo_user()
    item = astrodex.create_astrodex_item(user.user_id, {'name': 'NGC 891', 'type': 'Galaxy'}, username=user.username)
    astrodex_data = astrodex.load_user_astrodex(user.user_id, user.username)
    next(entry for entry in astrodex_data['items'] if entry['id'] == item['id'])['created_at'] = ''
    astrodex.save_user_astrodex(user.user_id, astrodex_data, username=user.username)
    monkeypatch.setattr(demo_life.observation_sessions, 'session_date_range', lambda session: ('', ''))
    session = observation_sessions.create_session(user.user_id, user.username, {'date': '2020-01-01'})

    demo_life.run_once(today=date.today() + timedelta(days=demo_life.DEMO_HISTORY_DAYS + 1))

    assert astrodex.get_astrodex_item(user.user_id, item['id']) is not None
    assert session['id'] in {entry['id'] for entry in observation_sessions.get_user_sessions(user.user_id)}


def test_seed_picture_needs_the_setup_of_the_seeded_item(monkeypatch):
    """A seeded item whose equipment combination is gone gets no picture."""
    monkeypatch.setattr(demo_life.skytonight_targets, 'find_target', _fake_find_target)
    item = {'name': 'M31', 'created_at': '2026-11-01T20:00:00'}

    assert demo_life._seed_picture(item, {}, date(2026, 11, 17)) is None


def test_seed_picture_with_an_unreadable_creation_date_is_dated_from_today(monkeypatch):
    """A creation date that does not parse falls back to today for the picture date."""
    monkeypatch.setattr(demo_life.skytonight_targets, 'find_target', _fake_find_target)
    today = date(2026, 11, 17)
    item = {'name': 'M31', 'created_at': 'not a date'}

    picture = demo_life._seed_picture(item, {'smart': {'id': 'combo-smart'}}, today)

    assert picture is not None
    assert picture['when'] == demo_life._seed_date(today, 0)
    assert picture['combination'] == {'id': 'combo-smart'}


# ---------------------------------------------------------------------------
# Filters, per-filter breakdown and imaging projects (v1.10)
# ---------------------------------------------------------------------------


def _project_rows(emission_hours=6.0):
    """Tonight's rows plus one emission nebula that fits the refractor, scored low."""
    return _night_rows() + [_row('IC 1396', 0.70, 30.0, hours=emission_hours, object_type='Emission Nebula')]


def _refractor(user):
    name = demo_life._combination_name(demo_life._setup_by_key('refractor'))
    return next(
        item for item in equipment_profiles.load_user_combinations(user.user_id)['items'] if item['name'] == name
    )


def _projects(user):
    return imaging_projects.load_user_projects(user.user_id, user.username)['projects']


def test_the_refractor_gets_its_filters_once(demo_env):
    """The refractor's combination holds its dual-band and broadband filters, created only once."""
    _write_results(demo_env, datetime.now(UTC) + timedelta(hours=2), _night_rows())
    demo_life.run_once()
    user = _demo_user()
    refractor = _refractor(user)
    filters = equipment_profiles.load_user_filters(user.user_id)['items']
    assert sorted(item['name'] for item in filters) == ['Optolong L-eXtreme', 'UV/IR Cut']
    assert sorted(refractor['filter_ids']) == sorted(item['id'] for item in filters)

    demo_life.run_once()
    assert len(equipment_profiles.load_user_filters(user.user_id)['items']) == 2


def test_an_account_seeded_before_the_filters_gains_them(demo_env):
    """A combination without its filters (seeded by an older version) gets them on the next check."""
    _write_results(demo_env, datetime.now(UTC) + timedelta(hours=2), _night_rows())
    demo_life.run_once()
    user = _demo_user()
    refractor = _refractor(user)
    equipment_profiles.update_combination(user.user_id, refractor['id'], {**refractor, 'filter_ids': []})

    demo_life.run_once()
    assert len(_refractor(user)['filter_ids']) == 2
    assert len(equipment_profiles.load_user_filters(user.user_id)['items']) == 2


def test_filter_breakdown_splits_emission_targets_and_keeps_the_rest_broadband():
    """Emission: most frames through the line filter; other targets: the broadband filter only."""
    filters = [
        {'id': 'f1', 'name': 'Optolong L-eXtreme', 'filter_type': 'Dual-band'},
        {'id': 'f2', 'name': 'UV/IR Cut', 'filter_type': 'Broadband'},
    ]
    emission = demo_life.filter_breakdown(filters, 'Emission Nebula', 'IC 1396', 40, 180.0)
    assert [row['filter'] for row in emission] == ['Optolong L-eXtreme', 'UV/IR Cut']
    assert sum(row['frame_count'] for row in emission) == 40
    assert 24 <= emission[0]['frame_count'] <= 32

    galaxy = demo_life.filter_breakdown(filters, 'Galaxy', 'NGC 891', 40, 180.0)
    assert galaxy == [{'filter': 'UV/IR Cut', 'filter_id': 'f2', 'frame_count': 40, 'sub_exposure_seconds': 180.0}]
    assert demo_life.filter_breakdown([], 'Galaxy', 'NGC 891', 40, 180.0) == []
    assert demo_life.filter_breakdown(filters[:1], 'Galaxy', 'NGC 891', 40, 180.0) == []


def test_a_project_starts_on_an_emission_target_and_joins_the_refractor_plan(demo_env):
    """The refractor's project: an emission nebula, goals per filter, a saved framing, in tonight's plan."""
    _write_results(demo_env, datetime.now(UTC) + timedelta(hours=2), _project_rows())
    demo_life.run_once()
    user = _demo_user()

    projects = _projects(user)
    assert len(projects) == 1
    project = projects[0]
    refractor = _refractor(user)
    assert project['name'] == 'IC 1396'
    assert project['status'] == 'active'
    assert project['combination_id'] == refractor['id']
    assert project['goal_minutes'] == 600
    assert [(goal['filter'], goal['goal_minutes']) for goal in project['filter_goals']] == [
        ('Optolong L-eXtreme', 360),
        ('UV/IR Cut', 240),
    ]
    assert project['framing']['combination_id'] == refractor['id']
    assert 0 <= project['framing']['rotation_deg'] < 180

    plans = _plans(user)
    assert 'IC 1396' in {entry['name'] for entry in plans[refractor['name']]['entries']}
    seestar = demo_life._combination_name(demo_life._setup_by_key('smart'))
    assert 'IC 1396' not in {entry['name'] for entry in plans[seestar]['entries']}


def test_logged_nights_count_towards_the_project_filter_by_filter(demo_env):
    """The logged project entry is linked and split by filter; the Seestar's entries are not."""
    first_night = datetime.now(UTC) + timedelta(hours=2)
    _write_results(demo_env, first_night, _project_rows())
    demo_life.run_once()
    _write_results(demo_env, first_night + timedelta(days=1), _project_rows())
    demo_life.run_once()
    user = _demo_user()
    project = next(item for item in _projects(user) if item['name'] == 'IC 1396')
    refractor = _refractor(user)

    entries = [
        (session, entry)
        for session in observation_sessions.get_user_sessions(user.user_id)
        for entry in session['entries']
    ]
    linked = [entry for _session, entry in entries if entry.get('project_id') == project['id']]
    assert [entry['name'] for entry in linked] == ['IC 1396']
    breakdown = linked[0]['filter_breakdown']
    assert breakdown[0]['filter'] == 'Optolong L-eXtreme'
    assert sum(row['frame_count'] for row in breakdown) == linked[0]['frame_count']

    for session, entry in entries:
        if session['combination_id'] == refractor['id']:
            assert entry['filter_breakdown']
        else:
            assert entry['filter_breakdown'] == []
            assert entry.get('project_id') is None


def test_a_project_is_done_once_its_goal_is_reached_and_another_starts(demo_env, monkeypatch):
    """Goal reached by the logged night: done, and a new project on another target takes over."""
    monkeypatch.setitem(demo_life._setup_by_key('refractor'), 'project_goal_minutes', (1, 1))
    first_night = datetime.now(UTC) + timedelta(hours=2)
    _write_results(demo_env, first_night, _project_rows())
    demo_life.run_once()
    _write_results(demo_env, first_night + timedelta(days=1), _project_rows())
    demo_life.run_once()

    projects = {project['name']: project for project in _projects(_demo_user())}
    assert projects['IC 1396']['status'] == 'done'
    assert projects['IC 1396']['completed_at']
    others = [project for name, project in projects.items() if name != 'IC 1396']
    assert [project['status'] for project in others] == ['active']


def test_a_project_whose_target_left_the_sky_is_paused(demo_env):
    """When the project's target is no longer up, the project pauses and another one starts."""
    first_night = datetime.now(UTC) + timedelta(hours=2)
    _write_results(demo_env, first_night, _project_rows())
    demo_life.run_once()
    _write_results(demo_env, first_night + timedelta(days=1), _project_rows(emission_hours=0.5))
    demo_life.run_once()

    projects = {project['name']: project for project in _projects(_demo_user())}
    assert projects['IC 1396']['status'] == 'paused'
    assert sum(project['status'] == 'active' for project in projects.values()) == 1


def test_closed_projects_older_than_the_history_window_are_removed(demo_env):
    """A project closed before the history window goes; the one in progress stays."""
    user = demo_life.demo_mode.get_or_create_demo_user(user_manager)
    old = imaging_projects.create_project(user.user_id, user.username, {'name': 'M27', 'goal_minutes': 60})
    imaging_projects.create_project(user.user_id, user.username, {'name': 'M13', 'goal_minutes': 60})
    imaging_projects.update_project(user.user_id, old['id'], {'status': 'done'})
    # Closed long ago: the save stamps updated_at, so date it back in the stored document
    stale = (date.today() - timedelta(days=demo_life.DEMO_HISTORY_DAYS + 5)).isoformat()
    stored = imaging_projects.documents.get_document(user.user_id, imaging_projects.PROJECTS_KIND)
    for project in stored['projects']:
        if project['id'] == old['id']:
            project['updated_at'] = f'{stale}T00:00:00+00:00'
    imaging_projects.documents.put_document(user.user_id, imaging_projects.PROJECTS_KIND, stored)

    demo_life._prune_history(user, date.today())

    assert [project['name'] for project in _projects(user)] == ['M13']


def test_ensure_filters_skips_a_filter_or_combination_the_store_refuses(monkeypatch):
    """A filter that cannot be created is left out; a refused combination update keeps the old one."""
    refractor = {'id': 'k', 'name': 'Refractor', 'filter_ids': []}
    monkeypatch.setattr(demo_life.equipment_profiles, 'load_user_filters', lambda user_id: {'items': []})
    created = iter([None, {'id': 'f2', 'name': 'UV/IR Cut'}])
    monkeypatch.setattr(demo_life.equipment_profiles, 'create_filter', lambda user_id, data: next(created))
    updates = []

    def refuse(user_id, combination_id, data):
        updates.append(data['filter_ids'])

    monkeypatch.setattr(demo_life.equipment_profiles, 'update_combination', refuse)
    assert demo_life._ensure_filters(_User(), {'refractor': refractor}) == {'refractor': refractor}
    assert updates == [['f2']]


def test_start_project_gives_up_when_the_project_is_refused(monkeypatch):
    def refuse(*args, **kwargs):
        raise imaging_projects.ProjectError('too_many_projects')

    monkeypatch.setattr(demo_life.imaging_projects, 'create_project', refuse)
    monkeypatch.setattr(demo_life.imaging_projects, 'set_framing', lambda *args: pytest.fail('no project'))
    monkeypatch.setattr(demo_life, '_setup_filters', lambda *args: [])
    setup = demo_life._setup_by_key('refractor')
    demo_life._start_project(_User(), setup, {'id': 'k'}, {'preferred_name': 'IC 1396', 'coordinates': {}})


def test_start_project_without_coordinates_saves_no_framing(monkeypatch):
    """A target without a known position still gets its project, only without framing."""
    monkeypatch.setattr(demo_life.imaging_projects, 'create_project', lambda *args, **kwargs: {'id': 'p1'})
    monkeypatch.setattr(demo_life.imaging_projects, 'set_framing', lambda *args: pytest.fail('no framing'))
    monkeypatch.setattr(demo_life, '_setup_filters', lambda *args: [])
    setup = demo_life._setup_by_key('refractor')
    demo_life._start_project(_User(), setup, {'id': 'k'}, {'preferred_name': 'IC 1396', 'coordinates': None})


def test_close_reached_projects_leaves_projects_not_in_progress_alone(monkeypatch):
    monkeypatch.setattr(demo_life.observation_sessions, 'load_user_sessions', lambda *args: {'sessions': []})
    monkeypatch.setattr(
        demo_life.imaging_projects,
        'load_user_projects',
        lambda *args: {'projects': [{'id': 'p1', 'status': 'paused', 'goal_minutes': 1}]},
    )
    monkeypatch.setattr(demo_life.imaging_projects, 'update_project', lambda *args: pytest.fail('left alone'))
    demo_life._close_reached_projects(_User())


# ---------------------------------------------------------------------------
# A demo upgraded from 1.9 (no projects, nights logged without filters or snapshot)
# ---------------------------------------------------------------------------


def _strip_to_1_9(user):
    """Remove what 1.9 did not log: the snapshot and the split by filter."""
    data = observation_sessions.load_user_sessions(user.user_id, user.username)
    for session in data['sessions']:
        session['equipment_snapshot'] = None
        for entry in session['entries']:
            entry['filter_breakdown'] = []
            entry['project_id'] = None
    observation_sessions.save_user_sessions(user.user_id, data, username=user.username)


def test_logged_nights_freeze_the_equipment(demo_env):
    """Each logged night keeps the snapshot of its combination, filters included."""
    first_night = datetime.now(UTC) + timedelta(hours=2)
    _write_results(demo_env, first_night, _night_rows())
    demo_life.run_once()
    _write_results(demo_env, first_night + timedelta(days=1), _night_rows())
    demo_life.run_once()
    user = _demo_user()
    refractor = _refractor(user)
    for session in observation_sessions.get_user_sessions(user.user_id):
        snapshot = session['equipment_snapshot']
        assert snapshot and snapshot['telescope']
        if session['combination_id'] == refractor['id']:
            assert sorted(snapshot['filters']) == ['Optolong L-eXtreme', 'UV/IR Cut']


def test_an_upgraded_demo_starts_its_project_on_tonights_plan(demo_env, monkeypatch):
    """Tonight's plan was built by 1.9 (no project): the project starts at the next check,
    on a target of that plan, so tonight's night already counts towards it."""
    _write_results(demo_env, datetime.now(UTC) + timedelta(hours=2), _project_rows())
    with monkeypatch.context() as patch:
        patch.setattr(demo_life, '_project_target', lambda *args, **kwargs: None)
        demo_life.run_once()
    user = _demo_user()
    assert _projects(user) == []
    refractor = _refractor(user)
    planned = {entry['name'] for entry in _plans(user)[refractor['name']]['entries']}

    demo_life.run_once()
    projects = _projects(user)
    assert len(projects) == 1 and projects[0]['status'] == 'active'
    assert projects[0]['combination_id'] == refractor['id']
    assert projects[0]['name'] in planned
    assert _plans(user)[refractor['name']]['entries'], 'tonight\'s plan is kept'

    demo_life.run_once()
    assert len(_projects(user)) == 1


def test_an_upgraded_demo_does_not_start_its_project_on_a_galaxy_of_tonights_plan(demo_env, monkeypatch):
    """Tonight's 1.9 plan holds galaxies only: the project goes to an emission nebula, as it
    would with the next plan, never to a galaxy shot mostly through the dual-band filter."""
    night = datetime.now(UTC) + timedelta(hours=2)
    galaxies = [
        _row(row['preferred_name'], row['astro_score'], row['size_arcmin'], object_type='Galaxy')
        for row in _night_rows()
        if row['object_type'] != 'Planet'
    ]
    _write_results(demo_env, night, galaxies)
    with monkeypatch.context() as patch:
        patch.setattr(demo_life, '_project_target', lambda *args, **kwargs: None)
        demo_life.run_once()
    user = _demo_user()
    assert _plans(user)[_refractor(user)['name']]['entries']

    _write_results(demo_env, night, [*galaxies, _row('NGC 7635', 0.60, 15.0, object_type='Emission Nebula')])
    demo_life.run_once()
    assert [project['name'] for project in _projects(user)] == ['NGC 7635']


def test_nights_logged_before_1_10_gain_their_snapshot_and_filter_split(demo_env):
    """The demo's own older nights are completed once; a night it did not log is left alone."""
    first_night = datetime.now(UTC) + timedelta(hours=2)
    _write_results(demo_env, first_night, _night_rows())
    demo_life.run_once()
    _write_results(demo_env, first_night + timedelta(days=1), _night_rows())
    demo_life.run_once()
    user = _demo_user()
    refractor = _refractor(user)
    before = {
        entry['id']: (entry['frame_count'], entry['integration_minutes'])
        for session in observation_sessions.get_user_sessions(user.user_id)
        for entry in session['entries']
    }
    _strip_to_1_9(user)
    data = observation_sessions.load_user_sessions(user.user_id, user.username)
    hand_written = next(session for session in data['sessions'] if session['combination_id'] == refractor['id'])
    hand_written['notes'] = 'Written by hand'
    observation_sessions.save_user_sessions(user.user_id, data, username=user.username)

    demo_life.run_once()
    for session in observation_sessions.get_user_sessions(user.user_id):
        if session['id'] == hand_written['id']:
            assert session['equipment_snapshot'] is None
            assert all(entry['filter_breakdown'] == [] for entry in session['entries'])
            continue
        assert session['equipment_snapshot']
        for entry in session['entries']:
            assert bool(entry['filter_breakdown']) == (session['combination_id'] == refractor['id'])
            # The split keeps the figures logged before
            assert (entry['frame_count'], entry['integration_minutes']) == before[entry['id']]
