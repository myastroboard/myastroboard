"""The registered export formats, by kind and key.

A new format is a module under ``exports/formats/`` exposing ``FORMAT``, added to
``_FORMATS`` below (the order is the menu order), plus its reference test in
tests/exports/. See docs/EXTENDING.md#export-formatter.
"""

from exports.formats import astrobin, caption, csv_targets, nina, stellarium
from exports.models import ExportFormat

_FORMATS: tuple[ExportFormat, ...] = (
    csv_targets.FORMAT,
    nina.FORMAT,
    stellarium.FORMAT,
    astrobin.FORMAT,
    caption.FORMAT,
)

_BY_KEY: dict[tuple[str, str], ExportFormat] = {(item.kind, item.key): item for item in _FORMATS}


def get_format(kind: str, key: str) -> ExportFormat | None:
    """The format ``key`` of ``kind``, or None when there is no such format."""
    return _BY_KEY.get((str(kind or ''), str(key or '').strip().lower()))


def formats_for(kind: str) -> list[ExportFormat]:
    """Every format of ``kind``, in menu order."""
    return [item for item in _FORMATS if item.kind == kind]


def describe() -> dict[str, list[dict[str, object]]]:
    """The formats per kind, as the export menus list them (GET /api/exports/formats)."""
    kinds: dict[str, list[dict[str, object]]] = {}
    for item in _FORMATS:
        kinds.setdefault(item.kind, []).append(
            {
                'key': item.key,
                'extension': item.extension,
                'paste': item.paste,
                'needs_coordinates': item.needs_coordinates,
            }
        )
    return kinds
