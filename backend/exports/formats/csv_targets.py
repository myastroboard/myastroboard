"""Plain CSV of a target list, for a spreadsheet or any tool that reads columns.

Column names are fixed English identifiers, not translated, so a script or a spreadsheet
formula written against them keeps working whatever the interface language. Coordinates are
J2000, both sexagesimal and in decimal degrees.
"""

import csv
import io

from exports.coordinates import dec_dms, ra_hms
from exports.models import KIND_TARGETS, ExportContext, ExportFormat, ExportTarget

COLUMNS = (
    'designation',
    'common_name',
    'type',
    'constellation',
    'ra_j2000',
    'dec_j2000',
    'ra_deg',
    'dec_deg',
    'magnitude',
    'size_arcmin',
    'planned_start',
    'planned_end',
    'planned_minutes',
)


def _number(value: float | None, decimals: int) -> str:
    if value is None:
        return ''
    return f'{value:.{decimals}f}'.rstrip('0').rstrip('.') if decimals else str(round(value))


def render(targets: list[ExportTarget], context: ExportContext) -> str:
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(COLUMNS)
    for target in targets:
        writer.writerow(
            [
                target.designation,
                target.common_name,
                target.object_type,
                target.constellation,
                ra_hms(target.ra_deg) if target.ra_deg is not None else '',
                dec_dms(target.dec_deg) if target.dec_deg is not None else '',
                _number(target.ra_deg, 5),
                _number(target.dec_deg, 5),
                _number(target.magnitude, 2),
                _number(target.size_arcmin, 2),
                target.planned_start or '',
                target.planned_end or '',
                _number(target.planned_minutes, 0),
            ]
        )
    return output.getvalue()


FORMAT = ExportFormat(key='csv', kind=KIND_TARGETS, extension='csv', mimetype='text/csv', render=render)
