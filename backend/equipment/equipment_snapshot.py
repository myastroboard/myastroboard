"""Equipment snapshot: what a combination was made of, frozen when it is chosen for a record.

An Observation Log session (or one of its targets) points to an equipment combination by id. The
combination can change afterwards: a new camera, a reducer added to the telescope, a typo in the
pixel size fixed. The snapshot keeps the optics and names as they were when the combination was
chosen, so the log keeps telling what was really used and editing the equipment never rewrites it.

Only what the record needs is copied: names, the numbers that define the image (focal length,
aperture, pixel size, sensor) and the image scale and field of view derived from them.
"""

import math
from datetime import UTC, datetime
from typing import Any

from equipment import equipment_profiles


def _positive(value: Any) -> float | None:
    try:
        number = float(value)
    except TypeError, ValueError, OverflowError:
        return None
    return number if number > 0 and math.isfinite(number) else None


def _text(value: Any) -> str | None:
    text = str(value).strip() if value is not None else ''
    return text[:200] or None


def _by_id(user_id: str, kind: str, own: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The user's own items of one kind plus the ones shared with them, by id."""
    items: dict[str, dict[str, Any]] = {}
    for item in [*own.get('items', []), *equipment_profiles.load_all_shared_equipment(kind, user_id)]:
        if isinstance(item, dict) and item.get('id'):
            items.setdefault(item['id'], item)
    return items


def _telescope_part(telescope: dict[str, Any]) -> dict[str, Any]:
    focal = _positive(telescope.get('focal_length_mm'))
    effective = _positive(telescope.get('effective_focal_length')) or focal
    aperture = _positive(telescope.get('aperture_mm'))
    return {
        'name': _text(telescope.get('name')),
        'aperture_mm': aperture,
        'focal_length_mm': focal,
        'reducer_barlow_factor': _positive(telescope.get('reducer_barlow_factor')) or 1.0,
        'effective_focal_length_mm': effective,
        'effective_focal_ratio': round(effective / aperture, 2) if effective and aperture else None,
    }


def _camera_part(camera: dict[str, Any]) -> dict[str, Any]:
    width = _positive(camera.get('resolution_width_px'))
    height = _positive(camera.get('resolution_height_px'))
    return {
        'name': _text(camera.get('name')),
        'pixel_size_um': _positive(camera.get('pixel_size_um')),
        'sensor_width_mm': _positive(camera.get('sensor_width_mm')),
        'sensor_height_mm': _positive(camera.get('sensor_height_mm')),
        'resolution_width_px': int(width) if width else None,
        'resolution_height_px': int(height) if height else None,
    }


def build_equipment_snapshot(user_id: str, combination: dict[str, Any]) -> dict[str, Any]:
    """Freeze ``combination`` (own or shared with ``user_id``) with its components as they are now.

    A component the user can no longer reach (deleted, unshared) is left out rather than guessed.
    """
    telescopes, cameras = equipment_profiles.index_telescopes_and_cameras(user_id)
    telescope = telescopes.get(combination.get('telescope_id') or '')
    camera = cameras.get(combination.get('camera_id') or '')
    mounts = _by_id(user_id, 'mounts', equipment_profiles.load_user_mounts(user_id))
    filters = _by_id(user_id, 'filters', equipment_profiles.load_user_filters(user_id))
    mount = mounts.get(combination.get('mount_id') or '')

    snapshot: dict[str, Any] = {
        'captured_at': datetime.now(UTC).isoformat(),
        'combination_name': _text(combination.get('name')),
        'telescope': _telescope_part(telescope) if telescope else None,
        'lens': None,
        'camera': _camera_part(camera) if camera else None,
        'mount': {'name': _text(mount.get('name'))} if mount else None,
        'filters': [
            name
            for name in (
                _text(filters[fid].get('name')) for fid in combination.get('filter_ids') or [] if fid in filters
            )
            if name
        ],
        'image_scale_arcsec_per_px': None,
        'fov_h_deg': None,
        'fov_v_deg': None,
    }
    if telescope is None:
        lens_focal = _positive(combination.get('lens_focal_length_mm'))
        if lens_focal:
            snapshot['lens'] = {
                'focal_length_mm': lens_focal,
                'focal_ratio': _positive(combination.get('lens_focal_ratio')),
            }

    focal = (snapshot['telescope'] or {}).get('effective_focal_length_mm') or (snapshot['lens'] or {}).get(
        'focal_length_mm'
    )
    camera_part = snapshot['camera'] or {}
    pixel = camera_part.get('pixel_size_um')
    if focal and pixel:
        snapshot['image_scale_arcsec_per_px'] = round(206.265 * pixel / focal, 3)
    if focal and pixel and camera_part.get('sensor_width_mm') and camera_part.get('sensor_height_mm'):
        fov = equipment_profiles.calculate_fov(
            focal, camera_part['sensor_width_mm'], camera_part['sensor_height_mm'], pixel
        )
        snapshot['fov_h_deg'] = round(fov.horizontal_fov_deg, 3)
        snapshot['fov_v_deg'] = round(fov.vertical_fov_deg, 3)
    return snapshot
