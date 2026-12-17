"""The neutral rows every export format reads, and the format contract itself."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

KIND_TARGETS = 'targets'
KIND_ACQUISITION = 'acquisition'


@dataclass(frozen=True)
class ExportTarget:
    """One target of a list, coordinates J2000.

    ``designation`` is the catalogue identifier other tools look objects up by ("NGC 7000",
    "M 42"); ``common_name`` the familiar name when there is one. A moving target (planet,
    comet) has no fixed coordinates: ``ra_deg`` / ``dec_deg`` stay None and the formats that
    need a position skip it.
    """

    designation: str
    common_name: str = ''
    ra_deg: float | None = None
    dec_deg: float | None = None
    object_type: str = ''
    constellation: str = ''
    magnitude: float | None = None
    size_arcmin: float | None = None
    moving: bool = False
    planned_start: str | None = None
    planned_end: str | None = None
    planned_minutes: float | None = None

    @property
    def placed(self) -> bool:
        return self.ra_deg is not None and self.dec_deg is not None


@dataclass(frozen=True)
class AcquisitionRow:
    """Frames of one filter on one night: ``number`` subs of ``duration_seconds`` each."""

    date: str
    number: int
    duration_seconds: float
    filter_name: str = ''
    astrobin_filter_id: str | None = None
    mean_sqm: float | None = None


@dataclass(frozen=True)
class Acquisition:
    """What was captured on one target, over one or several nights."""

    target_name: str
    common_name: str = ''
    equipment: tuple[str, ...] = ()
    rows: tuple[AcquisitionRow, ...] = ()

    @property
    def nights(self) -> list[str]:
        return sorted({row.date for row in self.rows if row.date})

    @property
    def total_seconds(self) -> float:
        return sum(row.number * row.duration_seconds for row in self.rows)


@dataclass(frozen=True)
class ExportContext:
    """What a format may need besides its rows: a list title, the date, translated labels."""

    title: str = ''
    generated_at: str = ''
    labels: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ExportFormat:
    """One registered format.

    ``render`` takes the rows (``list[ExportTarget]`` for a ``targets`` format, an
    ``Acquisition`` for an ``acquisition`` one) and the context, and returns the file's text.
    """

    key: str
    kind: str
    extension: str
    mimetype: str
    render: Callable[[Any, ExportContext], str]
    needs_coordinates: bool = False
    # Text to paste (AstroBin, a caption) rather than a file to download.
    paste: bool = False
