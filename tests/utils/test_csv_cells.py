"""Tests for the text written in the CSV exports."""

import csv
import io
import time

import pytest

from utils.csv_cells import csv_text


@pytest.mark.parametrize(
    'text', ['M 42', 'C/2025 A1 (Test-Name)', 'Sh2-155', 'a=b', "Barnard's Star", 'NGC 1; NGC 2', '']
)
def test_an_ordinary_name_is_unchanged(text):
    assert csv_text(text) == text


@pytest.mark.parametrize(
    ('value', 'cell'),
    [(None, ''), (12, '12'), (-4.2, '-4.2'), ('+41:16:09', '+41:16:09'), ('-05:23:28', '-05:23:28'), ('80%', '80%')],
)
def test_numbers_and_coordinates_keep_their_sign(value, cell):
    """A negative magnitude or declination is still a number for the spreadsheet."""
    assert csv_text(value) == cell


@pytest.mark.parametrize('sign', ['=', '+', '-', '@', chr(0xFF1D), chr(0xFF0B), chr(0xFF0D), chr(0xFF20)])
def test_a_text_that_starts_like_a_formula_is_marked_as_text(sign):
    assert csv_text(f'{sign}A1') == f"'{sign}A1"
    assert csv_text(f'  {sign}A1') == f"'  {sign}A1"


@pytest.mark.parametrize('separator', [';', chr(9), chr(13), chr(10)])
def test_a_cell_cannot_start_inside_a_text(separator):
    """Where the decimal separator is a comma, a spreadsheet splits the columns at semicolons."""
    assert csv_text(f'M 42{separator}=A1{separator} =B1') == f"M 42{separator}'=A1{separator}' =B1"


@pytest.mark.parametrize('text', ['M 42;"=1+1;', 'M 42;""=1+1;', '"=1+1', 'M 42; " =1+1'])
def test_no_cell_of_the_file_is_a_formula_whatever_the_separator(text):
    """The quotes written in the file are the ones of the comma format: read with semicolons, they fall elsewhere."""
    output = io.StringIO()
    csv.writer(output).writerow([1, csv_text(text), 'end'])
    for separator in ',;':
        cells = next(csv.reader(io.StringIO(output.getvalue()), delimiter=separator))
        assert not [cell for cell in cells if cell.strip(' "').startswith('=')]


def test_a_long_text_is_handled_quickly():
    started = time.perf_counter()
    for character in (' ', '"', ';', chr(9)):
        csv_text(character * 1_000_000)
    assert time.perf_counter() - started < 10
