"""Turn each feature's records into the neutral rows the export formats read.

Targets come from Plan My Night entries, wishlist items and SkyTonight result rows, all of
which carry a frozen name and catalogue: each is resolved through the SkyTonight dataset
(``observation.target_coordinates``) for its canonical J2000 position, its catalogue
designation and its familiar name, and falls back to what the record stored when the dataset
does not know it.

Acquisitions come from Observation Log entries: the per-filter breakdown when there is one,
else the entry's own frames and sub-exposure, dated by the night they belong to.
"""

import re
from dataclasses import replace
from typing import Any

from equipment import equipment_profiles
from exports.models import Acquisition, AcquisitionRow, ExportTarget
from observation import observation_sessions, target_coordinates, wishlist
from skytonight import skytonight_targets
from skytonight.skytonight_models import SkyTonightTarget
from utils.constants import SKYTONIGHT_PREFERRED_NAME_ORDER
from utils.logging_config import get_logger

logger = get_logger(__name__)

# Most targets a SkyTonight export may carry, the size of one results page set.
MAX_EXPORT_TARGETS = 1000

# Catalogues other tools look objects up by, best first: every name but the familiar one.
_DESIGNATION_ORDER = [name for name in SKYTONIGHT_PREFERRED_NAME_ORDER if name != 'CommonName']
# OpenNGC pads its numbers ("NGC 0224"); every other tool writes "NGC 224".
_ZERO_PADDED = re.compile(r'^(NGC|IC)\s*0+(\d)', re.IGNORECASE)


def _unpad(designation: str) -> str:
    return _ZERO_PADDED.sub(lambda match: f'{match.group(1).upper()} {match.group(2)}', designation.strip())


def _float(value: Any) -> float | None:
    try:
        number = float(value)
    except TypeError, ValueError:
        return None
    return number if number == number and abs(number) != float('inf') else None


def _dataset_index() -> dict[str, SkyTonightTarget]:
    """Dataset targets by id (the dataset is cached in the process; this map is per call)."""
    dataset = skytonight_targets.load_targets_dataset()
    targets = dataset.get('targets', []) if isinstance(dataset, dict) else []
    return {target.target_id: target for target in targets if isinstance(target, SkyTonightTarget)}


def designation_of(target: SkyTonightTarget) -> str:
    """The catalogue identifier other tools know the object by ("M 31", "NGC 7000", "Sh2-155")."""
    names = target.catalogue_names or {}
    for catalogue in _DESIGNATION_ORDER:
        value = str(names.get(catalogue) or '').strip()
        if value:
            return _unpad(value)
    return _unpad(target.preferred_name or target.target_id)


def _resolve(
    record: dict[str, Any],
    index: dict[str, SkyTonightTarget],
    *,
    name_key: str = 'name',
    common_name: str = '',
) -> ExportTarget | None:
    """One record (name, catalogue, ra, dec, type...) as an ExportTarget, or None without a name."""
    name = str(record.get(name_key) or '').strip()
    if not name:
        return None
    identity = target_coordinates.resolve_target(name, record.get('catalogue'), record.get('ra'), record.get('dec'))
    dataset_target = index.get(identity['target_id']) if identity['target_id'] else None
    object_type = str(record.get('type') or identity['object_type'] or '')
    moving = wishlist.is_moving_target(identity['category'], object_type)

    if dataset_target is not None:
        designation = designation_of(dataset_target)
        familiar = str((dataset_target.catalogue_names or {}).get('CommonName') or '').strip()
        magnitude = dataset_target.magnitude
        size = dataset_target.size_arcmin
    else:
        designation = _unpad(name)
        familiar = ''
        magnitude = _float(record.get('mag'))
        size = _float(record.get('size'))

    familiar = familiar or common_name
    return ExportTarget(
        designation=designation,
        common_name=familiar if familiar != designation else '',
        ra_deg=None if moving else identity['ra_deg'],
        dec_deg=None if moving else identity['dec_deg'],
        object_type=object_type,
        constellation=str(record.get('constellation') or identity['constellation'] or ''),
        magnitude=magnitude,
        size_arcmin=size,
        moving=moving,
    )


def targets_from_plan(plan_payload: dict[str, Any]) -> list[ExportTarget]:
    """The entries of a Plan My Night payload (get_plan_with_timeline), in plan order."""
    plan = plan_payload.get('plan') or {}
    index = _dataset_index()
    targets = []
    for entry in plan.get('entries') or []:
        if not isinstance(entry, dict):
            continue
        target = _resolve(entry, index, common_name=str(entry.get('target_name') or '').strip())
        if target is None:
            continue
        targets.append(
            replace(
                target,
                planned_start=entry.get('timeline_start') or None,
                planned_end=entry.get('timeline_end') or None,
                planned_minutes=_float(entry.get('planned_minutes')),
            )
        )
    return targets


def targets_from_wishlist(items: list[dict[str, Any]]) -> list[ExportTarget]:
    """Wishlist items, in the order given; their frozen position wins over a new lookup."""
    index = _dataset_index()
    targets = []
    for item in items:
        if not isinstance(item, dict):
            continue
        target = _resolve(item, index)
        if target is None:
            continue
        if not target.moving and item.get('ra_deg') is not None and item.get('dec_deg') is not None:
            target = replace(target, ra_deg=_float(item['ra_deg']), dec_deg=_float(item['dec_deg']))
        targets.append(target)
    return targets


def targets_from_records(records: list[Any]) -> list[ExportTarget]:
    """Target records posted by the browser ({name, catalogue, ra, dec, type, constellation}),
    as the SkyTonight results list them; at most MAX_EXPORT_TARGETS."""
    index = _dataset_index()
    targets = []
    for record in records[:MAX_EXPORT_TARGETS]:
        if not isinstance(record, dict):
            continue
        clean = {key: record.get(key) for key in ('name', 'catalogue', 'ra', 'dec', 'type', 'constellation')}
        clean = {key: (str(value)[:200] if value is not None else None) for key, value in clean.items()}
        target = _resolve(clean, index)
        if target is not None:
            targets.append(target)
    return targets


def astrobin_filter_ids(user_id: str) -> dict[str, str]:
    """AstroBin filter ids of the user's own and shared filters, by equipment filter id."""
    items = [
        *equipment_profiles.load_user_filters(user_id).get('items', []),
        *equipment_profiles.load_all_shared_equipment('filters', user_id),
    ]
    return {
        str(item['id']): str(item['astrobin_id'])
        for item in items
        if isinstance(item, dict) and item.get('id') and item.get('astrobin_id')
    }


def _night_dates(session: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], dict[str, Any] | None]:
    nights = [night for night in session.get('nights') or [] if isinstance(night, dict)]
    return {str(night.get('id')): night for night in nights if night.get('id')}, (nights[0] if nights else None)


def _equipment_names(session: dict[str, Any], entry: dict[str, Any]) -> tuple[str, ...]:
    """Optics, camera and mount names from the entry's equipment snapshot, else the session's."""
    snapshot = entry.get('equipment_snapshot') or session.get('equipment_snapshot') or {}
    if not isinstance(snapshot, dict):
        return ()
    names = []
    for part in ('telescope', 'lens', 'camera', 'mount'):
        value = snapshot.get(part)
        name = str(value.get('name') or '').strip() if isinstance(value, dict) else ''
        if name and name not in names:
            names.append(name)
    return tuple(names)


def _entry_rows(session: dict[str, Any], entry: dict[str, Any], astrobin_ids: dict[str, str]) -> list[AcquisitionRow]:
    nights_by_id, first_night = _night_dates(session)
    night = nights_by_id.get(str(entry.get('night_id'))) or first_night or {}
    date = str(night.get('date') or '')[:10]
    sqm = _float(night.get('sqm'))

    breakdown = [row for row in entry.get('filter_breakdown') or [] if isinstance(row, dict)]
    if breakdown:
        return [
            AcquisitionRow(
                date=date,
                number=int(row.get('frame_count') or 0),
                duration_seconds=_float(row.get('sub_exposure_seconds')) or 0.0,
                filter_name=str(row.get('filter') or ''),
                astrobin_filter_id=astrobin_ids.get(str(row.get('filter_id') or '')),
                mean_sqm=sqm,
            )
            for row in breakdown
        ]
    frames = int(entry.get('frame_count') or 0)
    sub = _float(entry.get('sub_exposure_seconds')) or 0.0
    if frames <= 0 or sub <= 0:
        return []
    return [AcquisitionRow(date=date, number=frames, duration_seconds=sub, mean_sqm=sqm)]


def acquisition_from_entries(
    pairs: list[tuple[dict[str, Any], dict[str, Any]]], astrobin_ids: dict[str, str]
) -> Acquisition | None:
    """The acquisition of (session, entry) pairs on one target, oldest night first."""
    if not pairs:
        return None
    rows: list[AcquisitionRow] = []
    equipment: list[str] = []
    for session, entry in pairs:
        rows.extend(_entry_rows(session, entry, astrobin_ids))
        for name in _equipment_names(session, entry):
            if name not in equipment:
                equipment.append(name)
    rows.sort(key=lambda row: row.date)

    first_entry = pairs[0][1]
    index = _dataset_index()
    resolved = _resolve(first_entry, index)
    name = resolved.designation if resolved else str(first_entry.get('name') or '')
    common = resolved.common_name if resolved else ''
    return Acquisition(target_name=name, common_name=common, equipment=tuple(equipment), rows=tuple(rows))


def entry_pairs(user_id: str, session_id: str, entry_id: str) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """The one (session, entry) pair of a log entry, or [] when it is not the user's."""
    session = observation_sessions.get_session(user_id, session_id)
    if not session:
        return []
    for entry in session.get('entries') or []:
        if isinstance(entry, dict) and entry.get('id') == entry_id:
            return [(session, entry)]
    return []


def astrodex_item_pairs(user_id: str, item_id: str) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Every log entry linked to one Astrodex object, across all the user's sessions."""
    pairs = []
    for session in observation_sessions.load_user_sessions(user_id).get('sessions', []):
        if not isinstance(session, dict):
            continue
        for entry in session.get('entries') or []:
            if isinstance(entry, dict) and entry.get('astrodex_item_id') == item_id:
                pairs.append((session, entry))
    return pairs
