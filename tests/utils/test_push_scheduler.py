"""Tests for push_scheduler.py: trigger logic, cooldown helpers, and delivery."""

import builtins
import sys
import time
import types
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

if 'psutil' not in sys.modules:
    sys.modules['psutil'] = types.ModuleType('psutil')


@pytest.fixture(autouse=True)
def reset_scheduler_state():
    from utils import push_scheduler

    push_scheduler._last_sent.clear()
    push_scheduler._n2_notified.clear()
    push_scheduler._n10_announced.clear()
    push_scheduler._n11_announced.clear()
    push_scheduler._n12_announced.clear()
    push_scheduler._any_active_night = False
    yield
    push_scheduler._last_sent.clear()
    push_scheduler._n2_notified.clear()
    push_scheduler._n10_announced.clear()
    push_scheduler._n11_announced.clear()
    push_scheduler._n12_announced.clear()
    push_scheduler._any_active_night = False


def _make_user(user_id='u1', username='alice', subscriptions=None, triggers=None):
    user = MagicMock()
    user.user_id = user_id
    user.username = username
    user.push_subscriptions = (
        subscriptions
        if subscriptions is not None
        else [{'endpoint': 'https://push.example.com/abc', 'keys': {'p256dh': 'X', 'auth': 'Y'}}]
    )
    notif_cfg = {'enabled': True, 'triggers': triggers or {}}
    user.preferences = {'notifications': notif_cfg}
    return user


def _now_iso(**delta):
    return (datetime.now(UTC) + timedelta(**delta)).isoformat()


# ---------------------------------------------------------------------------
# Cooldown helpers
# ---------------------------------------------------------------------------


def test_was_recently_notified_returns_false_when_never_sent():
    from utils import push_scheduler

    assert not push_scheduler._was_recently_notified('u1', 'N7', 3600)


def test_was_recently_notified_returns_true_within_cooldown():
    from utils import push_scheduler

    push_scheduler._mark_notified('u1', 'N7')
    assert push_scheduler._was_recently_notified('u1', 'N7', 3600)


def test_was_recently_notified_returns_false_after_cooldown_expires():
    from utils import push_scheduler

    push_scheduler._last_sent['u1'] = {'N7': time.monotonic() - 7200}
    assert not push_scheduler._was_recently_notified('u1', 'N7', 3600)


def test_mark_notified_is_per_user_and_trigger():
    from utils import push_scheduler

    push_scheduler._mark_notified('u1', 'N7')
    assert push_scheduler._was_recently_notified('u1', 'N7', 3600)
    assert not push_scheduler._was_recently_notified('u2', 'N7', 3600)
    assert not push_scheduler._was_recently_notified('u1', 'N1', 3600)


# ---------------------------------------------------------------------------
# N7 - Aurora
# ---------------------------------------------------------------------------


def test_n7_sends_when_kp_meets_threshold(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    cache = {'current': {'kp_index': 6.0, 'visibility_level': 'High'}}
    push_scheduler._check_n7_aurora(_make_user(), cache)

    assert len(send_calls) == 1 and send_calls[0][1] == 'N7'


def test_n7_skips_when_kp_below_default_threshold(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    cache = {'current': {'kp_index': 3.0, 'visibility_level': 'Low'}}
    push_scheduler._check_n7_aurora(_make_user(), cache)

    assert not send_calls


def test_n7_respects_custom_kp_threshold(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    user = _make_user(triggers={'N7': {'enabled': True, 'kp_threshold': 8}})
    cache = {'current': {'kp_index': 7.0, 'visibility_level': 'High'}}
    push_scheduler._check_n7_aurora(user, cache)

    assert not send_calls


def test_n7_skips_when_disabled(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    user = _make_user(triggers={'N7': {'enabled': False}})
    cache = {'current': {'kp_index': 9.0, 'visibility_level': 'Extreme'}}
    push_scheduler._check_n7_aurora(user, cache)

    assert not send_calls


def test_n7_skips_on_cooldown(monkeypatch):
    from utils import push_scheduler

    push_scheduler._mark_notified('u1', 'N7')
    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    cache = {'current': {'kp_index': 8.0, 'visibility_level': 'High'}}
    push_scheduler._check_n7_aurora(_make_user(), cache)

    assert not send_calls


def test_n7_skips_when_cache_is_none(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    push_scheduler._check_n7_aurora(_make_user(), None)
    assert not send_calls


# ---------------------------------------------------------------------------
# N1 - Plan start
# ---------------------------------------------------------------------------


def test_n1_sends_when_night_starts_within_lead_window(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    payload = {
        'state': 'pending',
        'timeline': {'is_inside_night': False},
        'plan': {'night_start': _now_iso(minutes=10)},
    }
    push_scheduler._check_n1_plan_start(_make_user(), payload)

    assert len(send_calls) == 1 and send_calls[0][1] == 'N1'


def test_n1_skips_when_already_inside_night(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    payload = {
        'state': 'active',
        'timeline': {'is_inside_night': True},
        'plan': {'night_start': _now_iso(minutes=-60)},
    }
    push_scheduler._check_n1_plan_start(_make_user(), payload)

    assert not send_calls


def test_n1_skips_when_night_starts_too_far_away(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    payload = {
        'state': 'pending',
        'timeline': {'is_inside_night': False},
        'plan': {'night_start': _now_iso(hours=3)},
    }
    push_scheduler._check_n1_plan_start(_make_user(), payload)

    assert not send_calls


def test_n1_skips_when_state_is_none_or_payload_none(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    push_scheduler._check_n1_plan_start(_make_user(), None)
    push_scheduler._check_n1_plan_start(_make_user(), {'state': 'none'})

    assert not send_calls


def test_n1_respects_custom_lead_minutes(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    user = _make_user(triggers={'N1': {'enabled': True, 'lead_minutes': 5}})
    payload = {
        'state': 'pending',
        'timeline': {'is_inside_night': False},
        'plan': {'night_start': _now_iso(minutes=10)},  # outside 5-min window
    }
    push_scheduler._check_n1_plan_start(user, payload)

    assert not send_calls


# ---------------------------------------------------------------------------
# N2 - Next target
# ---------------------------------------------------------------------------


def test_n2_sends_for_upcoming_entry(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    payload = {
        'state': 'active',
        'timeline': {'is_inside_night': True},
        'plan': {
            'entries': [
                {'id': 'e1', 'name': 'M42', 'timeline_start': _now_iso(minutes=3), 'done': False},
            ]
        },
    }
    push_scheduler._check_n2_next_target(_make_user(), payload)

    assert len(send_calls) == 1 and send_calls[0][1] == 'N2'


def test_n2_deduplicates_same_entry_across_calls(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    payload = {
        'state': 'active',
        'timeline': {'is_inside_night': True},
        'plan': {
            'entries': [
                {'id': 'e1', 'name': 'M42', 'timeline_start': _now_iso(minutes=3), 'done': False},
            ]
        },
    }
    user = _make_user()
    push_scheduler._check_n2_next_target(user, payload)
    push_scheduler._check_n2_next_target(user, payload)

    assert len(send_calls) == 1


def test_n2_skips_done_entries(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    payload = {
        'state': 'active',
        'timeline': {'is_inside_night': True},
        'plan': {
            'entries': [
                {'id': 'e1', 'name': 'M42', 'timeline_start': _now_iso(minutes=3), 'done': True},
            ]
        },
    }
    push_scheduler._check_n2_next_target(_make_user(), payload)

    assert not send_calls


def test_n2_skips_when_outside_night(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    payload = {
        'state': 'pending',
        'timeline': {'is_inside_night': False},
        'plan': {
            'entries': [
                {'id': 'e1', 'name': 'M42', 'timeline_start': _now_iso(minutes=3), 'done': False},
            ]
        },
    }
    push_scheduler._check_n2_next_target(_make_user(), payload)

    assert not send_calls


def test_n2_skips_entry_outside_lead_window(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    payload = {
        'state': 'active',
        'timeline': {'is_inside_night': True},
        'plan': {
            'entries': [
                {'id': 'e1', 'name': 'M42', 'timeline_start': _now_iso(minutes=30), 'done': False},
            ]
        },
    }
    push_scheduler._check_n2_next_target(_make_user(), payload)

    assert not send_calls


def test_n2_uses_target_name_fallback_for_dedup(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    # Entry without 'id' - uses target_name for dedup key
    payload = {
        'state': 'active',
        'timeline': {'is_inside_night': True},
        'plan': {
            'entries': [
                {'target_name': 'NGC 224', 'name': 'Andromeda', 'timeline_start': _now_iso(minutes=2), 'done': False},
            ]
        },
    }
    user = _make_user()
    push_scheduler._check_n2_next_target(user, payload)
    push_scheduler._check_n2_next_target(user, payload)

    assert len(send_calls) == 1


# ---------------------------------------------------------------------------
# N6 - Astronomical darkness
# ---------------------------------------------------------------------------


def test_n6_sends_when_dusk_within_lead_window(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    cache = {'next_astronomical_dusk_utc': _now_iso(minutes=15), 'location': {'timezone': 'UTC'}}
    push_scheduler._check_n6_darkness(_make_user(), cache)

    assert len(send_calls) == 1 and send_calls[0][1] == 'N6'


def test_n6_skips_when_dusk_too_far_away(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    cache = {'next_astronomical_dusk_utc': _now_iso(hours=5), 'location': {'timezone': 'UTC'}}
    push_scheduler._check_n6_darkness(_make_user(), cache)

    assert not send_calls


def test_n6_skips_on_cooldown(monkeypatch):
    from utils import push_scheduler

    push_scheduler._mark_notified('u1', 'N6')
    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    cache = {'next_astronomical_dusk_utc': _now_iso(minutes=10), 'location': {'timezone': 'UTC'}}
    push_scheduler._check_n6_darkness(_make_user(), cache)

    assert not send_calls


# ---------------------------------------------------------------------------
# N3 - ISS transits
# ---------------------------------------------------------------------------


def test_n3_sends_for_upcoming_solar_transit(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    cache = {'solar_transits': [{'start_time': _now_iso(minutes=8)}], 'lunar_transits': []}
    push_scheduler._check_n3_iss(_make_user(), cache)

    assert len(send_calls) == 1
    assert 'solar' in send_calls[0][3].lower()


def test_n3_sends_for_upcoming_lunar_transit(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    cache = {'solar_transits': [], 'lunar_transits': [{'start_time': _now_iso(minutes=5)}]}
    push_scheduler._check_n3_iss(_make_user(), cache)

    assert len(send_calls) == 1
    assert 'lunar' in send_calls[0][3].lower()


def test_n3_picks_the_sooner_transit(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    cache = {
        'solar_transits': [{'start_time': _now_iso(minutes=9)}],
        'lunar_transits': [{'start_time': _now_iso(minutes=4)}],
    }
    push_scheduler._check_n3_iss(_make_user(), cache)

    assert len(send_calls) == 1
    assert 'lunar' in send_calls[0][3].lower()


def test_n3_skips_when_no_transits(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    cache = {'solar_transits': [], 'lunar_transits': []}
    push_scheduler._check_n3_iss(_make_user(), cache)

    assert not send_calls


def test_n3_skips_past_transits(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    cache = {
        'solar_transits': [{'start_time': _now_iso(minutes=-5)}],
        'lunar_transits': [],
    }
    push_scheduler._check_n3_iss(_make_user(), cache)

    assert not send_calls


# ---------------------------------------------------------------------------
# N4/N5 - Eclipse notifications
# ---------------------------------------------------------------------------


def test_n4_sends_for_upcoming_lunar_eclipse_peak(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    lunar_data = {'lunar_eclipse': {'peak_time': _now_iso(minutes=25)}}
    push_scheduler._check_n4_n5_eclipse(_make_user(), None, lunar_data)

    assert len(send_calls) == 1 and send_calls[0][1] == 'N4'


def test_n5_sends_for_upcoming_solar_eclipse_peak(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    solar_data = {'solar_eclipse': {'peak_time': _now_iso(minutes=20)}}
    push_scheduler._check_n4_n5_eclipse(_make_user(), solar_data, None)

    assert len(send_calls) == 1 and send_calls[0][1] == 'N5'


def test_eclipse_skips_when_peak_too_far_away(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    lunar_data = {'lunar_eclipse': {'peak_time': _now_iso(hours=3)}}
    push_scheduler._check_n4_n5_eclipse(_make_user(), None, lunar_data)

    assert not send_calls


def test_eclipse_skips_past_peak(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    lunar_data = {'lunar_eclipse': {'peak_time': _now_iso(hours=-1)}}
    push_scheduler._check_n4_n5_eclipse(_make_user(), None, lunar_data)

    assert not send_calls


def test_n5_reads_the_payload_the_cache_job_actually_writes(monkeypatch):
    """Guards the key the trigger looks up against the one update_solar_eclipse_cache stores.

    The payload is built here by the cache updater itself rather than hand-written, so a
    rename on either side breaks this test instead of silently muting the notification.
    """
    from unittest.mock import patch

    from cache import cache_updater
    from utils import push_scheduler

    class _Eclipse:
        """Stands in for SolarEclipseInfo: the job serialises it through __dict__."""

        def __init__(self, peak_time):
            self.peak_time = peak_time
            self.altitude_vs_time = []

    eclipse = _Eclipse(_now_iso(minutes=20))

    stored = {}
    with (
        patch.object(cache_updater, 'SolarEclipseService') as mock_service,
        patch.object(cache_updater, 'cache_store') as mock_store,
        patch.object(cache_updater, 'load_config', return_value={'locations': []}),
    ):
        mock_service.return_value.get_next_eclipse.return_value = eclipse
        mock_store.update_location_cache.side_effect = lambda name, loc_id, data, **_kwargs: stored.update(data)
        cache_updater.update_solar_eclipse_cache(
            config={'locations': []},
            location={'id': 'loc', 'latitude': 45.0, 'longitude': 2.0, 'timezone': 'UTC'},
        )

    assert stored, "the cache job did not store anything"

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    push_scheduler._check_n4_n5_eclipse(_make_user(), stored, None)

    assert len(send_calls) == 1 and send_calls[0][1] == 'N5'


# ---------------------------------------------------------------------------
# N9 - Solar system event peak heads-up (meteor shower / comet visibility window)
# ---------------------------------------------------------------------------


def _n9_event(peak_delta, start_delta=None, end_delta=None, title='Perseids Meteor Shower'):
    """A multi-day solsys event: peak ± 2 days by default (matches the real Perseids shape)."""
    if start_delta is None:
        start_delta = {'days': -2}
    if end_delta is None:
        end_delta = {'days': 2}
    return {
        'title': title,
        'peak_time': _now_iso(**peak_delta),
        'start_time': _now_iso(**start_delta),
        'end_time': _now_iso(**end_delta),
    }


def test_n9_sends_when_peak_within_default_lead(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    cache = {'events': [_n9_event({'days': 1})]}  # default lead is 2 days
    push_scheduler._check_n9_solsys_window(_make_user(), cache)

    assert len(send_calls) == 1 and send_calls[0][1] == 'N9'


def test_n9_skips_when_no_cache(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    push_scheduler._check_n9_solsys_window(_make_user(), None)

    assert not send_calls


def test_n9_skips_when_trigger_disabled(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    cache = {'events': [_n9_event({'days': 1})]}
    user = _make_user(triggers={'N9': {'enabled': False}})
    push_scheduler._check_n9_solsys_window(user, cache)

    assert not send_calls


def test_n9_skips_when_peak_outside_lead_window(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    cache = {
        'events': [
            _n9_event(
                {'days': 6},
                start_delta={'days': 4},
                end_delta={'days': 8},
                title='Geminids Meteor Shower',
            )
        ]
    }
    push_scheduler._check_n9_solsys_window(_make_user(), cache)

    assert not send_calls


def test_n9_skips_after_peak_has_passed(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    cache = {
        'events': [
            _n9_event(
                {'days': -1},
                start_delta={'days': -3},
                end_delta={'days': 1},
                title='Lyrids Meteor Shower',
            )
        ]
    }
    push_scheduler._check_n9_solsys_window(_make_user(), cache)

    assert not send_calls


def test_n9_respects_custom_lead_days(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    # 3 days out - beyond the default 2-day lead but within a custom 5-day (7200 min) lead
    cache = {
        'events': [
            _n9_event(
                {'days': 3},
                start_delta={'days': 1},
                end_delta={'days': 5},
                title='Geminids Meteor Shower',
            )
        ]
    }
    user = _make_user(triggers={'N9': {'enabled': True, 'lead_minutes': 7200}})
    push_scheduler._check_n9_solsys_window(user, cache)

    assert len(send_calls) == 1 and send_calls[0][1] == 'N9'


def test_n9_skips_short_windows_treated_as_instantaneous(monkeypatch):
    """Windows <= 36h (eclipses, transits...) are handled by their own dedicated triggers."""
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    cache = {
        'events': [
            _n9_event(
                {'hours': 1},
                start_delta={'hours': -1},
                end_delta={'hours': 1},
                title='Some Instant Event',
            )
        ]
    }
    push_scheduler._check_n9_solsys_window(_make_user(), cache)

    assert not send_calls


def test_n9_skips_events_missing_peak_start_or_end_time(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    cache = {'events': [{'title': 'Incomplete Event', 'start_time': _now_iso(days=-1)}]}
    push_scheduler._check_n9_solsys_window(_make_user(), cache)

    assert not send_calls


def test_n9_respects_cooldown(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    push_scheduler._mark_notified('u1', 'N9')
    cache = {'events': [_n9_event({'days': 1})]}
    push_scheduler._check_n9_solsys_window(_make_user(), cache)

    assert not send_calls


def test_n9_skips_bad_timestamps(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    cache = {
        'events': [{'title': 'Bad Event', 'peak_time': 'bad-date', 'start_time': 'bad-date', 'end_time': 'also-bad'}]
    }
    push_scheduler._check_n9_solsys_window(_make_user(), cache)

    assert not send_calls


def test_n9_naive_timestamps_are_treated_as_utc(monkeypatch):
    """peak/start/end timestamps without tzinfo get UTC applied rather than crashing on comparison."""
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    naive_now = datetime.now(UTC).replace(tzinfo=None)
    cache = {
        'events': [
            {
                'title': 'Naive Timestamps Event',
                'peak_time': (naive_now + timedelta(days=1)).isoformat(),
                'start_time': (naive_now - timedelta(days=2)).isoformat(),
                'end_time': (naive_now + timedelta(days=2)).isoformat(),
            }
        ]
    }
    push_scheduler._check_n9_solsys_window(_make_user(), cache)

    assert len(send_calls) == 1 and send_calls[0][1] == 'N9'


def test_n9_days_until_counts_calendar_days_not_rounded_duration():
    """A peak 6h out lands after local midnight - 1 day away, where rounding the duration gives 0."""
    from utils import push_scheduler

    now = datetime(2026, 8, 12, 21, 0, tzinfo=UTC)
    assert push_scheduler._n9_days_until(now + timedelta(hours=2), now, 'UTC') == 0
    assert push_scheduler._n9_days_until(now + timedelta(hours=6), now, 'UTC') == 1
    assert push_scheduler._n9_days_until(now + timedelta(days=3), now, 'UTC') == 3


def test_n9_days_until_uses_the_observing_site_timezone():
    """Same instant, two sites: the peak is tomorrow for a Paris observer but today for a Tokyo one."""
    from utils import push_scheduler

    now = datetime(2026, 8, 12, 20, 0, tzinfo=UTC)  # 22:00 in Paris, 05:00 the 13th in Tokyo
    peak = now + timedelta(hours=3)  # 01:00 the 13th in Paris, 08:00 the 13th in Tokyo
    assert push_scheduler._n9_days_until(peak, now, 'Europe/Paris') == 1
    assert push_scheduler._n9_days_until(peak, now, 'Asia/Tokyo') == 0


def test_n9_days_until_falls_back_to_utc_on_unknown_timezone():
    from utils import push_scheduler

    now = datetime(2026, 8, 12, 12, 0, tzinfo=UTC)
    assert push_scheduler._n9_days_until(now + timedelta(days=2), now, 'Not/AZone') == 2
    assert push_scheduler._n9_days_until(now + timedelta(days=2), now, None) == 2


def test_n9_event_title_rebuilds_meteor_shower_title_from_raw_data():
    from utils import push_scheduler

    user = MagicMock()
    user.preferences = {'language': 'en'}
    event = {'event_type': 'Meteor Shower', 'raw_data': {'shower': 'Perseids'}, 'title': 'English cached title'}
    assert 'Perseids' in push_scheduler._n9_event_title(user, event)


def test_n9_event_title_rebuilds_comet_title_from_raw_data():
    from utils import push_scheduler

    user = MagicMock()
    user.preferences = {'language': 'en'}
    event = {'event_type': 'Comet Appearance', 'raw_data': {'comet': 'C/2026 A1'}, 'title': 'cached'}
    assert 'C/2026 A1' in push_scheduler._n9_event_title(user, event)


def test_n9_event_title_falls_back_to_cached_title_on_translation_error(monkeypatch):
    from utils import push_scheduler

    def _boom(*_a, **_k):
        raise RuntimeError('i18n unavailable')

    monkeypatch.setattr('utils.i18n_utils.get_translated_message', _boom)
    user = MagicMock()
    user.preferences = {}
    event = {'event_type': 'Meteor Shower', 'raw_data': {'shower': 'Leonids'}, 'title': 'Leonids (cached)'}
    assert push_scheduler._n9_event_title(user, event) == 'Leonids (cached)'


def test_n9_body_says_today_instead_of_zero_days(monkeypatch):
    """'in 0 days' is not a sentence in any supported language - a same-day peak reads 'today'."""
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    monkeypatch.setattr(push_scheduler, '_n9_days_until', lambda *a: 0)

    cache = {'events': [_n9_event({'hours': 6})]}
    push_scheduler._check_n9_solsys_window(_make_user(), cache)

    assert send_calls[0][3] == 'Perseids Meteor Shower today'


def test_n9_body_says_tomorrow_instead_of_one_day(monkeypatch):
    """Avoids the '1 days' plural slip the generic {days} wording would produce."""
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    monkeypatch.setattr(push_scheduler, '_n9_days_until', lambda *a: 1)

    cache = {'events': [_n9_event({'days': 1})]}
    push_scheduler._check_n9_solsys_window(_make_user(), cache)

    assert send_calls[0][3] == 'Perseids Meteor Shower tomorrow'


def test_n9_body_counts_days_beyond_tomorrow(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    monkeypatch.setattr(push_scheduler, '_n9_days_until', lambda *a: 3)

    cache = {
        'events': [
            _n9_event(
                {'days': 3},
                start_delta={'days': 1},
                end_delta={'days': 5},
                title='Geminids Meteor Shower',
            )
        ]
    }
    user = _make_user(triggers={'N9': {'enabled': True, 'lead_minutes': 7200}})
    push_scheduler._check_n9_solsys_window(user, cache)

    assert send_calls[0][3] == 'Geminids Meteor Shower in 3 days'


# ---------------------------------------------------------------------------
# N10 - Best night of the week ahead (off by default)
# ---------------------------------------------------------------------------

# A Monday noon at the observing site
_N10_MONDAY = datetime(2027, 1, 4, 11, 0, tzinfo=UTC)


def _week(*nights, timezone_name='Europe/Paris'):
    """A stored week outlook of (evening date, score, moonless hours) nights."""
    return {
        'timezone': timezone_name,
        'generated_at': '2027-01-04T06:00:00+00:00',
        'nights': [
            {
                'date': day,
                'start': f'{day}T19:00:00+01:00',
                'end': f'{day}T23:59:00+01:00',
                'dark_hours': 5.0,
                'moonless_hours': moonless,
                'available': True,
                'score': score,
                'verdict': 'clear' if score >= 6 else 'cloudy',
            }
            for day, score, moonless in nights
        ],
    }


@pytest.fixture
def n10(monkeypatch):
    """Run the N10 check at a chosen moment; returns what was sent so far."""
    from utils import push_scheduler

    sent = []

    def send(user, trigger_key, title, body, url, **_kwargs):
        sent.append((trigger_key, title, body, url))
        return True

    monkeypatch.setattr(push_scheduler, '_send', send)

    def check(stored, now=_N10_MONDAY, loc=None, user=None):
        clock = MagicMock(wraps=datetime)
        clock.now.side_effect = lambda tz=None: now.astimezone(tz)
        monkeypatch.setattr(push_scheduler, 'datetime', clock)
        push_scheduler._check_n10_best_night(user or _make_user(triggers={'N10': {'enabled': True}}), stored, loc)
        return sent

    return check


_GOOD_THURSDAY = (
    ('2027-01-04', 3.0, 2.0),
    ('2027-01-05', 6.2, 1.0),
    ('2027-01-06', 4.0, 5.0),
    ('2027-01-07', 8.2, 6.5),
)


def test_n10_is_off_until_the_user_turns_it_on(n10):
    """Unlike the other triggers, a missing preference means no notification."""
    assert n10(_week(*_GOOD_THURSDAY), user=_make_user()) == []
    assert n10(_week(*_GOOD_THURSDAY), user=_make_user(triggers={'N10': {'enabled': False}})) == []


def test_n10_names_the_best_night_and_says_when_it_is_a_trend(n10):
    """The fourth night of the week is a trend: the message does not promise it."""
    sent = n10(_week(*_GOOD_THURSDAY))
    assert sent == [
        (
            'N10',
            'Best night of the week',
            'Thursday night: the best conditions in sight, score 8.2/10, 6.5 h of darkness without the Moon. '
            'Still a trend, check again closer to the date',
            '/#forecast-astro/astro-weather',
        )
    ]


@pytest.mark.parametrize(
    ('day', 'name'), [('2027-01-04', 'Tonight'), ('2027-01-05', 'Tomorrow night'), ('2027-01-06', 'Wednesday night')]
)
def test_n10_night_names(n10, day, name):
    """Within three days it is a forecast, and the two nearest nights are not called by their weekday."""
    days = ('2027-01-04', '2027-01-05', '2027-01-06')
    body = n10(_week(*((d, 7.0 if d == day else 2.0, 4.0) for d in days)))[0][2]
    assert body == f'{name}: the best conditions in sight, score 7.0/10, 4.0 h of darkness without the Moon'


def test_n10_speaks_the_language_of_the_user(n10):
    """Night name and sentence are both translated."""
    user = _make_user(triggers={'N10': {'enabled': True}})
    user.preferences['language'] = 'fr'
    assert n10(_week(*_GOOD_THURSDAY), user=user)[0][2].startswith('Jeudi soir : les meilleures conditions en vue')


@pytest.mark.parametrize('hour', [0, 3, 7, 20, 22])
def test_n10_waits_for_the_day_at_the_observing_site(n10, hour):
    """It is planning news: nothing between 21:00 and 9:00, local time (UTC+1 here)."""
    assert n10(_week(*_GOOD_THURSDAY), now=_N10_MONDAY.replace(hour=hour)) == []


def test_n10_uses_the_clock_of_the_site_not_of_the_server(n10):
    """11:00 UTC is the middle of the night in Hawaii."""
    assert n10(_week(*_GOOD_THURSDAY, timezone_name='Pacific/Honolulu')) == []


def test_n10_says_nothing_without_a_good_night_or_an_outlook(n10):
    """The best of seven bad nights is not announced."""
    assert n10(_week(('2027-01-04', 5.9, 8.0), ('2027-01-05', 3.0, 8.0))) == []
    assert n10(None) == []


def test_n10_announced_night_stands_while_it_is_good(n10):
    """A newer forecast that prefers another night is not news as long as the first one holds."""
    n10(_week(*_GOOD_THURSDAY))
    better_friday = (*_GOOD_THURSDAY[:3], ('2027-01-07', 6.5, 6.5), ('2027-01-08', 9.5, 6.5))
    assert len(n10(_week(*better_friday), now=_N10_MONDAY + timedelta(days=1))) == 1


def test_n10_announces_another_night_when_the_first_one_turns_bad(n10):
    """The user kept Thursday free: a forecast that gives it up is worth a second message."""
    n10(_week(*_GOOD_THURSDAY))
    friday = (*_GOOD_THURSDAY[:3], ('2027-01-07', 2.0, 6.5), ('2027-01-08', 7.5, 6.5))
    sent = n10(_week(*friday), now=_N10_MONDAY + timedelta(days=1))
    assert len(sent) == 2 and sent[1][2].startswith('Friday night')


def test_n10_at_most_one_message_a_day(n10):
    """A forecast that changes its mind twice a day does not send two messages."""
    from utils import push_scheduler

    push_scheduler._mark_notified('u1', 'N10@site')
    assert n10(_week(*_GOOD_THURSDAY), loc={'id': 'site'}) == []


def test_n10_not_delivered_is_tried_again(monkeypatch):
    """No device received the message: the night is not remembered as announced."""
    from utils import push_scheduler

    monkeypatch.setattr(push_scheduler, '_send', lambda *_a, **_kw: False)
    clock = MagicMock(wraps=datetime)
    clock.now.side_effect = lambda tz=None: _N10_MONDAY.astimezone(tz)
    monkeypatch.setattr(push_scheduler, 'datetime', clock)
    push_scheduler._check_n10_best_night(_make_user(triggers={'N10': {'enabled': True}}), _week(*_GOOD_THURSDAY))
    assert push_scheduler._n10_announced == {}


def test_n10_each_site_has_its_own_best_night(n10):
    """Two watched locations: one message each, with the name of the place."""
    n10(_week(*_GOOD_THURSDAY), loc={'id': 'a', 'name': 'Alps', 'multi': True})
    sent = n10(_week(('2027-01-04', 7.0, 4.0)), loc={'id': 'b', 'name': 'Coast', 'multi': True})
    assert [row[0] for row in sent] == ['N10@a', 'N10@b']
    assert 'Thursday night' in sent[0][2] and 'Alps' in sent[0][2]
    assert 'Tonight' in sent[1][2] and 'Coast' in sent[1][2]


# ---------------------------------------------------------------------------
# N11 - Remarkable sky event (off by default)
# ---------------------------------------------------------------------------

_N11_NOON = datetime(2027, 11, 24, 11, 0, tzinfo=UTC)


def _conjunction(**changes):
    """Venus and Mars, closest at night below the horizon, seen that evening at 17:20 in Paris."""
    return {
        'event_type': 'Planetary Conjunction',
        'title': 'Venus - Mars Conjunction',
        'peak_time': '2027-11-25T01:41:00+01:00',
        'remarkable': True,
        'best_time': '2027-11-24T17:20:00+01:00',
        'best_altitude_degrees': 7.6,
        'raw_data': {'planet1': 'Venus', 'planet2': 'Mars'},
    } | changes


def _regulus(**changes):
    """Regulus hidden below the horizon and back at 20:10 in Paris."""
    return {
        'event_type': 'Lunar Occultation',
        'title': 'Lunar Occultation: Regulus',
        'peak_time': '2027-11-24T20:10:00+01:00',
        'remarkable': True,
        'contacts': {
            'disappearance': {'time': '2027-11-24T19:15:00+01:00', 'altitude_degrees': 1.0, 'visible': False},
            'reappearance': {'time': '2027-11-24T20:10:00+01:00', 'altitude_degrees': 9.4, 'visible': True},
        },
        'raw_data': {'planet1': 'Moon', 'planet2': 'Regulus'},
    } | changes


@pytest.fixture
def n11(monkeypatch):
    """Run the N11 check at a chosen moment; returns what was sent so far."""
    from utils import push_scheduler

    sent = []

    def send(user, trigger_key, title, body, url, **_kwargs):
        sent.append((trigger_key, title, body, url))
        return True

    monkeypatch.setattr(push_scheduler, '_send', send)

    def check(*events, now=_N11_NOON, loc=None, trigger=None, language='en', tz_name='Europe/Paris'):
        clock = MagicMock(wraps=datetime)
        clock.now.side_effect = lambda tz=None: now.astimezone(tz)
        monkeypatch.setattr(push_scheduler, 'datetime', clock)
        user = _make_user(triggers={'N11': {'enabled': True} if trigger is None else trigger})
        user.preferences['language'] = language
        push_scheduler._check_n11_remarkable(user, [{'events': list(events)}, None], tz_name, loc)
        return sent

    return check


def test_n11_is_off_until_the_user_turns_it_on(n11):
    """A missing preference means no notification."""
    assert n11(_conjunction(), trigger={}) == []
    assert n11(_conjunction(), trigger={'enabled': False}) == []


def test_n11_says_when_to_look_and_how_high(n11):
    """The evening when the pair is seen, not the closest moment, below the horizon."""
    sent = n11(_conjunction())
    assert sent == [
        (
            'N11',
            'Remarkable sky event',
            'Venus - Mars Conjunction at 17:20 (in 5 h), 8° high',
            '/#forecast-astro/calendar',
        )
    ]


def test_n11_an_occultation_gives_the_contact_that_is_seen(n11):
    assert ' 20:10' in n11(_regulus())[0][2] and ' 9° high' in n11(_regulus())[0][2]


def test_n11_speaks_the_language_of_the_user(n11):
    """The title comes from the keys: the cache is written in English."""
    body = n11(_conjunction(), language='fr')[0][2]
    assert 'Vénus' in body and 'Conjunction' not in body and '{' not in body


def test_n11_close_to_the_moment_counts_in_minutes(n11):
    assert '20 min' in n11(_conjunction(), now=datetime(2027, 11, 24, 16, 0, tzinfo=UTC))[0][2]


def test_n11_lunar_x(n11):
    event = {
        'event_type': 'Lunar X',
        'title': 'Lunar X and V',
        'peak_time': '2027-11-24T19:00:00+01:00',
        'remarkable': True,
        'raw_data': {'event': 'lunar_x', 'best_moon_altitude_deg': 31.4},
    }
    assert '31° high' in n11(event)[0][2]


def test_n11_each_event_is_sent_once(n11):
    """Also when a new calculation moves its moment, past midnight UTC included."""
    late = _conjunction(best_time='2027-11-25T00:59:30+01:00')
    n11(late, trigger={'enabled': True, 'lead_minutes': 1440})
    moved = _conjunction(best_time='2027-11-25T01:00:30+01:00')
    assert len(n11(moved, trigger={'enabled': True, 'lead_minutes': 1440})) == 1
    # The same pair a year later is another event
    again = _conjunction(best_time='2028-11-24T17:20:00+01:00')
    assert len(n11(again, now=datetime(2028, 11, 24, 11, 0, tzinfo=UTC))) == 2


def test_n11_two_events_go_out_one_after_the_other(n11):
    assert len(n11(_conjunction(), _regulus())) == 1
    assert [body.split(' at ')[0] for _key, _title, body, _url in n11(_conjunction(), _regulus())] == [
        'Venus - Mars Conjunction',
        'Lunar Occultation: Regulus',
    ]


@pytest.mark.parametrize(
    'event',
    [
        _conjunction(remarkable=False),
        _conjunction(event_type='Planetary Opposition'),
        _conjunction(best_time='2027-11-24T11:59:00+01:00'),
        _conjunction(best_time='2027-11-25T17:20:00+01:00'),
        _conjunction(best_altitude_degrees=None),
        _conjunction(best_time='soon'),
    ],
    ids=['ordinary', 'other kind', 'past', 'beyond the lead time', 'no altitude', 'unreadable time'],
)
def test_n11_says_nothing(n11, event):
    assert n11(event) == []


def test_n11_not_delivered_is_tried_again(monkeypatch, n11):
    """No device received the message: the event is not remembered as announced."""
    from utils import push_scheduler

    monkeypatch.setattr(push_scheduler, '_send', lambda *_a, **_kw: False)
    n11(_conjunction())
    assert push_scheduler._n11_announced == {('u1', 'N11'): {}}


def test_n11_each_site_is_told_with_its_name(n11):
    n11(_conjunction(), loc={'id': 'a', 'name': 'Alps', 'multi': True})
    sent = n11(_conjunction(), loc={'id': 'b', 'name': 'Coast', 'multi': True}, tz_name=None)
    assert [row[0] for row in sent] == ['N11@a', 'N11@b']
    assert 'Alps' in sent[0][2] and 'Coast' in sent[1][2] and '16:20' in sent[1][2]


# ---------------------------------------------------------------------------
# N12 - New supernova or nova observable tonight (off by default)
# ---------------------------------------------------------------------------

_N12_NOON = datetime(2027, 1, 1, 11, 0, tzinfo=UTC)
_ALPS = {'id': 'a', 'name': 'Alps', 'timezone': 'Europe/Paris'}
_COAST = {'id': 'b', 'name': 'Coast', 'timezone': 'Europe/Lisbon'}


def _new_object(name='2026ahvu', **more):
    return {
        'id': f'transient-{name}',
        'name': f'SN {name}',
        'kind': 'supernova',
        'magnitude': 12.34,
        'nearby': False,
        'galaxy': 'M 101',
        'observable': True,
        'max_altitude': 62,
        'best_time': '2027-01-01T23:40+01:00',
        'news_at': (_N12_NOON - timedelta(days=1)).isoformat(),
        **more,
    }


@pytest.fixture
def n12(monkeypatch):
    """Run the N12 check at a chosen moment; returns what was sent so far."""
    from skytonight import transients_tonight
    from utils import push_scheduler

    sent = []
    delivered = {'ok': True}

    def send(user, trigger_key, title, body, url, **_kwargs):
        sent.append((trigger_key, title, body, url))
        return delivered['ok']

    monkeypatch.setattr(push_scheduler, '_send', send)

    def check(*objects, now=_N12_NOON, locations=(_ALPS,), trigger=None, language='en', ok=True):
        delivered['ok'] = ok
        clock = MagicMock(wraps=datetime)
        clock.now.side_effect = lambda tz=None: now.astimezone(tz)
        monkeypatch.setattr(push_scheduler, 'datetime', clock)
        by_place = objects[0] if objects and isinstance(objects[0], dict) and 'a' in objects[0] else {}
        monkeypatch.setattr(
            transients_tonight, 'tonight', lambda place, _now: {'objects': by_place.get(place['id'], list(objects))}
        )
        user = _make_user(triggers={'N12': {'enabled': True} if trigger is None else trigger})
        user.preferences['language'] = language
        push_scheduler._check_n12_new_object(user, list(locations), len(locations) > 1)
        return sent

    return check


def test_n12_is_off_until_the_user_turns_it_on(n12):
    """A missing preference means no notification, and nothing is computed."""
    assert n12(_new_object(), trigger={}) == []
    assert n12(_new_object(), trigger={'enabled': False}) == []


def test_n12_names_the_object_and_says_when_to_look(n12):
    """The magnitude is given as the one of the discovery."""
    assert n12(_new_object()) == [
        (
            'N12:transient-2026ahvu',
            'New supernova to see tonight',
            'SN 2026ahvu (M 101): magnitude 12.3 when found, 62\u00b0 high at 23:40',
            '/#skytonight/skytonight-transients',
        )
    ]


@pytest.mark.parametrize('language', ['en', 'fr', 'es', 'de', 'it', 'pt', 'ca'])
def test_n12_in_every_language(n12, language):
    """Both kinds and both bodies have their text, with no placeholder left."""
    sent = n12(_new_object(kind='nova', galaxy=''), language=language)
    sent = n12(_new_object('2026ab', magnitude=17.0, nearby=True), language=language)
    assert len(sent) == 2
    for _key, title, body, _url in sent:
        assert '{' not in title + body and 'push_n12' not in title + body


def test_n12_once_per_object(n12):
    """The next poll brings the next object, never the same one again."""
    first, second = _new_object('2026aa'), _new_object('2026ab')
    assert len(n12(first, second)) == 1
    assert len(n12(first, second)) == 2
    assert [row[0] for row in n12(first, second)] == ['N12:transient-2026aa', 'N12:transient-2026ab']


def test_n12_not_delivered_is_tried_again(n12):
    """No device received the message: the object is not remembered as announced."""
    n12(_new_object(), ok=False)
    assert len(n12(_new_object())) == 2


@pytest.mark.parametrize(
    'more',
    [
        {'observable': False},
        {'magnitude': 13.1},
        {'kind': 'unclassified'},
        {'kind': 'cataclysmic'},
        {'news_at': (_N12_NOON - timedelta(days=4)).isoformat()},
    ],
)
def test_n12_what_is_not_announced(n12, more):
    """Not visible from here, too faint, not known to be one, or no longer news."""
    assert n12(_new_object(**more)) == []


def test_n12_follows_the_limit_of_the_user(n12):
    """The magnitude chosen in My settings; a nearby supernova goes past it, and says why."""
    assert len(n12(_new_object(magnitude=15.0), trigger={'enabled': True, 'magnitude_limit': 15})) == 1
    sent = n12(_new_object('2026ab', magnitude=17.5, nearby=True))
    assert 'nearby galaxy' in sent[1][2] and '17.5' in sent[1][2]


@pytest.mark.parametrize(('hour', 'count'), [(7, 0), (8, 1), (19, 1), (20, 0), (23, 0)])
def test_n12_by_day_only(n12, hour, count):
    """News, not an alarm: nobody is woken up (Paris is one hour ahead of UTC in winter)."""
    assert len(n12(_new_object(), now=_N12_NOON.replace(hour=hour))) == count


def test_n12_first_site_that_sees_it(n12):
    """One message for the user, not one per site, with the name of the site."""
    sent = n12({'a': [_new_object(observable=False)], 'b': [_new_object()]}, locations=(_ALPS, _COAST))
    assert len(sent) == 1 and 'Coast' in sent[0][2]
    assert len(n12({'a': [_new_object()], 'b': [_new_object()]}, locations=(_ALPS, _COAST))) == 1


# ---------------------------------------------------------------------------
# _send - delivery and dead-subscription cleanup
# ---------------------------------------------------------------------------


def test_send_delivers_to_all_subscriptions_and_marks_notified(monkeypatch):
    from utils import push_manager, push_scheduler

    delivered = []
    monkeypatch.setattr(
        push_manager, 'send_push', lambda sub_info, payload, **kw: delivered.append(sub_info['endpoint']) or True
    )

    user = _make_user(
        subscriptions=[
            {'endpoint': 'https://push.example.com/1', 'keys': {}},
            {'endpoint': 'https://push.example.com/2', 'keys': {}},
        ]
    )
    assert push_scheduler._send(user, 'N7', 'Aurora Alert', 'Kp 6.5', '/aurora') is True

    assert sorted(delivered) == ['https://push.example.com/1', 'https://push.example.com/2']
    assert push_scheduler._was_recently_notified('u1', 'N7', 60)


def test_send_skips_user_with_no_subscriptions(monkeypatch):
    from utils import push_manager, push_scheduler

    delivered = []
    monkeypatch.setattr(push_manager, 'send_push', lambda *a: delivered.append(1) or True)

    assert push_scheduler._send(_make_user(subscriptions=[]), 'N7', 'Title', 'Body', '/url') is False

    assert not delivered


def test_send_removes_dead_subscriptions(monkeypatch):
    from utils import push_manager, push_scheduler

    monkeypatch.setattr(
        push_manager,
        'send_push',
        lambda sub_info, payload, **kw: sub_info['endpoint'] != 'https://push.example.com/dead',
    )

    cleanup_calls = []
    monkeypatch.setattr(push_scheduler, '_cleanup_dead_subscriptions', lambda u, eps: cleanup_calls.append(eps))

    user = _make_user(
        subscriptions=[
            {'endpoint': 'https://push.example.com/alive', 'keys': {}},
            {'endpoint': 'https://push.example.com/dead', 'keys': {}},
        ]
    )
    push_scheduler._send(user, 'N1', 'Title', 'Body', '/url')

    assert cleanup_calls == [['https://push.example.com/dead']]


def test_send_does_not_call_cleanup_when_all_succeed(monkeypatch):
    from utils import push_manager, push_scheduler

    monkeypatch.setattr(push_manager, 'send_push', lambda *a, **kw: True)

    cleanup_calls = []
    monkeypatch.setattr(push_scheduler, '_cleanup_dead_subscriptions', lambda u, eps: cleanup_calls.append(eps))

    push_scheduler._send(_make_user(), 'N7', 'Title', 'Body', '/url')

    assert not cleanup_calls


# ---------------------------------------------------------------------------
# _cleanup_dead_subscriptions
# ---------------------------------------------------------------------------


def test_cleanup_removes_dead_endpoints_and_saves(monkeypatch):
    from utils import auth, push_scheduler

    saved = []
    monkeypatch.setattr(auth.user_manager, 'save_users', lambda: saved.append(1))
    monkeypatch.setattr(auth.user_manager, '_reload_users_if_changed', lambda: None)

    subs = [
        {'endpoint': 'https://push.example.com/alive', 'keys': {}},
        {'endpoint': 'https://push.example.com/dead', 'keys': {}},
    ]
    user = _make_user(subscriptions=list(subs))
    stored = _make_user(subscriptions=list(subs))  # the user table's own (fresher) copy
    monkeypatch.setitem(auth.user_manager.users, user.user_id, stored)

    push_scheduler._cleanup_dead_subscriptions(user, ['https://push.example.com/dead'])

    assert [s['endpoint'] for s in user.push_subscriptions] == ['https://push.example.com/alive']
    assert [s['endpoint'] for s in stored.push_subscriptions] == ['https://push.example.com/alive']
    assert saved


def test_cleanup_handles_all_dead(monkeypatch):
    from utils import auth, push_scheduler

    monkeypatch.setattr(auth.user_manager, 'save_users', lambda: None)

    user = _make_user(
        subscriptions=[
            {'endpoint': 'https://push.example.com/dead1', 'keys': {}},
            {'endpoint': 'https://push.example.com/dead2', 'keys': {}},
        ]
    )
    push_scheduler._cleanup_dead_subscriptions(
        user, ['https://push.example.com/dead1', 'https://push.example.com/dead2']
    )

    assert user.push_subscriptions == []


# ---------------------------------------------------------------------------
# Lifecycle / lock / poll loop
# ---------------------------------------------------------------------------


def test_send_does_not_mark_notified_when_all_deliveries_fail(monkeypatch):
    from utils import push_manager, push_scheduler

    monkeypatch.setattr(push_manager, 'send_push', lambda *a, **kw: False)
    push_scheduler._send(_make_user(), 'N7', 'Title', 'Body', '/url')

    assert not push_scheduler._was_recently_notified('u1', 'N7', 60)


def test_send_keeps_the_devices_and_retries_when_the_service_does_not_answer(monkeypatch):
    """An outage of the push service neither removes a device nor counts as a notification sent."""
    from utils import push_manager, push_scheduler

    monkeypatch.setattr(push_manager, 'send_push', lambda *a, **kw: None)
    cleanup_calls = []
    monkeypatch.setattr(push_scheduler, '_cleanup_dead_subscriptions', lambda u, eps: cleanup_calls.append(eps))
    push_scheduler._send(_make_user(), 'N7', 'Title', 'Body', '/url')

    assert cleanup_calls == []
    assert not push_scheduler._was_recently_notified('u1', 'N7', 60)


def test_each_poll_cycle_is_a_new_round_of_deliveries(monkeypatch):
    """A service left out of one cycle because it was slow is contacted again in the next one."""
    from utils import auth, push_scheduler

    monkeypatch.setattr(auth.user_manager, 'users', {})
    before = push_scheduler._round
    push_scheduler._poll()

    assert push_scheduler._round is not before


def test_load_cache_returns_none_on_exception(monkeypatch):
    from utils import push_scheduler

    class _FailingCacheModule:
        @staticmethod
        def load_shared_cache_entry(_k):
            raise RuntimeError('boom')

    monkeypatch.setitem(sys.modules, 'cache.cache_store', _FailingCacheModule)
    assert push_scheduler._load_cache('any') is None


def test_pick_active_plan_prefers_inside_night(monkeypatch):
    from observation import plan_my_night

    monkeypatch.setattr(
        plan_my_night,
        'list_user_plan_combination_ids',
        lambda _uid: [
            '/x/u1_plan_combo1.json',
            '/x/u1_plan_my_night.json',
        ],
    )
    monkeypatch.setattr(
        plan_my_night,
        'get_plan_with_timeline',
        lambda _uid, _u, combination_id=None: (
            {'state': 'current', 'timeline': {'is_inside_night': False}, 'plan': {}}
            if combination_id == 'combo1'
            else {'state': 'current', 'timeline': {'is_inside_night': True}, 'plan': {}}
        ),
    )

    payload = plan_my_night.pick_active_plan('u1', 'alice')
    assert payload is not None
    assert payload.get('timeline', {}).get('is_inside_night') is True


def test_push_scheduler_pick_active_plan_delegates_to_plan_my_night(monkeypatch):
    from observation import plan_my_night
    from utils import push_scheduler

    monkeypatch.setattr(plan_my_night, 'pick_active_plan', lambda uid, uname: {'state': 'current', 'who': (uid, uname)})
    assert push_scheduler._pick_active_plan('u1', 'alice') == {'state': 'current', 'who': ('u1', 'alice')}


def test_pick_active_plan_returns_none_when_import_fails(monkeypatch):
    import builtins

    from utils import push_scheduler

    real_import = builtins.__import__

    def _fake_import(name, *args, **kwargs):
        if name == 'observation.plan_my_night':
            raise ImportError('missing')
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', _fake_import)
    assert push_scheduler._pick_active_plan('u1', 'alice') is None


def test_poll_sets_any_active_night_and_calls_checks(monkeypatch):
    from utils import push_scheduler

    calls = []
    monkeypatch.setattr(push_scheduler, '_check_n7_aurora', lambda *a, **k: calls.append('n7'))
    monkeypatch.setattr(push_scheduler, '_check_n1_plan_start', lambda *a, **k: calls.append('n1'))
    monkeypatch.setattr(push_scheduler, '_check_n2_next_target', lambda *a, **k: calls.append('n2'))
    monkeypatch.setattr(push_scheduler, '_check_n6_darkness', lambda *a, **k: calls.append('n6'))
    monkeypatch.setattr(push_scheduler, '_check_n3_iss', lambda *a, **k: calls.append('n3'))
    monkeypatch.setattr(push_scheduler, '_check_n4_n5_eclipse', lambda *a, **k: calls.append('n45'))
    monkeypatch.setattr(push_scheduler, '_check_n8_css', lambda *a, **k: calls.append('n8'))
    monkeypatch.setattr(push_scheduler, '_check_n9_solsys_window', lambda *a, **k: calls.append('n9'))
    monkeypatch.setattr(push_scheduler, '_load_cache', lambda _k: {})
    monkeypatch.setattr(
        push_scheduler,
        '_pick_active_plan',
        lambda _uid, _name: {'state': 'current', 'timeline': {'is_inside_night': True}, 'plan': {}},
    )

    user = _make_user(user_id='u1', username='alice')
    fake_um = types.SimpleNamespace(users={'u1': user}, _reload_users_if_changed=lambda: None)
    monkeypatch.setitem(sys.modules, 'utils.auth', types.SimpleNamespace(user_manager=fake_um))

    fake_location = {'id': 'loc1', 'name': 'Test Location'}
    fake_repo_config = types.SimpleNamespace(
        load_config=lambda: {'locations': [fake_location]},
        get_locations_for_user=lambda _config, _user: [fake_location],
    )
    monkeypatch.setitem(sys.modules, 'utils.repo_config', fake_repo_config)

    push_scheduler._poll()

    assert push_scheduler._any_active_night is True
    assert calls.count('n7') == 1
    assert calls.count('n45') == 1
    assert calls.count('n8') == 1
    assert calls.count('n9') == 1


def test_poll_skips_users_with_notifications_disabled_or_no_subscriptions(monkeypatch):
    from utils import push_scheduler

    called = []
    monkeypatch.setattr(push_scheduler, '_check_n7_aurora', lambda *a, **k: called.append(1))
    monkeypatch.setattr(push_scheduler, '_load_cache', lambda _k: {})
    monkeypatch.setattr(push_scheduler, '_pick_active_plan', lambda *_a, **_k: None)

    u_disabled = _make_user(user_id='u1', username='disabled')
    u_disabled.preferences = {'notifications': {'enabled': False, 'triggers': {}}}
    u_no_sub = _make_user(user_id='u2', username='nosub', subscriptions=[])

    fake_um = types.SimpleNamespace(users={'u1': u_disabled, 'u2': u_no_sub}, _reload_users_if_changed=lambda: None)
    monkeypatch.setitem(sys.modules, 'utils.auth', types.SimpleNamespace(user_manager=fake_um))

    push_scheduler._poll()
    assert not called


def test_start_does_not_spawn_when_lock_unavailable(monkeypatch):
    from utils import push_scheduler

    push_scheduler._scheduler_thread = None
    monkeypatch.setattr(push_scheduler, '_acquire_lock', lambda: False)

    push_scheduler.start()
    assert push_scheduler._scheduler_thread is None


def test_start_spawns_thread_and_stop_sets_event(monkeypatch):
    from utils import push_scheduler

    release_calls = []

    class _FakeThread:
        def __init__(self, target=None, name=None, daemon=None):
            self._alive = False
            self.target = target

        def start(self):
            self._alive = True

        def is_alive(self):
            return self._alive

    push_scheduler._scheduler_thread = None
    push_scheduler._stop_event.clear()
    monkeypatch.setattr(push_scheduler, '_acquire_lock', lambda: True)
    monkeypatch.setattr(push_scheduler.threading, 'Thread', _FakeThread)
    monkeypatch.setattr(push_scheduler, '_release_lock', lambda: release_calls.append(1))

    push_scheduler.start()
    assert push_scheduler._scheduler_thread is not None
    assert push_scheduler._scheduler_thread.is_alive() is True

    push_scheduler.stop()
    assert push_scheduler._stop_event.is_set() is True
    assert release_calls == [1]


def test_release_lock_handles_unlock_errors(fake_msvcrt, monkeypatch, tmp_path):
    from utils import push_scheduler

    lock_path = tmp_path / 'lock.tmp'
    fp = open(lock_path, 'w', encoding='utf-8')
    push_scheduler._lock_file = fp

    fake_msvcrt(push_scheduler, lambda *a, **k: (_ for _ in ()).throw(PermissionError('x')))

    push_scheduler._release_lock()
    assert push_scheduler._lock_file is None


def test_release_lock_handles_close_error_after_unlock_error(fake_msvcrt, monkeypatch):
    """Both the unlock call and the subsequent close() fail - the close-time error
    must be swallowed too, not left to propagate out of _release_lock()."""
    from utils import push_scheduler

    class _BrokenLockFile:
        def seek(self, _pos):
            pass

        def close(self):
            raise OSError("close also broken")

    push_scheduler._lock_file = _BrokenLockFile()

    fake_msvcrt(push_scheduler, lambda *a, **k: (_ for _ in ()).throw(PermissionError('x')))

    push_scheduler._release_lock()  # must not raise
    assert push_scheduler._lock_file is None


def test_acquire_lock_success_and_failure(fake_msvcrt, monkeypatch, tmp_path):
    from utils import push_scheduler

    fake_constants = types.SimpleNamespace(DATA_DIR_CACHE=str(tmp_path))
    monkeypatch.setitem(sys.modules, 'utils.constants', fake_constants)
    fake_msvcrt(push_scheduler, lambda *a, **k: None)

    assert push_scheduler._acquire_lock() is True
    assert push_scheduler._lock_file is not None
    push_scheduler._release_lock()

    fake_msvcrt(push_scheduler, lambda *a, **k: (_ for _ in ()).throw(OSError('busy')))
    assert push_scheduler._acquire_lock() is False


# ---------------------------------------------------------------------------
# Additional branch coverage
# ---------------------------------------------------------------------------


def test_n7_non_numeric_kp_skips(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    cache = {'current': {'kp_index': 'not-a-number', 'visibility_level': 'Low'}}
    push_scheduler._check_n7_aurora(_make_user(), cache)
    assert not send_calls


def test_n1_disabled_skips(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    user = _make_user(triggers={'N1': {'enabled': False}})
    payload = {
        'state': 'pending',
        'timeline': {'is_inside_night': False},
        'plan': {'night_start': _now_iso(minutes=10)},
    }
    push_scheduler._check_n1_plan_start(user, payload)
    assert not send_calls


def test_n1_no_night_start_skips(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    payload = {'state': 'pending', 'timeline': {'is_inside_night': False}, 'plan': {}}
    push_scheduler._check_n1_plan_start(_make_user(), payload)
    assert not send_calls


def test_n1_naive_datetime_handled(monkeypatch):
    """Naive datetime in night_start is treated as UTC."""
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    from datetime import datetime, timedelta

    # Naive ISO string (no +00:00)
    naive_start = (datetime.now(UTC) + timedelta(minutes=5)).strftime('%Y-%m-%dT%H:%M:%S')
    payload = {'state': 'pending', 'timeline': {'is_inside_night': False}, 'plan': {'night_start': naive_start}}
    push_scheduler._check_n1_plan_start(_make_user(), payload)
    assert len(send_calls) == 1


def test_n1_exception_in_date_parsing_swallowed(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    payload = {'state': 'pending', 'timeline': {'is_inside_night': False}, 'plan': {'night_start': 'not-a-date'}}
    push_scheduler._check_n1_plan_start(_make_user(), payload)
    assert not send_calls  # Exception handled gracefully


def test_n2_disabled_skips(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    user = _make_user(triggers={'N2': {'enabled': False}})
    payload = {
        'state': 'active',
        'timeline': {'is_inside_night': True},
        'plan': {'entries': [{'id': 'e1', 'name': 'M42', 'timeline_start': _now_iso(minutes=3), 'done': False}]},
    }
    push_scheduler._check_n2_next_target(user, payload)
    assert not send_calls


def test_n2_past_entry_skipped(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    payload = {
        'state': 'active',
        'timeline': {'is_inside_night': True},
        'plan': {'entries': [{'id': 'e1', 'name': 'M42', 'timeline_start': _now_iso(minutes=-10), 'done': False}]},
    }
    push_scheduler._check_n2_next_target(_make_user(), payload)
    assert not send_calls


def test_n2_no_start_str_entry_skipped(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    payload = {
        'state': 'active',
        'timeline': {'is_inside_night': True},
        'plan': {'entries': [{'id': 'e1', 'name': 'M42', 'done': False}]},
    }
    push_scheduler._check_n2_next_target(_make_user(), payload)
    assert not send_calls


def test_n2_bad_date_exception_swallowed(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    payload = {
        'state': 'active',
        'timeline': {'is_inside_night': True},
        'plan': {'entries': [{'id': 'e1', 'name': 'M42', 'timeline_start': 'not-a-date', 'done': False}]},
    }
    push_scheduler._check_n2_next_target(_make_user(), payload)
    assert not send_calls


def test_n6_no_cache_skips(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    push_scheduler._check_n6_darkness(_make_user(), None)
    assert not send_calls


def test_n6_disabled_skips(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    user = _make_user(triggers={'N6': {'enabled': False}})
    push_scheduler._check_n6_darkness(user, {'next_astronomical_dusk_utc': _now_iso(minutes=10)})
    assert not send_calls


def test_n6_no_dusk_str_skips(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    push_scheduler._check_n6_darkness(_make_user(), {'location': {}})
    assert not send_calls


def test_n6_exception_in_parsing_swallowed(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    push_scheduler._check_n6_darkness(_make_user(), {'next_astronomical_dusk_utc': 'bad-date'})
    assert not send_calls


def test_n6_naive_dusk_handled(monkeypatch):
    from datetime import datetime, timedelta

    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    naive = (datetime.now(UTC) + timedelta(minutes=5)).strftime('%Y-%m-%dT%H:%M:%S')
    push_scheduler._check_n6_darkness(_make_user(), {'next_astronomical_dusk_utc': naive})
    assert len(send_calls) == 1


def test_n3_no_cache_skips(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    push_scheduler._check_n3_iss(_make_user(), None)
    assert not send_calls


def test_n3_disabled_skips(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    user = _make_user(triggers={'N3': {'enabled': False}})
    push_scheduler._check_n3_iss(user, {'solar_transits': [{'start_time': _now_iso(minutes=5)}], 'lunar_transits': []})
    assert not send_calls


def test_n3_transit_outside_lead_no_notification(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    cache = {'solar_transits': [{'start_time': _now_iso(minutes=30)}], 'lunar_transits': []}
    push_scheduler._check_n3_iss(_make_user(), cache)
    assert not send_calls


def test_n3_cooldown_active_skips(monkeypatch):
    from utils import push_scheduler

    push_scheduler._mark_notified('u1', 'N3')
    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    cache = {'solar_transits': [{'start_time': _now_iso(minutes=5)}], 'lunar_transits': []}
    push_scheduler._check_n3_iss(_make_user(), cache)
    assert not send_calls


def test_n3_no_start_str_in_transit_skipped(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    cache = {'solar_transits': [{}], 'lunar_transits': [{}]}
    push_scheduler._check_n3_iss(_make_user(), cache)
    assert not send_calls


def test_n3_bad_timestamp_in_transit_swallowed(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    cache = {'solar_transits': [{'start_time': 'bad-date'}], 'lunar_transits': []}
    push_scheduler._check_n3_iss(_make_user(), cache)
    assert not send_calls


def test_n4n5_disabled_skips(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    user = _make_user(triggers={'N4': {'enabled': False}, 'N5': {'enabled': False}})
    push_scheduler._check_n4_n5_eclipse(
        user,
        {'solar_eclipse': {'peak_time': _now_iso(minutes=20)}},
        {'lunar_eclipse': {'peak_time': _now_iso(minutes=20)}},
    )
    assert not send_calls


def test_n4_no_peak_time_skips(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    push_scheduler._check_n4_n5_eclipse(_make_user(), None, {'lunar_eclipse': {}})
    assert not send_calls


def test_n4_bad_peak_time_exception_swallowed(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    push_scheduler._check_n4_n5_eclipse(_make_user(), None, {'lunar_eclipse': {'peak_time': 'bad-date'}})
    assert not send_calls


def test_cleanup_exception_handler(monkeypatch):
    """_cleanup_dead_subscriptions swallows exceptions raised by modify_user itself.

    The user here is a bare MagicMock, not one registered in the real user_manager, so
    modify_user() would normally just find no matching id and return None without
    raising - patching modify_user directly is what actually exercises the except path.
    """
    from utils import auth, push_scheduler

    monkeypatch.setattr(
        auth.user_manager, 'modify_user', lambda user_id, fn: (_ for _ in ()).throw(Exception('db fail'))
    )
    user = _make_user(subscriptions=[{'endpoint': 'https://push.example.com/dead', 'keys': {}}])
    # Should not raise
    push_scheduler._cleanup_dead_subscriptions(user, ['https://push.example.com/dead'])


def test_load_cache_returns_none_when_entry_is_none(monkeypatch):
    from utils import push_scheduler

    class _NullCacheModule:
        @staticmethod
        def load_shared_cache_entry(_k):
            return None

    monkeypatch.setitem(sys.modules, 'cache.cache_store', _NullCacheModule)
    result = push_scheduler._load_cache('any')
    assert result is None


def test_pick_active_plan_no_plan_files(monkeypatch):
    from observation import plan_my_night

    monkeypatch.setattr(plan_my_night, 'list_user_plan_combination_ids', lambda _uid: [])
    monkeypatch.setattr(plan_my_night, 'get_plan_with_timeline', lambda *a, **k: {})
    assert plan_my_night.pick_active_plan('u1', 'alice') is None


def test_pick_active_plan_state_none_excluded(monkeypatch):
    """Plans with state='none' are excluded from candidates."""
    from observation import plan_my_night

    monkeypatch.setattr(plan_my_night, 'list_user_plan_combination_ids', lambda _uid: ['/x/u1_plan_my_night.json'])
    monkeypatch.setattr(
        plan_my_night,
        'get_plan_with_timeline',
        lambda *a, **k: {'state': 'none', 'timeline': {'is_inside_night': False}},
    )
    assert plan_my_night.pick_active_plan('u1', 'alice') is None


def test_pick_active_plan_exception_loading_plan(monkeypatch):
    """Exception when loading a plan is swallowed."""
    from observation import plan_my_night

    monkeypatch.setattr(plan_my_night, 'list_user_plan_combination_ids', lambda _uid: ['/x/u1_plan_my_night.json'])

    def _boom(*a, **k):
        raise RuntimeError('boom')

    monkeypatch.setattr(plan_my_night, 'get_plan_with_timeline', _boom)
    assert plan_my_night.pick_active_plan('u1', 'alice') is None


def test_start_skips_when_thread_already_alive(monkeypatch):
    """start() is a no-op if scheduler thread is alive."""
    from utils import push_scheduler

    alive_thread = MagicMock()
    alive_thread.is_alive.return_value = True
    push_scheduler._scheduler_thread = alive_thread
    acquire_calls = []
    monkeypatch.setattr(push_scheduler, '_acquire_lock', lambda: acquire_calls.append(True) or True)
    push_scheduler.start()
    assert not acquire_calls  # Lock not acquired because thread already alive


def test_poll_no_night_start_skips_active_check(monkeypatch):
    """is_inside_night=False and no night_start → False branch."""
    from utils import push_scheduler

    calls = []
    monkeypatch.setattr(push_scheduler, '_check_n7_aurora', lambda *a, **k: calls.append('n7'))
    monkeypatch.setattr(push_scheduler, '_check_n1_plan_start', lambda *a, **k: None)
    monkeypatch.setattr(push_scheduler, '_check_n2_next_target', lambda *a, **k: None)
    monkeypatch.setattr(push_scheduler, '_check_n6_darkness', lambda *a, **k: None)
    monkeypatch.setattr(push_scheduler, '_check_n3_iss', lambda *a, **k: None)
    monkeypatch.setattr(push_scheduler, '_check_n4_n5_eclipse', lambda *a, **k: None)
    monkeypatch.setattr(push_scheduler, '_load_cache', lambda _k: {})
    monkeypatch.setattr(
        push_scheduler,
        '_pick_active_plan',
        lambda _uid, _name: {
            'state': 'current',
            'timeline': {'is_inside_night': False},
            'plan': {},  # no night_start key
        },
    )
    user = _make_user(user_id='u1', username='alice')
    fake_um = types.SimpleNamespace(users={'u1': user}, _reload_users_if_changed=lambda: None)
    monkeypatch.setitem(sys.modules, 'utils.auth', types.SimpleNamespace(user_manager=fake_um))

    push_scheduler._poll()

    assert calls.count('n7') == 1
    assert push_scheduler._any_active_night is False


def test_run_calls_poll_once_then_exits(monkeypatch):
    """_run() executes loop body once then exits when stop event set."""
    from utils import push_scheduler

    push_scheduler._stop_event.clear()
    poll_calls = []

    def _poll_and_stop():
        poll_calls.append(1)
        push_scheduler._stop_event.set()

    monkeypatch.setattr(push_scheduler, '_poll', _poll_and_stop)
    push_scheduler._run()
    push_scheduler._stop_event.clear()

    assert poll_calls == [1]


def test_acquire_lock_open_fails_returns_false(monkeypatch, tmp_path):
    """open() raises → _lock_file stays None → if block skipped → return False."""
    import builtins

    from utils import push_scheduler

    push_scheduler._lock_file = None

    real_open = builtins.open

    def _failing_open(path, *args, **kwargs):
        if 'push_scheduler.lock' in str(path):
            raise OSError('permission denied')
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, 'open', _failing_open)
    fake_constants = types.SimpleNamespace(DATA_DIR_CACHE=str(tmp_path))
    monkeypatch.setitem(sys.modules, 'utils.constants', fake_constants)

    result = push_scheduler._acquire_lock()

    assert result is False
    assert push_scheduler._lock_file is None


def test_poll_fast_mode_via_pending_night(monkeypatch):
    """Poll detects a plan with night starting within 30 min and sets any_active."""
    from datetime import datetime, timedelta

    from utils import push_scheduler

    soon_start = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()

    for fn in (
        '_check_n7_aurora',
        '_check_n1_plan_start',
        '_check_n2_next_target',
        '_check_n6_darkness',
        '_check_n3_iss',
        '_check_n4_n5_eclipse',
    ):
        monkeypatch.setattr(push_scheduler, fn, lambda *a, **k: None)
    monkeypatch.setattr(push_scheduler, '_load_cache', lambda _k: {})
    monkeypatch.setattr(
        push_scheduler,
        '_pick_active_plan',
        lambda _uid, _name: {
            'state': 'current',
            'timeline': {'is_inside_night': False},
            'plan': {'night_start': soon_start},
        },
    )

    user = _make_user(user_id='u1', username='alice')
    fake_um = types.SimpleNamespace(users={'u1': user}, _reload_users_if_changed=lambda: None)
    monkeypatch.setitem(sys.modules, 'utils.auth', types.SimpleNamespace(user_manager=fake_um))

    push_scheduler._poll()
    assert push_scheduler._any_active_night is True


# ---------------------------------------------------------------------------
# Additional branch coverage tests
# ---------------------------------------------------------------------------


def test_n2_skips_when_payload_none(monkeypatch):
    """_check_n2_next_target returns early when payload is None."""
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    push_scheduler._check_n2_next_target(_make_user(), None)
    assert not send_calls


def test_n2_skips_when_state_none(monkeypatch):
    """_check_n2_next_target returns early when state='none'."""
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    push_scheduler._check_n2_next_target(_make_user(), {'state': 'none'})
    assert not send_calls


def test_n2_naive_datetime_in_entry_gets_utc(monkeypatch):
    """naive timeline_start is treated as UTC (tzinfo=None branch)."""
    from datetime import datetime, timedelta

    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    soon = (datetime.now(UTC) + timedelta(minutes=3)).strftime('%Y-%m-%dT%H:%M:%S')  # naive
    plan_payload = {
        'state': 'current',
        'timeline': {'is_inside_night': True},
        'plan': {'entries': [{'done': False, 'timeline_start': soon, 'name': 'M31', 'id': 'x_naive'}]},
    }
    # Clear N2 notified state so cooldown doesn't interfere
    push_scheduler._n2_notified.clear()
    push_scheduler._check_n2_next_target(_make_user(), plan_payload)
    assert len(send_calls) == 1


def test_n6_bad_timezone_name_falls_back_to_empty(monkeypatch):
    """ZoneInfo(bad_tz_name) raises, dusk_local_time falls back to ''."""
    from datetime import datetime, timedelta

    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    # Clear cooldown
    push_scheduler._last_sent.pop(_make_user().user_id, None)
    soon = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
    cache = {
        'next_astronomical_dusk_utc': soon,
        'location': {'timezone': 'NOT/A_REAL_TIMEZONE'},
    }
    push_scheduler._check_n6_darkness(_make_user(), cache)
    # Should not raise; _send may be called with dusk_local_time=''


def test_n3_solar_naive_datetime_gets_utc(monkeypatch):
    """naive solar transit start_time is replaced with UTC."""
    from datetime import datetime, timedelta

    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    push_scheduler._last_sent.clear()
    soon = (datetime.now(UTC) + timedelta(minutes=5)).strftime('%Y-%m-%dT%H:%M:%S')  # naive
    cache = {'solar_transits': [{'start_time': soon}], 'lunar_transits': []}
    push_scheduler._check_n3_iss(_make_user(), cache)
    assert len(send_calls) == 1


def test_n3_lunar_naive_datetime_gets_utc(monkeypatch):
    """naive lunar transit start_time is replaced with UTC."""
    from datetime import datetime, timedelta

    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    push_scheduler._last_sent.clear()
    soon = (datetime.now(UTC) + timedelta(minutes=5)).strftime('%Y-%m-%dT%H:%M:%S')  # naive
    cache = {'solar_transits': [], 'lunar_transits': [{'start_time': soon}]}
    push_scheduler._check_n3_iss(_make_user(), cache)
    assert len(send_calls) == 1


def test_n3_bad_lunar_timestamp_exception_swallowed(monkeypatch):
    """bad lunar transit timestamp is swallowed."""
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    cache = {'solar_transits': [], 'lunar_transits': [{'start_time': 'not-a-date'}]}
    push_scheduler._check_n3_iss(_make_user(), cache)
    assert not send_calls


def test_n4_naive_peak_datetime_gets_utc(monkeypatch):
    """naive peak_time in lunar eclipse data is replaced with UTC."""
    from datetime import datetime, timedelta

    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    push_scheduler._last_sent.clear()
    soon = (datetime.now(UTC) + timedelta(minutes=20)).strftime('%Y-%m-%dT%H:%M:%S')  # naive
    lunar_data = {'lunar_eclipse': {'peak_time': soon}}
    push_scheduler._check_n4_n5_eclipse(_make_user(), None, lunar_data)
    assert len(send_calls) == 1


def test_pick_active_plan_fallback_returns_current_state(monkeypatch):
    """when no candidate is_inside_night, return first with state='current'."""
    from observation import plan_my_night

    monkeypatch.setattr(
        plan_my_night,
        'list_user_plan_combination_ids',
        lambda _uid: [
            '/x/u1_plan_my_night.json',
            '/x/u1_plan_combo2.json',
        ],
    )
    monkeypatch.setattr(
        plan_my_night,
        'get_plan_with_timeline',
        lambda uid, uname, combination_id=None: {
            'state': 'current',
            'timeline': {'is_inside_night': False},
        },
    )
    result = plan_my_night.pick_active_plan('u1', 'alice')
    assert result is not None
    assert result['state'] == 'current'


def test_pick_active_plan_fallback_returns_first_candidate(monkeypatch):
    """when no candidate is state='current', return candidates[0]."""
    from observation import plan_my_night

    monkeypatch.setattr(plan_my_night, 'list_user_plan_combination_ids', lambda _uid: ['/x/u1_plan_my_night.json'])
    monkeypatch.setattr(
        plan_my_night,
        'get_plan_with_timeline',
        lambda uid, uname, combination_id=None: {
            'state': 'future',
            'timeline': {'is_inside_night': False},
        },
    )
    result = plan_my_night.pick_active_plan('u1', 'alice')
    assert result is not None
    assert result['state'] == 'future'


@pytest.mark.parametrize(
    'preferences',
    [
        None,
        {'notifications': None},
        {'notifications': {'triggers': None}},
        {'notifications': {'triggers': {'N7': None}}},
        {'notifications': {'triggers': {'N7': {'kp_threshold': 'high'}}}},
    ],
)
def test_poll_continues_after_an_account_that_fails(monkeypatch, preferences):
    """An account whose settings cannot be read costs only its own alerts."""
    from utils import push_scheduler

    sent = []
    monkeypatch.setattr(push_scheduler, '_send', lambda user, *a, **k: sent.append(user.username))
    monkeypatch.setattr(push_scheduler, '_t', lambda user, key, **k: key)
    monkeypatch.setattr(
        push_scheduler,
        '_load_cache',
        lambda key: {'current': {'kp_index': 9.0}} if key.startswith('aurora') else None,
    )
    monkeypatch.setattr(push_scheduler, '_pick_active_plan', lambda *_a: None)

    broken = _make_user(user_id='u1', username='broken')
    broken.preferences = preferences
    healthy = _make_user(user_id='u2', username='healthy')
    fake_um = types.SimpleNamespace(users={'u1': broken, 'u2': healthy}, _reload_users_if_changed=lambda: None)
    monkeypatch.setitem(sys.modules, 'utils.auth', types.SimpleNamespace(user_manager=fake_um))
    location = {'id': 'loc1', 'name': 'Site'}
    monkeypatch.setitem(
        sys.modules,
        'utils.repo_config',
        types.SimpleNamespace(load_config=lambda: {}, get_locations_for_user=lambda _config, _user: [location]),
    )

    push_scheduler._poll()

    assert 'healthy' in sent


def test_poll_survives_an_account_removed_meanwhile(monkeypatch):
    """An account deleted while the alerts are evaluated does not stop the others."""
    from utils import push_scheduler

    users = {f'u{n}': _make_user(user_id=f'u{n}', username=f'user{n}') for n in range(3)}
    evaluated = []

    def _pick(_user_id, username):
        evaluated.append(username)
        users.pop('u2', None)

    monkeypatch.setattr(push_scheduler, '_pick_active_plan', _pick)
    fake_um = types.SimpleNamespace(users=users, _reload_users_if_changed=lambda: None)
    monkeypatch.setitem(sys.modules, 'utils.auth', types.SimpleNamespace(user_manager=fake_um))
    monkeypatch.setitem(
        sys.modules,
        'utils.repo_config',
        types.SimpleNamespace(load_config=lambda: {}, get_locations_for_user=lambda _config, _user: []),
    )

    push_scheduler._poll()

    assert evaluated[:2] == ['user0', 'user1']


def test_poll_outer_exception_swallowed(monkeypatch):
    """outer exception in _poll() is caught and logged."""
    from utils import push_scheduler

    # Make user_manager import raise inside the poll try block
    bad_auth = types.SimpleNamespace(
        user_manager=types.SimpleNamespace(
            users={},
            _reload_users_if_changed=lambda: (_ for _ in ()).throw(RuntimeError('reload boom')),
        )
    )
    monkeypatch.setitem(sys.modules, 'utils.auth', bad_auth)
    push_scheduler._poll()  # Must not raise


def test_poll_bad_night_start_exception_swallowed(monkeypatch):
    """unparseable night_start causes inner exception that is swallowed."""
    from utils import push_scheduler

    for fn in (
        '_check_n7_aurora',
        '_check_n1_plan_start',
        '_check_n2_next_target',
        '_check_n6_darkness',
        '_check_n3_iss',
        '_check_n4_n5_eclipse',
    ):
        monkeypatch.setattr(push_scheduler, fn, lambda *a, **k: None)
    monkeypatch.setattr(push_scheduler, '_load_cache', lambda _k: {})
    monkeypatch.setattr(
        push_scheduler,
        '_pick_active_plan',
        lambda _uid, _name: {
            'state': 'current',
            'timeline': {'is_inside_night': False},
            'plan': {'night_start': 'NOT_A_DATE'},  # triggers except
        },
    )
    user = _make_user(user_id='u1', username='alice')
    fake_um = types.SimpleNamespace(users={'u1': user}, _reload_users_if_changed=lambda: None)
    monkeypatch.setitem(sys.modules, 'utils.auth', types.SimpleNamespace(user_manager=fake_um))
    push_scheduler._poll()  # Must not raise


def test_release_lock_when_no_lock_file(monkeypatch):
    """_release_lock() is a no-op when _lock_file is None."""
    from utils import push_scheduler

    push_scheduler._lock_file = None
    push_scheduler._release_lock()  # Must not raise


def test_n3_past_lunar_transit_not_added_to_candidates(monkeypatch):
    """→363: lunar transit in the PAST is not added to candidates (dt <= now)."""
    from datetime import datetime, timedelta

    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    push_scheduler._last_sent.clear()
    # Past transit → dt < now → loop continues without appending
    past = (datetime.now(UTC) - timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M:%SZ')
    cache = {'solar_transits': [], 'lunar_transits': [{'start_time': past}]}
    push_scheduler._check_n3_iss(_make_user(), cache)
    assert not send_calls  # No candidate → no notification


def test_poll_no_plan_skips_fast_mode_detection(monkeypatch):
    """→562: when plan_payload is None, fast-mode block is skipped."""
    from utils import push_scheduler

    for fn in (
        '_check_n7_aurora',
        '_check_n1_plan_start',
        '_check_n2_next_target',
        '_check_n6_darkness',
        '_check_n3_iss',
        '_check_n4_n5_eclipse',
    ):
        monkeypatch.setattr(push_scheduler, fn, lambda *a, **k: None)
    monkeypatch.setattr(push_scheduler, '_load_cache', lambda _k: {})
    monkeypatch.setattr(push_scheduler, '_pick_active_plan', lambda _uid, _name: None)
    user = _make_user(user_id='u1', username='alice')
    fake_um = types.SimpleNamespace(users={'u1': user}, _reload_users_if_changed=lambda: None)
    monkeypatch.setitem(sys.modules, 'utils.auth', types.SimpleNamespace(user_manager=fake_um))
    push_scheduler._poll()
    assert push_scheduler._any_active_night is False


def test_poll_night_start_naive_gets_utc(monkeypatch):
    """naive night_start string is given UTC tz (tzinfo=None branch)."""
    from datetime import datetime, timedelta

    from utils import push_scheduler

    for fn in (
        '_check_n7_aurora',
        '_check_n1_plan_start',
        '_check_n2_next_target',
        '_check_n6_darkness',
        '_check_n3_iss',
        '_check_n4_n5_eclipse',
    ):
        monkeypatch.setattr(push_scheduler, fn, lambda *a, **k: None)
    monkeypatch.setattr(push_scheduler, '_load_cache', lambda _k: {})
    # Naive datetime string for night_start, 10 min from now → active
    soon_naive = (datetime.now(UTC) + timedelta(minutes=10)).strftime('%Y-%m-%dT%H:%M:%S')
    monkeypatch.setattr(
        push_scheduler,
        '_pick_active_plan',
        lambda _uid, _name: {
            'state': 'current',
            'timeline': {'is_inside_night': False},
            'plan': {'night_start': soon_naive},  # naive
        },
    )
    user = _make_user(user_id='u1', username='alice')
    fake_um = types.SimpleNamespace(users={'u1': user}, _reload_users_if_changed=lambda: None)
    monkeypatch.setitem(sys.modules, 'utils.auth', types.SimpleNamespace(user_manager=fake_um))
    push_scheduler._poll()  # Must not raise


def test_poll_night_start_far_future_not_fast_mode(monkeypatch):
    """→562: secs_until > 30*60 → any_active stays False."""
    from datetime import datetime, timedelta

    from utils import push_scheduler

    for fn in (
        '_check_n7_aurora',
        '_check_n1_plan_start',
        '_check_n2_next_target',
        '_check_n6_darkness',
        '_check_n3_iss',
        '_check_n4_n5_eclipse',
    ):
        monkeypatch.setattr(push_scheduler, fn, lambda *a, **k: None)
    monkeypatch.setattr(push_scheduler, '_load_cache', lambda _k: {})
    far_future = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    monkeypatch.setattr(
        push_scheduler,
        '_pick_active_plan',
        lambda _uid, _name: {
            'state': 'current',
            'timeline': {'is_inside_night': False},
            'plan': {'night_start': far_future},  # 2h away → not inside 30-min window
        },
    )
    user = _make_user(user_id='u1', username='alice')
    fake_um = types.SimpleNamespace(users={'u1': user}, _reload_users_if_changed=lambda: None)
    monkeypatch.setitem(sys.modules, 'utils.auth', types.SimpleNamespace(user_manager=fake_um))
    push_scheduler._poll()
    assert push_scheduler._any_active_night is False


def test_release_lock_logger_failure_swallowed(monkeypatch):
    """nested logger error in _release_lock is silently swallowed."""
    from unittest.mock import MagicMock

    from utils import push_scheduler

    mock_file = MagicMock()
    mock_file.fileno.side_effect = OSError('fd closed')
    push_scheduler._lock_file = mock_file
    # Also patch the logger to raise when error() is called
    monkeypatch.setattr(push_scheduler.logger, 'error', lambda *a, **k: (_ for _ in ()).throw(ValueError('log closed')))
    push_scheduler._release_lock()  # Must not raise


# ---------------------------------------------------------------------------
# N8 - CSS transits
# ---------------------------------------------------------------------------


def test_n8_sends_for_upcoming_solar_transit(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    cache = {'solar_transits': [{'start_time': _now_iso(minutes=8)}], 'lunar_transits': []}
    push_scheduler._check_n8_css(_make_user(), cache)

    assert len(send_calls) == 1
    assert send_calls[0][1] == 'N8'
    assert 'solar' in send_calls[0][3].lower()


def test_n8_sends_for_upcoming_lunar_transit(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))

    cache = {'solar_transits': [], 'lunar_transits': [{'start_time': _now_iso(minutes=5)}]}
    push_scheduler._check_n8_css(_make_user(), cache)

    assert len(send_calls) == 1
    assert 'lunar' in send_calls[0][3].lower()


def test_n8_no_cache_skips(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    push_scheduler._check_n8_css(_make_user(), None)
    assert not send_calls


def test_n8_disabled_skips(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    user = _make_user(triggers={'N8': {'enabled': False}})
    push_scheduler._check_n8_css(user, {'solar_transits': [{'start_time': _now_iso(minutes=5)}], 'lunar_transits': []})
    assert not send_calls


def test_n8_transit_outside_lead_no_notification(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    cache = {'solar_transits': [{'start_time': _now_iso(minutes=30)}], 'lunar_transits': []}
    push_scheduler._check_n8_css(_make_user(), cache)
    assert not send_calls


def test_n8_cooldown_active_skips(monkeypatch):
    from utils import push_scheduler

    push_scheduler._mark_notified('u1', 'N8')
    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    cache = {'solar_transits': [{'start_time': _now_iso(minutes=5)}], 'lunar_transits': []}
    push_scheduler._check_n8_css(_make_user(), cache)
    assert not send_calls


def test_n8_no_start_str_in_transit_skipped(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    cache = {'solar_transits': [{}], 'lunar_transits': [{}]}
    push_scheduler._check_n8_css(_make_user(), cache)
    assert not send_calls


def test_n8_bad_solar_timestamp_exception_swallowed(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    cache = {'solar_transits': [{'start_time': 'bad-date'}], 'lunar_transits': []}
    push_scheduler._check_n8_css(_make_user(), cache)
    assert not send_calls


def test_n8_bad_lunar_timestamp_exception_swallowed(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    cache = {'solar_transits': [], 'lunar_transits': [{'start_time': 'not-a-date'}]}
    push_scheduler._check_n8_css(_make_user(), cache)
    assert not send_calls


def test_n8_naive_solar_datetime_gets_utc(monkeypatch):
    from datetime import datetime, timedelta

    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    push_scheduler._last_sent.clear()
    soon = (datetime.now(UTC) + timedelta(minutes=5)).strftime('%Y-%m-%dT%H:%M:%S')  # naive
    cache = {'solar_transits': [{'start_time': soon}], 'lunar_transits': []}
    push_scheduler._check_n8_css(_make_user(), cache)
    assert len(send_calls) == 1


def test_n8_no_upcoming_transits_skips(monkeypatch):
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    cache = {'solar_transits': [], 'lunar_transits': []}
    push_scheduler._check_n8_css(_make_user(), cache)
    assert not send_calls


def test_n8_past_solar_transit_not_added_to_candidates(monkeypatch):
    """Solar transit that already passed is not added to candidates."""
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    past = _now_iso(minutes=-30)
    cache = {'solar_transits': [{'start_time': past}], 'lunar_transits': []}
    push_scheduler._check_n8_css(_make_user(), cache)
    assert not send_calls


def test_n8_naive_lunar_datetime_gets_utc(monkeypatch):
    """Naive lunar transit datetime is treated as UTC before comparison."""
    from utils import push_scheduler

    push_scheduler._last_sent.clear()
    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    soon_naive = (datetime.now(UTC) + timedelta(minutes=5)).strftime('%Y-%m-%dT%H:%M:%S')
    cache = {'solar_transits': [], 'lunar_transits': [{'start_time': soon_naive}]}
    push_scheduler._check_n8_css(_make_user(), cache)
    assert len(send_calls) == 1


def test_n8_past_lunar_transit_not_added_to_candidates(monkeypatch):
    """Lunar transit that already passed is not added to candidates."""
    from utils import push_scheduler

    send_calls = []
    monkeypatch.setattr(push_scheduler, '_send', lambda *a, **kw: send_calls.append(a))
    past = _now_iso(minutes=-30)
    cache = {'solar_transits': [], 'lunar_transits': [{'start_time': past}]}
    push_scheduler._check_n8_css(_make_user(), cache)
    assert not send_calls


# ---------------------------------------------------------------------------
# Merged from former test_coverage_paths3.py
# ---------------------------------------------------------------------------


class TestAcquireLockCloseFailsOnCleanup:
    """outer except fires AND lock_file.close() also raises."""

    def test_close_failure_logged_and_false_returned(self, monkeypatch, tmp_path):
        from utils import push_scheduler

        push_scheduler._lock_file = None
        real_open = builtins.open

        class _BrokenLockFile:
            """Simulates a file where fileno() raises (locking fails) and close() also raises."""

            def fileno(self):
                raise OSError("pretend lock is busy")

            def close(self):
                raise OSError("close also broken")

            def write(self, _):
                pass

            def flush(self):
                pass

        def _patched_open(path, *args, **kwargs):
            if "push_scheduler.lock" in str(path):
                return _BrokenLockFile()
            return real_open(path, *args, **kwargs)

        monkeypatch.setattr(builtins, "open", _patched_open)

        result = push_scheduler._acquire_lock()
        assert result is False
        assert push_scheduler._lock_file is None


# ---------------------------------------------------------------------------
# Merged from former test_coverage_edge_cases.py
# ---------------------------------------------------------------------------


def test_push_scheduler_reuses_cached_location_payload_for_same_location(monkeypatch):
    from utils import push_scheduler

    load_calls = []

    monkeypatch.setattr(push_scheduler, "_pick_active_plan", lambda *_a, **_k: None)
    monkeypatch.setattr(push_scheduler, "_check_n1_plan_start", lambda *_a, **_k: None)
    monkeypatch.setattr(push_scheduler, "_check_n2_next_target", lambda *_a, **_k: None)
    monkeypatch.setattr(push_scheduler, "_check_n7_aurora", lambda *_a, **_k: None)
    monkeypatch.setattr(push_scheduler, "_check_n6_darkness", lambda *_a, **_k: None)
    monkeypatch.setattr(push_scheduler, "_check_n3_iss", lambda *_a, **_k: None)
    monkeypatch.setattr(push_scheduler, "_check_n8_css", lambda *_a, **_k: None)
    monkeypatch.setattr(push_scheduler, "_check_n4_n5_eclipse", lambda *_a, **_k: None)
    monkeypatch.setattr(push_scheduler, "_check_n9_solsys_window", lambda *_a, **_k: None)
    monkeypatch.setattr(push_scheduler, "_get_muted_location_ids", lambda _u: set())
    monkeypatch.setattr(push_scheduler, "_load_cache", lambda key: load_calls.append(key) or {})

    user1 = types.SimpleNamespace(
        user_id="u1",
        username="u1",
        preferences={"notifications": {"enabled": True}},
        push_subscriptions=[{"endpoint": "a"}],
    )
    user2 = types.SimpleNamespace(
        user_id="u2",
        username="u2",
        preferences={"notifications": {"enabled": True}},
        push_subscriptions=[{"endpoint": "b"}],
    )
    fake_um = types.SimpleNamespace(users={"u1": user1, "u2": user2}, _reload_users_if_changed=lambda: None)

    fake_auth = types.SimpleNamespace(user_manager=fake_um)
    fake_repo_config = types.SimpleNamespace(
        load_config=lambda: {},
        get_locations_for_user=lambda _cfg, _u: [{"id": "L1", "name": "Loc"}],
    )
    with patch.dict("sys.modules", {"utils.repo_config": fake_repo_config, "utils.auth": fake_auth}):
        push_scheduler._poll()

    # Two users watch the same location: each of its caches is read once for both.
    assert len(load_calls) == len(set(load_calls))
    assert {"aurora:L1", "solar_system_events:L1", "week_outlook:L1"} <= set(load_calls)


# ---------------------------------------------------------------------------
# Merged from former test_locations_coverage.py (TestHelperEdgeArcs)
# ---------------------------------------------------------------------------


def test_push_with_location_interpolates_for_multi(monkeypatch):
    from utils import push_scheduler

    captured = {}

    def fake_t(user, key, **kwargs):
        captured['key'] = key
        captured['kwargs'] = kwargs
        return f"{kwargs['body']} at {kwargs['location_name']}"

    monkeypatch.setattr(push_scheduler, '_t', fake_t)
    user = _make_user()
    result = push_scheduler._with_location(user, 'Darkness begins', 'Dark Site', True)
    assert result == 'Darkness begins at Dark Site'
    assert captured['key'] == 'push_location_suffix'


def test_push_with_location_multi_but_no_name():
    from utils import push_scheduler

    user = _make_user()
    assert push_scheduler._with_location(user, 'Body', None, True) == 'Body'


def test_posix_lock_is_a_non_blocking_exclusive_flock(fake_fcntl, monkeypatch, tmp_path):
    """On POSIX the push scheduler takes LOCK_EX | LOCK_NB, refuses a held lock, and unlocks on release."""
    from utils import push_scheduler

    fake_constants = types.SimpleNamespace(DATA_DIR_CACHE=str(tmp_path))
    monkeypatch.setitem(sys.modules, 'utils.constants', fake_constants)
    fake = fake_fcntl(push_scheduler)

    assert push_scheduler._acquire_lock() is True
    push_scheduler._release_lock()
    assert [op for _fd, op in fake.calls] == [fake.LOCK_EX | fake.LOCK_NB, fake.LOCK_UN]

    fake_fcntl(push_scheduler, flock=lambda fd, op: (_ for _ in ()).throw(BlockingIOError('held')))
    assert push_scheduler._acquire_lock() is False
    assert push_scheduler._lock_file is None
