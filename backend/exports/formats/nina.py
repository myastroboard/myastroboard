"""N.I.N.A. target list: the Telescopius observing-list CSV its sequencer imports.

N.I.N.A. has one target-list import, *Import targets* in its legacy (simple) sequencer, which
reads the CSV Telescopius exports (NINA/ViewModel/Sequencer/SimpleSequence/SimpleSequenceVM.cs,
``ImportTargets``). Headers are matched lower-cased and trimmed; for an observing list it reads
``familiar name``, ``catalogue entry``, then ``right ascension (j2000)`` / ``declination (j2000)``
and the optional ``position angle (east)``. The target is named after the familiar name, or the
catalogue entry when that is empty.

The coordinate headers carry "(J2000)" on purpose: N.I.N.A. reads the declination from a column
named exactly ``right ascension`` when one exists (a slip in its importer), so that plain name
must never be written. Values are parsed by pulling the numbers out ("05h 35m 17.3s") and the
sign from a minus anywhere in the string. Moving targets have no fixed position and are left out.
"""

import csv
import io

from exports.coordinates import dec_dms, ra_hms
from exports.models import KIND_TARGETS, ExportContext, ExportFormat, ExportTarget
from utils.csv_cells import csv_text

COLUMNS = (
    'Catalogue Entry',
    'Familiar Name',
    'Right Ascension (J2000)',
    'Declination (J2000)',
    'Position Angle (East)',
)


def render(targets: list[ExportTarget], context: ExportContext) -> str:
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(COLUMNS)
    for target in targets:
        if target.ra_deg is None or target.dec_deg is None:
            continue
        writer.writerow(
            [
                csv_text(target.designation),
                csv_text(target.common_name),
                ra_hms(target.ra_deg, 'spaced'),
                dec_dms(target.dec_deg, 'spaced'),
                '',
            ]
        )
    return output.getvalue()


FORMAT = ExportFormat(
    key='nina', kind=KIND_TARGETS, extension='csv', mimetype='text/csv', render=render, needs_coordinates=True
)
