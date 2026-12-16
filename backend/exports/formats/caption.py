"""One-line technical caption, ready to paste under a picture on a forum or a social network.

"NGC 7000 (North America Nebula) | Telescope + Camera + Mount | Ha 40x300s, OIII 30x300s |
Total integration: 5h 50m over 2 nights". Frames of the same filter and sub-exposure are summed
across nights. The words come from the context's translated labels (``total_one``,
``total_many``), so the caption follows the interface language.
"""

from exports.models import KIND_ACQUISITION, Acquisition, ExportContext, ExportFormat


def format_duration(seconds: float) -> str:
    """ "2h 55m", "45m", "30s": the integration as people write it."""
    total = round(seconds)
    if total < 60:
        return f'{total}s'
    hours, rest = divmod(total, 3600)
    minutes = round(rest / 60)
    if minutes == 60:
        hours, minutes = hours + 1, 0
    if not hours:
        return f'{minutes}m'
    return f'{hours}h {minutes:02d}m' if minutes else f'{hours}h'


def _sub(seconds: float) -> str:
    return f'{seconds:.2f}'.rstrip('0').rstrip('.') + 's'


def acquisition_summary(acquisition: Acquisition) -> str:
    """ "Ha 40x300s, OIII 30x300s": frames per filter and sub-exposure, in first-seen order."""
    counts: dict[tuple[str, float], int] = {}
    for row in acquisition.rows:
        if row.number > 0 and row.duration_seconds > 0:
            key = (row.filter_name, row.duration_seconds)
            counts[key] = counts.get(key, 0) + row.number
    parts = []
    for (filter_name, duration), number in counts.items():
        frames = f'{number}x{_sub(duration)}'
        parts.append(f'{filter_name} {frames}' if filter_name else frames)
    return ', '.join(parts)


def render(acquisition: Acquisition, context: ExportContext) -> str:
    target = acquisition.target_name
    if acquisition.common_name and acquisition.common_name != target:
        target = f'{target} ({acquisition.common_name})'
    parts = [target]
    if acquisition.equipment:
        parts.append(' + '.join(acquisition.equipment))
    summary = acquisition_summary(acquisition)
    if summary:
        parts.append(summary)
    total = acquisition.total_seconds
    if total > 0:
        nights = len(acquisition.nights)
        template = context.labels.get('total_many' if nights > 1 else 'total_one') or 'Total integration: {duration}'
        parts.append(template.replace('{duration}', format_duration(total)).replace('{count}', str(nights)))
    return ' | '.join(parts) + '\n'


FORMAT = ExportFormat(
    key='caption', kind=KIND_ACQUISITION, extension='txt', mimetype='text/plain', render=render, paste=True
)
