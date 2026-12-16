"""Tests for the sexagesimal writers of the export formats (backend/exports/coordinates.py)."""

from exports.coordinates import DEGREE_SIGN, dec_dms, ra_hms, split_sexagesimal


class TestSplitSexagesimal:
    """Rounding the seconds carries into minutes and the whole part."""

    def test_plain_value(self):
        assert split_sexagesimal(5.5, 1) == (5, 30, 0.0)

    def test_seconds_rounding_up_carry_into_minutes_and_hours(self):
        """59m 59.96s rounds to the next hour, never to "59m 60.0s"."""
        assert split_sexagesimal(5 + 59 / 60 + 59.96 / 3600, 1) == (6, 0, 0.0)

    def test_negative_value_is_split_on_its_magnitude(self):
        assert split_sexagesimal(-5.5, 0) == (5, 30, 0)


class TestRightAscension:
    """Right ascension in degrees, written in hours in the three styles."""

    def test_styles(self):
        assert ra_hms(83.82) == '05:35:16.8'
        assert ra_hms(83.82, 'spaced') == '05h 35m 16.8s'
        assert ra_hms(83.82, 'compact') == '5h35m16.8s'

    def test_wraps_at_24_hours(self):
        """A value rounding to 24h is written 00h."""
        assert ra_hms(359.99999) == '00:00:00.0'


class TestDeclination:
    """Declination with its sign, in the three styles."""

    def test_negative(self):
        assert dec_dms(-5.3897) == '-05:23:23'
        assert dec_dms(-5.3897, 'spaced') == f'-05{DEGREE_SIGN} 23\' 22.9"'
        assert dec_dms(-5.3897, 'compact') == f'-5{DEGREE_SIGN}23\'23"'

    def test_positive_sign_is_written(self):
        assert dec_dms(44.5288).startswith('+44:31')

    def test_small_negative_keeps_its_sign(self):
        """Half a degree south: the whole part is zero, the sign must not be lost."""
        assert dec_dms(-0.5) == '-00:30:00'
