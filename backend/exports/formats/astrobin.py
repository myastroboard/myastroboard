"""AstroBin acquisition CSV, pasted into an image's *Import acquisitions from CSV* dialog.

Fields as AstroBin documents them (https://welcome.astrobin.com/importing-acquisitions-from-csv):
comma-separated, no spaces around the commas, a header line first; ``number`` (frames) and
``duration`` (seconds per frame) are mandatory, ``date`` is YYYY-MM-DD, ``filter`` is the
numeric id of the filter in AstroBin's equipment database (the number in its page URL), and
``meanSqm`` is in mag/arcsec^2. AstroBin ignores a value it cannot read.

One line per night and filter. The filter column is filled from the AstroBin id the user
entered on their equipment filter, and left empty otherwise: the filter is then picked on
AstroBin after the import.
"""

import re

from exports.models import KIND_ACQUISITION, Acquisition, ExportContext, ExportFormat

_DATE_RE = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}')


def _duration(seconds: float) -> str:
    return f'{seconds:.4f}'.rstrip('0').rstrip('.')


def render(acquisition: Acquisition, context: ExportContext) -> str:
    with_sqm = any(row.mean_sqm is not None for row in acquisition.rows)
    header = ['date', 'filter', 'number', 'duration'] + (['meanSqm'] if with_sqm else [])
    lines = [','.join(header)]
    for row in acquisition.rows:
        if row.number <= 0 or row.duration_seconds <= 0:
            continue
        # The date of a night is stored as it was typed
        date = row.date if _DATE_RE.fullmatch(row.date) else ''
        values = [date, row.astrobin_filter_id or '', str(row.number), _duration(row.duration_seconds)]
        if with_sqm:
            values.append(f'{row.mean_sqm:.2f}' if row.mean_sqm is not None else '')
        lines.append(','.join(values))
    return '\n'.join(lines) + '\n'


FORMAT = ExportFormat(
    key='astrobin', kind=KIND_ACQUISITION, extension='csv', mimetype='text/csv', render=render, paste=True
)
