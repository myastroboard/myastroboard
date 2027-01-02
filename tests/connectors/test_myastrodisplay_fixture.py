"""MyAstroDisplay test fixture: dev-only made-up events and plan in the summary."""

import json
import os
from datetime import UTC, datetime, timedelta

import pytest

from connectors import myastrodisplay_fixture as fixture

# 2026-12-09 21:30 in Paris
ANCHOR = datetime(2026, 12, 9, 20, 30, tzinfo=UTC)
SUMMARY = {'location': {'tz': 'Europe/Paris'}, 'events': [{'kind': 'real'}], 'plan': None, 'now': {'score': 50}}


@pytest.fixture
def write(tmp_path, monkeypatch):
    """Write the fixture file, anchored (modification time) at ANCHOR."""
    path = tmp_path / fixture.FIXTURE_FILE
    monkeypatch.setattr(fixture, 'fixture_path', lambda: str(path))

    def _write(data):
        path.write_text(json.dumps(data) if not isinstance(data, str) else data, encoding='utf-8')
        os.utime(path, (ANCHOR.timestamp(), ANCHOR.timestamp()))

    return _write


def test_fixture_file_lives_in_the_data_directory():
    """The fixture is read from the data directory, under its fixed file name."""
    assert fixture.fixture_path() == os.path.join(fixture.DATA_DIR, fixture.FIXTURE_FILE)


class TestGate:
    def test_nothing_changes_outside_debug_mode(self, write):
        """A production server (no debug) never reads the fixture, even when the file exists."""
        write({'events': [], 'plan': None})
        assert fixture.apply_fixture(SUMMARY, debug=False, now=ANCHOR) is SUMMARY

    def test_nothing_changes_without_a_file(self, write):
        """Debug mode alone changes nothing."""
        assert fixture.apply_fixture(SUMMARY, debug=True, now=ANCHOR) is SUMMARY

    def test_an_unreadable_file_changes_nothing(self, write):
        """Broken JSON, or JSON that is not an object, is ignored."""
        write('{not json')
        assert fixture.apply_fixture(SUMMARY, debug=True, now=ANCHOR) is SUMMARY
        write([1, 2])
        assert fixture.apply_fixture(SUMMARY, debug=True, now=ANCHOR) is SUMMARY

    def test_only_the_blocks_given_are_replaced(self, write):
        """A fixture with events only keeps the real plan, and the rest of the summary."""
        write({'events': []})
        result = fixture.apply_fixture({**SUMMARY, 'plan': {'state': 'real'}}, debug=True, now=ANCHOR)
        assert result['events'] == []
        assert result['plan'] == {'state': 'real'}
        assert result['now'] == {'score': 50}


class TestEvents:
    def test_unknown_timezone_falls_back_to_utc(self, write):
        """A summary whose location carries an unknown timezone shows the event times in UTC."""
        write({'events': [{'in_min': 15, 'kind': 'iss_pass'}]})
        summary = {**SUMMARY, 'location': {'tz': 'Not/AZone'}}
        events = fixture.apply_fixture(summary, debug=True, now=ANCHOR)['events']
        assert events[0]['t'] == '20:45'
        assert events[0]['at'] == '2026-12-09T20:45:00+00:00'

    def test_times_are_relative_to_the_file(self, write):
        """Each event lands ``in_min`` minutes after the file was saved, in the location's timezone."""
        write(
            {
                'events': [
                    {'in_min': 15, 'kind': 'iss_pass', 'title': 'ISS', 'importance': 'high', 'alert_min': 10},
                    {'in_min': -10, 'kind': 'aurora', 'title': 'Aurora', 'importance': 'low'},
                    {'kind': 'meteor_shower'},
                    'ignored',
                ]
            }
        )
        events = fixture.apply_fixture(SUMMARY, debug=True, now=ANCHOR)['events']
        assert [(e['kind'], e['t']) for e in events] == [
            ('aurora', '21:20'),
            ('meteor_shower', '21:30'),
            ('iss_pass', '21:45'),
        ]
        assert events[2] == {
            't': '21:45',
            'at': '2026-12-09T21:45:00+01:00',
            'kind': 'iss_pass',
            'title': 'ISS',
            'bodies': [],
            'importance': 'high',
            'alert_min': 10,
        }
        assert events[0]['alert_min'] is None

    def test_bodies_keep_known_planets_only(self, write):
        """``bodies`` passes through like the real summary's: planet keys, nothing else."""
        write(
            {
                'events': [
                    {'in_min': 1, 'kind': 'planetary_conjunction', 'bodies': ['venus', 'jupiter']},
                    {'in_min': 2, 'kind': 'moon_conjunction', 'bodies': ['moon', 'regulus']},
                    {'in_min': 3, 'kind': 'planetary_opposition', 'bodies': 'mars'},
                ]
            }
        )
        events = fixture.apply_fixture(SUMMARY, debug=True, now=ANCHOR)['events']
        assert [e['bodies'] for e in events] == [['venus', 'jupiter'], [], []]


class TestPlan:
    SPEC = {'targets': ['M 42', 'NGC 2244', 'M 1', 'IC 434'], 'target_min': 10, 'start_in_min': 5}

    def _plan(self, write, minutes_after_save):
        write({'plan': self.SPEC})
        return fixture.apply_fixture(SUMMARY, debug=True, now=ANCHOR + timedelta(minutes=minutes_after_save))['plan']

    def test_upcoming_before_its_start(self, write):
        """Before ``start_in_min`` the plan is upcoming, nothing done, the first target next."""
        plan = self._plan(write, 0)
        assert plan['state'] == 'upcoming'
        assert (plan['target'], plan['next'], plan['targets_done'], plan['progress_pct']) == (None, 'M 42', 0, 0)
        assert (plan['starts'], plan['ends']) == ('21:35', '22:15')

    def test_progress_moves_with_the_clock(self, write):
        """One target every ``target_min`` minutes: done count, current target and progress advance."""
        plan = self._plan(write, 5 + 25)
        assert plan['state'] == 'in_progress'
        assert plan['target'] == 'M 1'
        assert plan['target_ends'] == '22:05'
        assert plan['next'] == 'IC 434'
        assert (plan['targets_done'], plan['targets_total'], plan['progress_pct']) == (2, 4, 62)

    def test_last_target_has_no_next(self, write):
        """While the last target runs there is nothing next."""
        plan = self._plan(write, 5 + 35)
        assert (plan['target'], plan['next']) == ('IC 434', None)

    def test_gone_once_finished(self, write):
        """After its last target the plan disappears, as a real finished plan does."""
        assert self._plan(write, 5 + 40) is None

    def test_null_plan(self, write):
        """``"plan": null`` hides the plan screen."""
        write({'plan': None})
        assert fixture.apply_fixture({**SUMMARY, 'plan': {'state': 'real'}}, debug=True, now=ANCHOR)['plan'] is None
