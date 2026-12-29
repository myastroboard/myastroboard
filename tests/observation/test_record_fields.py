"""Tests for observation.record_fields - the field checks shared by the personal records."""

import math

import pytest

from observation import record_fields


class TestCleanAliases:
    def test_names_are_kept(self):
        """The usual mapping comes back unchanged."""
        aliases = {'Messier': 'M 31', 'OpenNGC': 'NGC 224'}
        assert record_fields.clean_aliases(aliases) == aliases

    @pytest.mark.parametrize('value', [None, [], 'M 31', 5])
    def test_anything_but_an_object_is_empty(self, value):
        """No mapping, no names."""
        assert record_fields.clean_aliases(value) == {}

    def test_number_and_length_are_bounded(self):
        """A huge mapping keeps a bounded number of short texts."""
        cleaned = record_fields.clean_aliases({f'catalogue {index}': 'x' * 10_000 for index in range(5000)})
        assert len(cleaned) == record_fields.MAX_ALIASES
        assert max(len(name) for name in cleaned.values()) <= 200

    def test_names_that_are_no_text_are_dropped(self):
        """Lists, objects and empty names are left out."""
        assert record_fields.clean_aliases({'a': ['x'], 'b': {}, 'c': '', 'd': None, 'e': 'M 1'}) == {'e': 'M 1'}


class TestCleanUsedComponents:
    def test_known_fields_are_kept(self):
        """The on/off fields and the id lists the forms send come back unchanged."""
        used = {'telescope': True, 'camera': False, 'mount': True, 'guide_camera': False, 'filter_ids': ['f1']}
        assert record_fields.clean_used_components(used) == used

    def test_other_fields_and_types_are_dropped(self):
        """Unknown fields, flags that are not booleans and ids that are not texts are left out."""
        used = {'telescope': 'yes', 'other': {'a': 1}, 'filter_ids': ['f1', 5, ['x'], 'y' * 500], 'accessory_ids': {}}
        assert record_fields.clean_used_components(used) == {'filter_ids': ['f1']}

    @pytest.mark.parametrize('value', [None, 'all', ['telescope'], 1])
    def test_anything_but_an_object_is_none(self, value):
        """No object, no components."""
        assert record_fields.clean_used_components(value) is None


@pytest.mark.parametrize(
    ('value', 'expected'),
    [
        (0.712, 0.712),
        (5, 5),
        (' 21h 31m 48s ', '21h 31m 48s'),
        ('', None),
        (None, None),
        (True, None),
        (math.nan, None),
        (10**400, None),
        (['a'], None),
        ('x' * 100, 'x' * 64),
    ],
)
def test_number_or_label(value, expected):
    """A catalogue figure is a finite number or a short text."""
    assert record_fields.number_or_label(value) == expected


class TestCoerceRating:
    @pytest.mark.parametrize(('value', 'expected'), [(4.5, 4.5), ('3', 3.0), (0, 0.0), ('', None), (None, None)])
    def test_valid(self, value, expected):
        """Half steps from 0 to 5, or no rating."""
        data = {'rating': value}
        assert record_fields.coerce_rating(data) is None
        assert data['rating'] == expected

    @pytest.mark.parametrize('value', [5.5, -1, 3.25, 'great', [5], 'nan', 'inf', 10**400])
    def test_invalid(self, value):
        """Anything else is refused with a message."""
        assert record_fields.coerce_rating({'rating': value})


class TestCoercePictureCapture:
    def test_valid(self):
        """Numbers and their texts are stored as numbers, an empty field as no value."""
        data = {'exposition_time': '180', 'frames': 20, 'integration_minutes': '60.5'}
        assert record_fields.coerce_picture_capture(data) is None
        assert data == {'exposition_time': 180, 'frames': 20, 'integration_minutes': 60.5}
        data = {'exposition_time': '', 'frames': None, 'integration_minutes': ''}
        assert record_fields.coerce_picture_capture(data) is None
        assert data == {'exposition_time': None, 'frames': None, 'integration_minutes': None}

    def test_absent_fields_are_not_added(self):
        """An edit of other fields leaves the capture figures alone."""
        data = {'notes': 'x'}
        assert record_fields.coerce_picture_capture(data) is None
        assert data == {'notes': 'x'}

    @pytest.mark.parametrize('field', ['exposition_time', 'frames', 'integration_minutes'])
    @pytest.mark.parametrize('value', ['a lot', -1, ['1'], 'nan', 'inf', 1e300, 10**400])
    def test_invalid(self, field, value):
        """Text, negative, infinite and impossible figures are refused, naming the field."""
        assert field in (record_fields.coerce_picture_capture({field: value}) or '')

    def test_bounds_are_accepted(self):
        """The largest figures themselves pass."""
        data = {
            'exposition_time': record_fields.MAX_SUB_EXPOSURE_SECONDS,
            'frames': record_fields.MAX_FRAMES,
            'integration_minutes': record_fields.MAX_INTEGRATION_MINUTES,
        }
        assert record_fields.coerce_picture_capture(data) is None
