"""Tests for utils.json_values - what may enter and leave as JSON, and the field helpers."""

import json
import math

import pytest

from utils import json_values


def _nested(depth: int) -> str:
    return '[' * depth + ']' * depth


class TestLoadsStrict:
    """A request body is plain JSON, or it is refused."""

    def test_plain_json_is_read_as_usual(self):
        """Text, bytes, numbers, null and nested objects come back unchanged."""
        value = {'name': 'M 31', 'ra': 0.712, 'frames': 60, 'notes': None, 'tags': [{'a': [1, 2.5, True]}]}
        assert json_values.loads_strict(json.dumps(value)) == value
        assert json_values.loads_strict(json.dumps(value).encode('utf-8')) == value
        accented = {'name': 'N' + chr(233) + 'buleuse'}
        assert json_values.loads_strict(json.dumps(accented, ensure_ascii=False).encode('utf-8')) == accented

    @pytest.mark.parametrize('text', ['NaN', 'Infinity', '-Infinity', '{"rating": NaN}', '[1e999]', '-1e999'])
    def test_numbers_that_are_not_finite_are_refused(self, text):
        """NaN and infinite numbers are not JSON: a browser could not read them back."""
        with pytest.raises(ValueError):
            json_values.loads_strict(text)

    @pytest.mark.parametrize('text', ['9' * 400, '-' + '9' * 400, '9' * 5000, str(2**63)])
    def test_whole_numbers_out_of_range_are_refused(self, text):
        """A whole number the database cannot hold is refused, whatever its length."""
        with pytest.raises(ValueError):
            json_values.loads_strict(text)

    def test_largest_whole_number_is_kept(self):
        """The bound itself is accepted."""
        assert json_values.loads_strict(str(2**63 - 1)) == 2**63 - 1

    def test_nesting_is_bounded(self):
        """The deepest accepted value passes, one level more is refused, thousands too."""
        json_values.loads_strict(_nested(json_values.MAX_DEPTH))
        with pytest.raises(ValueError):
            json_values.loads_strict(_nested(json_values.MAX_DEPTH + 1))
        with pytest.raises(ValueError):
            json_values.loads_strict('{"a":' * 200_000 + '1' + '}' * 200_000)

    def test_brackets_inside_a_text_are_not_nesting(self):
        """A note full of brackets is a text like any other."""
        assert json_values.loads_strict(json.dumps({'notes': '[{' * 500})) == {'notes': '[{' * 500}

    def test_many_siblings_are_not_nesting(self):
        """A long flat list is not deep."""
        assert len(json_values.loads_strict(json.dumps([{}] * 5000))) == 5000


class TestLoadsTolerant:
    """What was stored earlier stays readable: only the odd value is lost."""

    def test_odd_numbers_read_as_no_value(self):
        """NaN and Infinity become None, the fields next to them are kept."""
        value = json_values.loads_tolerant('{"name": "M 31", "rating": NaN, "frames": [1, Infinity, 1e999, 2.5]}')
        assert value == {'name': 'M 31', 'rating': None, 'frames': [1, None, None, 2.5]}

    def test_deepest_levels_read_as_no_value(self):
        """A value nested too deeply is cut at the limit, the rest of the record is kept."""
        value = json_values.loads_tolerant('{"name": "M 31", "extra": ' + _nested(400) + '}')
        assert value['name'] == 'M 31'
        json_values.loads_strict(json.dumps(value))

    def test_usual_value_is_unchanged(self):
        """A record of the application comes back equal."""
        value = {'items': [{'id': 'a', 'pictures': [{'rating': 4.5, 'used': {'filter_ids': ['x']}}]}]}
        assert json_values.loads_tolerant(json.dumps(value)) == value


class TestDumpsFinite:
    """What is written is JSON every reader accepts."""

    def test_odd_numbers_are_written_as_null(self):
        """NaN and infinite numbers become null, at any level."""
        text = json_values.dumps_finite({'a': math.nan, 'b': [math.inf, 1.5]}, separators=(',', ':'))
        assert text == '{"a":null,"b":[null,1.5]}'

    def test_default_is_used_in_both_ways(self):
        """The caller's serializer applies, also when its own output holds an odd number."""
        assert json_values.dumps_finite({'a': {1}}, default=list) == '{"a": [1]}'
        assert json.loads(json_values.dumps_finite({'a': {math.nan}, 'b': math.nan}, default=list)) == {
            'a': [None],
            'b': None,
        }


class TestFields:
    """The helpers feature modules use on one field."""

    @pytest.mark.parametrize(
        ('value', 'expected'),
        [('M 31', 'M 31'), ('', ''), (5, '5'), (2.5, '2.5'), (None, ''), (True, ''), (['a'], ''), ({'a': 1}, '')],
    )
    def test_text_or_empty(self, value, expected):
        """A text stays, a number becomes its digits, anything else is no text."""
        assert json_values.text_or_empty(value) == expected

    def test_text_or_empty_cuts_to_the_length(self):
        """The optional length bounds the text."""
        assert json_values.text_or_empty('abcdef', 3) == 'abc'

    @pytest.mark.parametrize(
        ('value', 'expected'),
        [
            (3, 3.0),
            ('2.5', 2.5),
            (None, None),
            ('', None),
            ('nan', None),
            ('inf', None),
            (math.nan, None),
            (10**400, None),
            (True, None),
            ([1], None),
        ],
    )
    def test_finite_number(self, value, expected):
        """Only a finite number (or its text) is a number."""
        assert json_values.finite_number(value) == expected

    def test_finite_number_bounds(self):
        """A number out of the bounds is no value; the bounds themselves are accepted."""
        assert json_values.finite_number(90, -90, 90) == 90.0
        assert json_values.finite_number(90.1, -90, 90) is None
        assert json_values.finite_number(-90.1, -90, 90) is None

    def test_text_error(self):
        """The first field that is not a short text is named; absent and null fields are fine."""
        limits = {'name': 5, 'notes': 10}
        assert json_values.text_error({'name': 'M 31', 'notes': None}, limits) is None
        assert json_values.text_error({}, limits) is None
        assert json_values.text_error({'name': 5}, limits) == 'name must be a text'
        assert json_values.text_error({'notes': 'x' * 11}, limits) == 'notes is too long (10 characters at most)'
