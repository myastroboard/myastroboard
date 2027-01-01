"""Tests for the Moon-aware filter advice rules (backend/utils/moon_filter_advice.py)."""

import pytest

from utils import moon_filter_advice as advice


class TestShootingMode:
    """The broadband / narrowband tag of a target, from its type then its catalogue."""

    @pytest.mark.parametrize(
        'object_type',
        ['Emission Nebula', 'HII Ionized region', 'Planetary Nebula', 'Supernova remnant', 'Supernova Remnant'],
    )
    def test_emission_types_are_narrowband(self, object_type):
        """Emission nebulae, HII regions, planetary nebulae and remnants suit a line filter."""
        assert advice.shooting_mode(object_type) == advice.NARROWBAND

    @pytest.mark.parametrize(
        'object_type',
        [
            'Galaxy',
            'Galaxy Pair',
            'Galaxy Cluster',
            'Open Cluster',
            'Globular Cluster',
            'Reflection Nebula',
            'Dark Nebula',
            'Supernova',
            'Nova',
            'Cataclysmic Variable',
            'Tidal Disruption Event',
        ],
    )
    def test_continuum_types_are_broadband(self, object_type):
        """Galaxies, clusters, reflection and dark nebulae, new stars are broadband subjects."""
        assert advice.shooting_mode(object_type) == advice.BROADBAND

    def test_type_wins_over_catalogue(self):
        """A galaxy stays broadband even when listed in an emission catalogue."""
        assert advice.shooting_mode('Galaxy', ['Sharpless']) == advice.BROADBAND

    def test_ambiguous_type_uses_the_catalogue_hint(self):
        """A plain "Nebula" from Sharpless is an HII region; from vdB a reflection nebula."""
        assert advice.shooting_mode('Nebula', ['OpenNGC', 'Sharpless']) == advice.NARROWBAND
        assert advice.shooting_mode('Nebula', ['vdB']) == advice.BROADBAND
        assert advice.shooting_mode('Star cluster + Nebula', ['AbellPNe']) == advice.NARROWBAND
        assert advice.shooting_mode('Object of other/unknown type', ['Barnard']) == advice.BROADBAND

    def test_undetermined_is_never_guessed(self):
        """Without a decisive type or catalogue, the mode is None."""
        assert advice.shooting_mode('Nebula', ['OpenNGC', 'LBN']) is None
        assert advice.shooting_mode('Star cluster + Nebula') is None
        assert advice.shooting_mode(None) is None
        assert advice.shooting_mode('Nebula', 'Sharpless') is None


class TestFilterFamily:
    """Equipment filter types grouped into families."""

    @pytest.mark.parametrize(
        ('filter_type', 'family'),
        [
            ('Narrowband', advice.FAMILY_NARROWBAND),
            ('H-Alpha', advice.FAMILY_NARROWBAND),
            ('OIII', advice.FAMILY_NARROWBAND),
            ('Dual-band', advice.FAMILY_DUAL_BAND),
            ('UHC', advice.FAMILY_LIGHT_POLLUTION),
            ('Light Pollution Reduction', advice.FAMILY_LIGHT_POLLUTION),
            ('LRGB', advice.FAMILY_BROADBAND),
            ('Luminance', advice.FAMILY_BROADBAND),
            ('Solar', None),
            ('Other', None),
            (None, None),
        ],
    )
    def test_families(self, filter_type, family):
        assert advice.filter_family(filter_type) == family


class TestMoonLevel:
    """Tonight's Moon in four levels."""

    def test_no_illumination_has_no_level(self):
        assert advice.moon_level(None) is None

    def test_thin_moon_is_dark(self):
        """Below the moonless threshold the night is dark, whatever the Moon's hours."""
        assert advice.moon_level(10.0, 0.0, 8.0) == advice.LEVEL_DARK

    def test_moon_below_the_horizon_all_night_is_dark(self):
        """A bright Moon that stays down the whole astronomical night does not matter."""
        assert advice.moon_level(80.0, 7.9, 8.0) == advice.LEVEL_DARK

    def test_long_moon_free_window_is_partial(self):
        """A Moon-free stretch of at least two hours makes a partial night."""
        assert advice.moon_level(80.0, 2.0, 8.0) == advice.LEVEL_PARTIAL

    def test_short_window_falls_back_on_illumination(self):
        """A window shorter than two hours does not count; the illumination decides."""
        assert advice.moon_level(80.0, 1.5, 8.0) == advice.LEVEL_MOONLIT
        assert advice.moon_level(30.0, 1.5, 8.0) == advice.LEVEL_MODERATE

    def test_illumination_alone_without_planner_hours(self):
        """Without the Moon planner's hours, only the illumination is used."""
        assert advice.moon_level(50.0) == advice.LEVEL_MOONLIT
        assert advice.moon_level(49.9) == advice.LEVEL_MODERATE
        assert advice.moon_level(14.9) == advice.LEVEL_DARK

    def test_moon_free_window_counts_without_the_night_length(self):
        """A planner cache without the astronomical night's length still yields a partial night
        from its Moon-free window, but never a dark one (the whole night cannot be confirmed)."""
        assert advice.moon_level(51.5, moonless_hours=5.2, astro_night_hours=None) == advice.LEVEL_PARTIAL
        assert advice.moon_level(51.5, moonless_hours=1.0, astro_night_hours=None) == advice.LEVEL_MOONLIT


class TestSuitsTonight:
    """The "suits tonight's Moon" quick filter."""

    def test_dark_and_partial_nights_suit_everything(self):
        for level in (advice.LEVEL_DARK, advice.LEVEL_PARTIAL, None):
            assert advice.suits_tonight(advice.BROADBAND, level)
            assert advice.suits_tonight(None, level)

    def test_moonlit_keeps_emission_targets_only(self):
        assert advice.suits_tonight(advice.NARROWBAND, advice.LEVEL_MOONLIT)
        assert not advice.suits_tonight(advice.BROADBAND, advice.LEVEL_MOONLIT, 170)
        assert not advice.suits_tonight(None, advice.LEVEL_MOONLIT)

    def test_moderate_keeps_broadband_targets_far_from_the_moon(self):
        assert advice.suits_tonight(advice.BROADBAND, advice.LEVEL_MODERATE, 90)
        assert not advice.suits_tonight(advice.BROADBAND, advice.LEVEL_MODERATE, 89.9)
        assert not advice.suits_tonight(advice.BROADBAND, advice.LEVEL_MODERATE, None)
        assert not advice.suits_tonight(advice.BROADBAND, advice.LEVEL_MODERATE, 'far')
        assert advice.suits_tonight(advice.NARROWBAND, advice.LEVEL_MODERATE, 10)


class TestEquipmentAdvice:
    """What the combination's filters and camera change to the advice."""

    def test_no_line_filter(self):
        result = advice.equipment_advice([{'name': 'L-Pro', 'filter_type': 'Light Pollution Reduction'}], 'CMOS Color')
        assert result == {'kind': 'no_line', 'filter_name': None}

    def test_colour_camera_with_dual_band(self):
        result = advice.equipment_advice([{'name': 'L-eXtreme', 'filter_type': 'Dual-band'}], 'CMOS Color')
        assert result == {'kind': 'line', 'filter_name': 'L-eXtreme'}

    def test_mono_camera_prefers_h_alpha(self):
        """With a mono camera, the H-alpha filter is named: it copes best with moonlight."""
        filters = [
            {'name': 'Antlia OIII', 'filter_type': 'OIII'},
            {'name': 'Antlia Ha', 'filter_type': 'H-Alpha'},
        ]
        assert advice.equipment_advice(filters, 'CMOS Mono') == {'kind': 'mono_line', 'filter_name': 'Antlia Ha'}

    def test_unknown_sensor_counts_as_colour(self):
        assert advice.equipment_advice([{'name': 'NB', 'filter_type': 'Narrowband'}], '')['kind'] == 'line'

    def test_is_mono_camera(self):
        assert advice.is_mono_camera('CCD Mono') is True
        assert advice.is_mono_camera('CMOS Color') is False
        assert advice.is_mono_camera(None) is None


class TestBuildMoonAdvice:
    """The payload returned to the browser."""

    def test_moonlit_payload_carries_next_dark_date_and_equipment(self):
        equipment = {'kind': 'line', 'filter_name': 'L-eXtreme'}
        result = advice.build_moon_advice(85.04, 0.5, 8.0, '2026-12-28', equipment)
        assert result['available'] is True
        assert result['level'] == advice.LEVEL_MOONLIT
        assert result['illumination_percent'] == 85.0
        assert result['next_dark_date'] == '2026-12-28'
        assert result['equipment'] == equipment
        assert result['thresholds']['moonlit_illumination_percent'] == advice.MOONLIT_ILLUMINATION_PERCENT

    def test_dark_payload_has_no_date_nor_equipment(self):
        """On a dark night there is nothing to postpone and no filter to recommend."""
        result = advice.build_moon_advice(5.0, 8.0, 8.0, '2026-12-28', {'kind': 'no_line', 'filter_name': None})
        assert result['level'] == advice.LEVEL_DARK
        assert result['next_dark_date'] is None
        assert result['equipment'] is None

    def test_unavailable_without_illumination(self):
        result = advice.build_moon_advice(None, None, None, None, None)
        assert result['available'] is False
        assert result['level'] is None
