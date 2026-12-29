"""Each export format against its reference file (tests/exports/reference/).

The reference files are the exact bytes each format must produce for the fixed rows below;
they were checked against the target tool's own definition of the format (the sources are
named in each format module). A change to a format shows here as a diff to review.
"""

import csv
import io
import json
from pathlib import Path

import pytest

from exports import registry
from exports.formats import stellarium
from exports.models import (
    KIND_ACQUISITION,
    KIND_TARGETS,
    Acquisition,
    AcquisitionRow,
    ExportContext,
    ExportTarget,
)

REFERENCE_DIR = Path(__file__).parent / 'reference'

TARGETS = [
    ExportTarget(
        designation='M 42',
        common_name='Great Orion Nebula',
        ra_deg=83.82,
        dec_deg=-5.3897,
        object_type='Star cluster + Nebula',
        constellation='Ori',
        magnitude=4.0,
        size_arcmin=90.0,
        planned_start='2026-12-16T21:00:00+01:00',
        planned_end='2026-12-16T23:00:00+01:00',
        planned_minutes=120,
    ),
    ExportTarget(
        designation='NGC 7000',
        common_name='North America Nebula',
        ra_deg=314.82,
        dec_deg=44.5288,
        object_type='HII Ionized region',
        constellation='Cyg',
        magnitude=4.0,
        size_arcmin=120.0,
    ),
    ExportTarget(designation='Jupiter', object_type='Planet', moving=True),
]

TARGETS_CONTEXT = ExportContext(
    title='MyAstroBoard - Plan My Night 2026-12-16',
    generated_at='2026-12-16 18:30:00',
    labels={'description': 'Exported from MyAstroBoard. Coordinates J2000.'},
)

ACQUISITION = Acquisition(
    target_name='NGC 7000',
    common_name='North America Nebula',
    equipment=('Evolux 62ED', 'ASI2600MM Pro', 'AM5'),
    rows=(
        AcquisitionRow('2026-12-14', 20, 300, 'Ha', '1234', 19.85),
        AcquisitionRow('2026-12-14', 15, 300, 'OIII', None, 19.85),
        AcquisitionRow('2026-12-15', 20, 300, 'Ha', '1234', None),
    ),
)

ACQUISITION_CONTEXT = ExportContext(
    labels={
        'total_one': 'Total integration: {duration}',
        'total_many': 'Total integration: {duration} over {count} nights',
    }
)


def _reference(name: str) -> str:
    # Bytes, not read_text(): universal newlines would turn the CSV's CRLF into LF.
    return (REFERENCE_DIR / name).read_bytes().decode('utf-8')


def _render(kind: str, key: str) -> str:
    export_format = registry.get_format(kind, key)
    assert export_format is not None
    if kind == KIND_TARGETS:
        return export_format.render(TARGETS, TARGETS_CONTEXT)
    return export_format.render(ACQUISITION, ACQUISITION_CONTEXT)


@pytest.mark.parametrize(
    ('kind', 'key', 'reference'),
    [
        (KIND_TARGETS, 'csv', 'targets.csv'),
        (KIND_TARGETS, 'nina', 'targets_nina.csv'),
        (KIND_TARGETS, 'stellarium', 'targets.sol'),
        (KIND_ACQUISITION, 'astrobin', 'acquisition_astrobin.csv'),
        (KIND_ACQUISITION, 'caption', 'acquisition_caption.txt'),
    ],
)
def test_format_matches_its_reference_file(kind, key, reference):
    """The format writes exactly its reference file for the fixed rows."""
    assert _render(kind, key) == _reference(reference)


class TestRegistry:
    """The registry the Export menus and the routes read."""

    def test_formats_per_kind_in_menu_order(self):
        assert [item.key for item in registry.formats_for(KIND_TARGETS)] == ['csv', 'nina', 'stellarium']
        assert [item.key for item in registry.formats_for(KIND_ACQUISITION)] == ['astrobin', 'caption']

    def test_unknown_key_or_wrong_kind_is_none(self):
        assert registry.get_format(KIND_TARGETS, 'skysafari') is None
        assert registry.get_format(KIND_ACQUISITION, 'nina') is None

    def test_key_is_case_insensitive(self):
        assert registry.get_format(KIND_TARGETS, ' NINA ').key == 'nina'

    def test_describe_marks_paste_formats(self):
        described = registry.describe()
        assert {item['key']: item['paste'] for item in described[KIND_ACQUISITION]} == {
            'astrobin': True,
            'caption': True,
        }
        assert not any(item['paste'] for item in described[KIND_TARGETS])


class TestSpreadsheets:
    """The CSV target lists, which people also open in a spreadsheet."""

    @pytest.mark.parametrize(('key', 'columns'), [('csv', 4), ('nina', 2)])
    def test_a_name_is_never_a_formula(self, key, columns):
        target = ExportTarget(
            designation='=1+1',
            common_name='+A1',
            object_type='-A1',
            constellation='@A1',
            ra_deg=83.82,
            dec_deg=-5.3897,
        )
        export = registry.get_format(KIND_TARGETS, key)
        _header, row = csv.reader(io.StringIO(export.render([target], ExportContext())))
        assert row[:columns] == ["'=1+1", "'+A1", "'-A1", "'@A1"][:columns]
        # The coordinates are the ones computed here: they keep their sign
        assert any(cell.startswith('-05') for cell in row)


class TestNina:
    """What N.I.N.A.'s Telescopius importer needs."""

    def test_moving_targets_are_left_out(self):
        assert 'Jupiter' not in _render(KIND_TARGETS, 'nina')

    def test_no_plain_right_ascension_header(self):
        """N.I.N.A. reads the declination from a column named exactly "Right Ascension"."""
        header = [name.strip().lower() for name in _render(KIND_TARGETS, 'nina').splitlines()[0].split(',')]
        assert 'right ascension' not in header
        assert 'right ascension (j2000)' in header and 'declination (j2000)' in header


class TestStellarium:
    """Stellarium's observing-list file."""

    def test_list_id_is_stable_for_a_title(self):
        """Importing the same list again replaces it rather than adding a copy."""
        assert stellarium.list_id('A') == stellarium.list_id('A')
        assert stellarium.list_id('A') != stellarium.list_id('B')
        assert stellarium.list_id('A').startswith('{') and stellarium.list_id('A').endswith('}')

    def test_moving_target_is_a_planet_without_coordinates(self):
        document = json.loads(_render(KIND_TARGETS, 'stellarium'))
        (observing_list,) = document['observingLists'].values()
        jupiter = observing_list['objects'][2]
        assert (jupiter['type'], jupiter['ra'], jupiter['dec']) == ('Planet', '', '')


class TestAstrobin:
    """AstroBin's acquisition CSV."""

    def test_rows_without_frames_or_duration_are_dropped(self):
        """number and duration are AstroBin's two mandatory fields."""
        acquisition = Acquisition(
            'M 31', rows=(AcquisitionRow('2026-12-14', 0, 300), AcquisitionRow('2026-12-14', 5, 0))
        )
        assert _format('astrobin', acquisition) == 'date,filter,number,duration\n'

    def test_no_sqm_column_without_any_sqm(self):
        acquisition = Acquisition('M 31', rows=(AcquisitionRow('2026-12-14', 10, 120.5),))
        assert _format('astrobin', acquisition) == 'date,filter,number,duration\n2026-12-14,,10,120.5\n'

    @pytest.mark.parametrize('date', ['', '14/12/2026', '=1+1', '1,2', '2026-12-1' + chr(10)])
    def test_a_text_that_is_no_date_is_left_out(self, date):
        """The frames are still imported, on a line that has every column."""
        acquisition = Acquisition('M 31', rows=(AcquisitionRow(date, 10, 120),))
        assert _format('astrobin', acquisition) == 'date,filter,number,duration\n,,10,120\n'


class TestCaption:
    """The one-line caption."""

    def test_single_night_and_no_equipment(self):
        acquisition = Acquisition('M 31', rows=(AcquisitionRow('2026-12-14', 90, 20),))
        assert _format('caption', acquisition) == 'M 31 | 90x20s | Total integration: 30m\n'

    def test_nothing_captured_leaves_the_target_name_only(self):
        """A row without frames counts for nothing: no summary, no total."""
        acquisition = Acquisition('M 31', rows=(AcquisitionRow('2026-12-14', 0, 20),))
        assert _format('caption', acquisition) == 'M 31\n'

    @pytest.mark.parametrize(
        ('seconds', 'expected'),
        [(30, '30s'), (59.6, '1m'), (2700, '45m'), (3600, '1h'), (10500, '2h 55m'), (7199, '2h')],
    )
    def test_duration_writing(self, seconds, expected):
        from exports.formats.caption import format_duration

        assert format_duration(seconds) == expected


def _format(key: str, acquisition: Acquisition) -> str:
    export_format = registry.get_format(KIND_ACQUISITION, key)
    assert export_format is not None
    return export_format.render(acquisition, ACQUISITION_CONTEXT)
