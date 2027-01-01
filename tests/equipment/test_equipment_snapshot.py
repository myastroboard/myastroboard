"""Tests for the equipment snapshot frozen into Observation Log records (equipment/equipment_snapshot.py)."""

import sys
import types

import pytest

if 'psutil' not in sys.modules:
    sys.modules['psutil'] = types.ModuleType('psutil')

from equipment import equipment_profiles, equipment_snapshot

_TELESCOPE = {
    'id': 'tel',
    'name': 'Newton 200/1000',
    'aperture_mm': 200,
    'focal_length_mm': 1000,
    'reducer_barlow_factor': 0.9,
    'effective_focal_length': 900,
}
_CAMERA = {
    'id': 'cam',
    'name': 'Cam',
    'pixel_size_um': 3.76,
    'sensor_width_mm': 23.5,
    'sensor_height_mm': 15.7,
    'resolution_width_px': 6248,
    'resolution_height_px': 4176,
}


@pytest.fixture
def equipment(monkeypatch):
    """One telescope, camera, mount and filter of the user, and a shared filter from someone else."""
    monkeypatch.setattr(
        equipment_profiles, 'index_telescopes_and_cameras', lambda user_id: ({'tel': _TELESCOPE}, {'cam': _CAMERA})
    )
    monkeypatch.setattr(equipment_profiles, 'load_user_mounts', lambda user_id: {'items': [{'id': 'm', 'name': 'EQ6'}]})
    monkeypatch.setattr(
        equipment_profiles, 'load_user_filters', lambda user_id: {'items': [{'id': 'f1', 'name': 'L-eXtreme'}]}
    )
    monkeypatch.setattr(
        equipment_profiles,
        'load_all_shared_equipment',
        lambda kind, user_id: [{'id': 'f2', 'name': 'UV/IR cut'}] if kind == 'filters' else [],
    )


def test_snapshot_copies_the_components_and_derived_figures(equipment):
    """Names, focal length with the reducer, pixel size, image scale and field are frozen."""
    combination = {
        'name': 'Deep sky',
        'telescope_id': 'tel',
        'camera_id': 'cam',
        'mount_id': 'm',
        'filter_ids': ['f1', 'f2', 'gone'],
    }
    snapshot = equipment_snapshot.build_equipment_snapshot('u1', combination)

    assert snapshot['combination_name'] == 'Deep sky'
    assert snapshot['telescope']['name'] == 'Newton 200/1000'
    assert snapshot['telescope']['effective_focal_length_mm'] == 900
    assert snapshot['telescope']['effective_focal_ratio'] == 4.5
    assert snapshot['telescope']['reducer_barlow_factor'] == 0.9
    assert snapshot['camera']['name'] == 'Cam'
    assert snapshot['camera']['resolution_width_px'] == 6248
    assert snapshot['mount'] == {'name': 'EQ6'}
    assert snapshot['filters'] == ['L-eXtreme', 'UV/IR cut']  # a deleted filter is left out
    assert snapshot['lens'] is None
    # 206.265 * 3.76 / 900, then the angles of 23.5 mm and 15.7 mm behind 900 mm
    assert snapshot['image_scale_arcsec_per_px'] == pytest.approx(0.862, abs=1e-3)
    assert snapshot['fov_h_deg'] == pytest.approx(1.496, abs=1e-3)
    assert snapshot['fov_v_deg'] == pytest.approx(0.9996, abs=1e-3)
    assert snapshot['captured_at']


def test_snapshot_of_a_camera_with_a_lens(equipment):
    """A camera-only combination records its lens and derives the scale from it."""
    combination = {'name': 'Wide', 'camera_id': 'cam', 'lens_focal_length_mm': 135, 'lens_focal_ratio': 2}
    snapshot = equipment_snapshot.build_equipment_snapshot('u1', combination)

    assert snapshot['telescope'] is None
    assert snapshot['lens'] == {'focal_length_mm': 135.0, 'focal_ratio': 2.0}
    assert snapshot['image_scale_arcsec_per_px'] == pytest.approx(206.265 * 3.76 / 135, abs=1e-3)


def test_snapshot_without_a_camera_has_no_scale(equipment):
    """A visual combination (telescope only) has no image scale or field to freeze."""
    snapshot = equipment_snapshot.build_equipment_snapshot('u1', {'name': 'Visual', 'telescope_id': 'tel'})

    assert snapshot['telescope']['name'] == 'Newton 200/1000'
    assert snapshot['camera'] is None
    assert snapshot['image_scale_arcsec_per_px'] is None
    assert snapshot['fov_h_deg'] is None
    assert snapshot['mount'] is None
    assert snapshot['filters'] == []


def test_snapshot_leaves_out_unreachable_or_incomplete_parts(equipment, monkeypatch):
    """A component the user can no longer reach is left out; bad numbers become None."""
    monkeypatch.setattr(
        equipment_profiles,
        'index_telescopes_and_cameras',
        lambda user_id: ({}, {'cam': {'id': 'cam', 'name': '  ', 'pixel_size_um': 'n/a'}}),
    )
    snapshot = equipment_snapshot.build_equipment_snapshot(
        'u1', {'name': 'Broken', 'telescope_id': 'deleted', 'camera_id': 'cam'}
    )

    assert snapshot['telescope'] is None
    assert snapshot['camera']['name'] is None
    assert snapshot['camera']['pixel_size_um'] is None
    assert snapshot['image_scale_arcsec_per_px'] is None


def test_malformed_equipment_items_are_ignored(equipment, monkeypatch):
    """An item that is not an object, or has no id, cannot be picked by a combination."""
    monkeypatch.setattr(
        equipment_profiles,
        'load_user_mounts',
        lambda user_id: {'items': ['junk', {'name': 'No id'}, {'id': 'm', 'name': 'EQ6'}]},
    )
    snapshot = equipment_snapshot.build_equipment_snapshot('u1', {'name': 'Rig', 'mount_id': 'm'})

    assert snapshot['mount']['name'] == 'EQ6'
