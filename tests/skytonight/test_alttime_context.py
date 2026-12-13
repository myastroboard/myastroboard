"""Tests for skytonight.alttime_context: the Moon curve and hourly conditions added to a graph."""

from skytonight import alttime_context

TIMES = ['2026-12-13T17:00:00', '2026-12-13T17:15:00', '2026-12-13T17:30:00']


def _target(**extra):
    return {'target_id': 'dso-m31', 'times_utc': list(TIMES), 'altitudes': [40.0, 42.0, 44.0], **extra}


class TestMoonAltitudesFor:
    def test_returns_moon_series_on_identical_grid(self):
        """The Moon's altitudes are returned, rounded, when both files share the time grid."""
        moon = {'target_id': 'body-moon', 'times_utc': list(TIMES), 'altitudes': [-5.123, 1.0, 7.456]}
        assert alttime_context.moon_altitudes_for(_target(), moon) == [-5.12, 1.0, 7.46]

    def test_missing_moon_file_gives_none(self):
        """No Moon file for the location means no Moon curve."""
        assert alttime_context.moon_altitudes_for(_target(), None) is None

    def test_different_time_grid_gives_none(self):
        """A Moon file from another run (other samples) is never drawn at the wrong time."""
        moon = {'times_utc': ['2026-12-12T17:00:00', *TIMES[1:]], 'altitudes': [1.0, 2.0, 3.0]}
        assert alttime_context.moon_altitudes_for(_target(), moon) is None

    def test_length_mismatch_gives_none(self):
        """A Moon series shorter than its own time grid is rejected."""
        moon = {'times_utc': list(TIMES), 'altitudes': [1.0, 2.0]}
        assert alttime_context.moon_altitudes_for(_target(), moon) is None

    def test_non_numeric_value_gives_none(self):
        """A corrupt value anywhere in the series drops the whole curve rather than a gap."""
        moon = {'times_utc': list(TIMES), 'altitudes': [1.0, 'x', 3.0]}
        assert alttime_context.moon_altitudes_for(_target(), moon) is None

    def test_moon_graph_gets_no_second_moon_curve(self):
        """The Moon's own graph is not given a duplicate Moon curve."""
        moon = {'target_id': 'body-moon', 'times_utc': list(TIMES), 'altitudes': [1.0, 2.0, 3.0]}
        target = _target(target_id='body-moon')
        assert alttime_context.moon_altitudes_for(target, moon) is None

    def test_target_without_times_gives_none(self):
        """A target file with no samples cannot be matched."""
        moon = {'times_utc': [], 'altitudes': []}
        assert alttime_context.moon_altitudes_for({'times_utc': []}, moon) is None


class TestNightConditions:
    def _row(self, when, **values):
        base = {'datetime': when, 'cloud_cover': 20.0, 'seeing_pickering': 6.5, 'observation_score': 7.2}
        base.update(values)
        return base

    def test_keeps_hours_inside_the_graph_span_with_local_offsets(self):
        """Rows with a local offset are converted to UTC and kept when they fall in the night."""
        rows = [
            self._row('2026-12-13T18:00:00+0100'),  # 17:00 UTC, first sample
            self._row('2026-12-13T19:30:00+0100'),  # 18:30 UTC, an hour after the last sample
            self._row('2026-12-13T12:00:00+0100'),  # far before the night
        ]
        result = alttime_context.night_conditions(_target(), rows)
        assert result == [{'time_utc': '2026-12-13T17:00:00', 'cloud_cover': 20.0, 'seeing': 6.5, 'score': 7.2}]

    def test_margin_keeps_the_hour_just_after_the_last_sample(self):
        """An hour starting up to half an hour after the last sample still gets its block."""
        rows = [self._row('2026-12-13T17:55:00+00:00')]
        result = alttime_context.night_conditions(_target(), rows)
        assert [row['time_utc'] for row in result] == ['2026-12-13T17:55:00']

    def test_results_are_sorted_oldest_first(self):
        """Out-of-order cache rows come back in time order."""
        rows = [self._row('2026-12-13T17:30:00Z'), self._row('2026-12-13T17:00:00Z')]
        result = alttime_context.night_conditions(_target(), rows)
        assert [row['time_utc'] for row in result] == ['2026-12-13T17:00:00', '2026-12-13T17:30:00']

    def test_missing_values_stay_none_and_empty_rows_are_dropped(self):
        """A value the forecast lacks is None; an hour with nothing usable is left out."""
        rows = [
            self._row('2026-12-13T17:00:00Z', seeing_pickering=None, observation_score='n/a'),
            self._row('2026-12-13T17:30:00Z', cloud_cover=None, seeing_pickering=None, observation_score=None),
        ]
        result = alttime_context.night_conditions(_target(), rows)
        assert result == [{'time_utc': '2026-12-13T17:00:00', 'cloud_cover': 20.0, 'seeing': None, 'score': None}]

    def test_booleans_and_non_finite_values_are_not_numbers(self):
        """True/NaN never pass as a forecast value."""
        rows = [self._row('2026-12-13T17:00:00Z', cloud_cover=True, seeing_pickering=float('nan'))]
        result = alttime_context.night_conditions(_target(), rows)
        assert result[0]['cloud_cover'] is None
        assert result[0]['seeing'] is None

    def test_bad_rows_and_empty_inputs(self):
        """Unparseable times, non-dict rows and empty inputs give no conditions."""
        assert alttime_context.night_conditions(_target(), None) == []
        assert alttime_context.night_conditions({'times_utc': []}, [self._row('2026-12-13T17:00:00Z')]) == []
        assert alttime_context.night_conditions({'times_utc': ['bad', 'worse']}, [self._row('2026-12-13T17:00Z')]) == []
        rows = ['not a row', self._row('yesterday'), self._row(None)]
        assert alttime_context.night_conditions(_target(), rows) == []
