"""
Equipment Profiles Module - Astrophotography Equipment Management
Manages user equipment profiles: telescopes, cameras, mounts, filters, and combinations
"""

import math
import re
import uuid
from collections.abc import Callable, Iterator
from dataclasses import MISSING, asdict, dataclass, fields
from datetime import UTC, datetime
from enum import Enum
from typing import Any, NamedTuple, overload

from db import documents, queries
from utils.json_values import finite_number, text_or_empty
from utils.logging_config import get_logger

logger = get_logger(__name__)


@overload
def _get_float_or_none(value: float | str | None, default: float) -> float: ...
@overload
def _get_float_or_none(value: float | str | None, default: None = None) -> float | None: ...
def _get_float_or_none(value: float | str | None, default: float | None = None) -> float | None:
    """Convert an optional numeric form field to a float, treating '' and None as unset.

    Checks explicitly for None/'' rather than falsiness so a legitimate 0 (e.g. a lens focal
    ratio) is stored as 0.0 instead of being silently discarded as "not provided". Raises
    ``ValueError`` for a value that is not a finite number.
    """
    if value is None or value == '':
        return default
    number = finite_number(value)
    if number is None:
        raise ValueError('not a finite number')
    return number


def _stored_float(item: dict[str, Any], key: str, default: float) -> float:
    """A float field of a stored profile row: rows are written by asdict() from float fields."""
    return item.get(key, default)


def _parse_optional_bool(value: bool | float | str | None) -> bool | None:
    """Parse an optional tri-state boolean form field. '' and None mean "not set" (-> None)."""
    if value is None or value == '':
        return None
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ('true', '1', 'yes', 'on')


class TelescopeType(str, Enum):  # noqa: UP042 - StrEnum changes str()/format() of members
    """Telescope types"""

    REFRACTOR = "Refractor"
    APO = "Apochromatic Refractor (APO)"
    REFLECTOR = "Reflector"
    SCT = "Schmidt-Cassegrain (SCT)"
    EDGEHD = "EdgeHD"
    RASA = "Rowe Ackerman Schmidt Astrograph (RASA)"
    RC = "Ritchey-Chrétien (RC)"
    NEWTONIAN = "Newtonian"
    MAKSUTOV = "Maksutov-Cassegrain"
    CASSEGRAIN = "Cassegrain"
    DOBSONIAN = "Dobsonian"


class SamplingClassification(str, Enum):  # noqa: UP042 - StrEnum changes str()/format() of members
    """Image sampling classification"""

    UNDERSAMPLED = "Undersampled"
    OPTIMAL = "Optimal"
    OVERSAMPLED = "Oversampled"


# ============================================================
# Data Models
# ============================================================


@dataclass
class Telescope:
    """Telescope profile"""

    id: str
    name: str
    manufacturer: str
    telescope_type: str
    aperture_mm: float  # Aperture in mm
    focal_length_mm: float  # Native focal length in mm
    native_focal_ratio: float  # Auto-calculated: focal_length / aperture
    weight_kg: float = 0.0  # Weight in kg (for payload calculation)
    reducer_barlow_factor: float = 1.0  # Optional reducer/barlow factor
    effective_focal_length: float = 0.0  # Auto-calculated: focal_length * factor
    effective_focal_ratio: float = 0.0  # Auto-calculated: effective_focal_length / aperture
    notes: str = ""
    created_at: str = ""
    updated_at: str = ""
    is_shared: bool = False
    is_disabled: bool = False

    def __post_init__(self):
        """Calculate derived values"""
        if self.aperture_mm > 0:
            self.native_focal_ratio = round(self.focal_length_mm / self.aperture_mm, 2)
            self.effective_focal_length = round(self.focal_length_mm * self.reducer_barlow_factor, 1)
            self.effective_focal_ratio = round(self.effective_focal_length / self.aperture_mm, 2)


@dataclass
class Camera:
    """Camera profile"""

    id: str
    name: str
    manufacturer: str
    sensor_width_mm: float  # Sensor width in mm
    sensor_height_mm: float  # Sensor height in mm
    resolution_width_px: int  # Resolution width in pixels
    resolution_height_px: int  # Resolution height in pixels
    pixel_size_um: float  # Pixel size in micrometers
    sensor_type: str  # CMOS/CCD, Mono/Color
    weight_kg: float = 0.0  # Weight in kg (for payload calculation)
    sensor_diagonal_mm: float = 0.0  # Auto-calculated
    cooling_supported: bool = False
    min_temperature_c: float | None = None
    read_noise_e: float | None = None  # Read noise in electrons
    quantum_efficiency: float | None = None  # QE percentage
    notes: str = ""
    created_at: str = ""
    updated_at: str = ""
    is_shared: bool = False
    is_disabled: bool = False

    def __post_init__(self):
        """Calculate derived values"""
        self.sensor_diagonal_mm = round(math.sqrt(self.sensor_width_mm**2 + self.sensor_height_mm**2), 2)


# Mount types that track past the meridian and eventually need a flip. A wedge-mounted
# fork mount also flips, so meridian_flip_required stays an explicit stored override
# (defaulted from this set) rather than being recomputed from mount_type on every read.
_MERIDIAN_FLIP_MOUNT_TYPES = {"Equatorial"}


@dataclass
class Mount:
    """Mount profile"""

    id: str
    name: str
    manufacturer: str = ""
    mount_type: str = ""  # Equatorial / Alt-Az
    payload_capacity_kg: float = 0.0  # Maximum payload capacity in kg
    recommended_payload_kg: float = 0.0  # Auto-calculated: 50-70% of max
    tracking_accuracy_arcsec: float | None = None  # Periodic error in arcsec
    guiding_supported: bool = False
    # v1.4 meridian-flip estimator fields. Absent keys on older data fall back to these
    # defaults on load, exactly like the other optional fields - no migration needed.
    meridian_flip_required: bool | None = None  # None -> derived from mount_type
    meridian_flip_delay_min: float = 0.0  # minutes tracked past the meridian before a flip is needed
    meridian_flip_duration_min: float = 5.0  # dead time for the flip + re-centre + re-guide
    notes: str = ""
    created_at: str = ""
    updated_at: str = ""
    is_shared: bool = False
    is_disabled: bool = False

    def __post_init__(self):
        """Calculate recommended payload and normalise the meridian-flip fields."""
        if self.payload_capacity_kg > 0:
            # Recommended imaging payload: 75% of max capacity
            self.recommended_payload_kg = round(self.payload_capacity_kg * 0.75, 2)

        if self.meridian_flip_required is None:
            self.meridian_flip_required = self.mount_type in _MERIDIAN_FLIP_MOUNT_TYPES
        else:
            self.meridian_flip_required = bool(self.meridian_flip_required)
        self.meridian_flip_delay_min = max(0.0, min(120.0, float(self.meridian_flip_delay_min or 0.0)))
        self.meridian_flip_duration_min = max(0.0, min(60.0, float(self.meridian_flip_duration_min or 0.0)))


_MOUNT_FLIP_FIELDS = ('meridian_flip_required', 'meridian_flip_delay_min', 'meridian_flip_duration_min')


def normalize_mount_flip_fields(mount: dict[str, Any] | None) -> dict[str, Any] | None:
    """Backfill the v1.4 meridian-flip fields on a raw mount dict read from disk.

    Mount profiles written before v1.4 have no ``meridian_flip_required`` /
    ``meridian_flip_delay_min`` / ``meridian_flip_duration_min`` keys.
    ``Mount.__post_init__`` derives their defaults, but the read paths (``get_mount``,
    ``load_user_mounts``, ``index_owned_and_shared_equipment``) hand back the stored
    dict verbatim without ever reconstructing the dataclass - so a consumer such as
    the meridian-flip estimator sees ``None`` for ``meridian_flip_required`` and
    silently does nothing.

    This applies exactly the same defaults on a shallow copy (the input dict is never
    mutated, so nothing is rewritten to disk). Idempotent: a dict that already carries
    all three keys is returned unchanged.
    """
    if not mount or all(key in mount for key in _MOUNT_FLIP_FIELDS):
        return mount
    known = {f.name for f in fields(Mount)}
    try:
        rebuilt = asdict(Mount(**{k: v for k, v in mount.items() if k in known}))
    except TypeError, ValueError:
        return mount
    return {**mount, **{key: rebuilt[key] for key in _MOUNT_FLIP_FIELDS}}


@dataclass
class Filter:
    """Filter profile"""

    id: str
    name: str
    manufacturer: str = ""
    filter_type: str = ""  # LRGB / narrowband / broadband
    central_wavelength_nm: float | None = None  # Central wavelength in nm
    bandwidth_nm: float | None = None  # Bandwidth in nm
    transmission_curve: str | None = None  # JSON/CSV transmission data
    intended_use: str = ""  # e.g., "emission nebulae", "broadband imaging"
    notes: str = ""
    # The filter's id in AstroBin's equipment database, for the AstroBin acquisition export.
    astrobin_id: str = ""
    created_at: str = ""
    updated_at: str = ""
    is_shared: bool = False
    is_disabled: bool = False


@dataclass
class Accessory:
    """Accessory profile (field flattener, focuser, etc.)"""

    id: str
    name: str
    manufacturer: str
    accessory_type: str  # e.g., "Field Flattener", "Focuser", "Filter Wheel", etc.
    weight_kg: float = 0.0  # Weight in kg (for payload calculation)
    notes: str = ""
    created_at: str = ""
    updated_at: str = ""
    is_shared: bool = False
    is_disabled: bool = False


@dataclass
class EquipmentCombination:
    """Equipment combination analysis"""

    id: str
    name: str
    telescope_id: str | None = None
    camera_id: str | None = None
    mount_id: str | None = None
    filter_ids: list[str] | None = None  # List of filter IDs
    accessory_ids: list[str] | None = None  # List of accessory IDs
    notes: str = ""
    created_at: str = ""
    updated_at: str = ""
    is_disabled: bool = False
    guide_camera_id: str | None = None  # Separate guide camera, purely informational
    lens_focal_length_mm: float | None = None  # Camera-only combos (no telescope): lens on the camera
    lens_focal_ratio: float | None = None  # Camera-only combos: lens f-ratio

    def __post_init__(self):
        if self.filter_ids is None:
            self.filter_ids = []
        if self.accessory_ids is None:
            self.accessory_ids = []


@dataclass
class FOVCalculation:
    """Field of View calculation results"""

    horizontal_fov_deg: float
    vertical_fov_deg: float
    diagonal_fov_deg: float
    image_scale_arcsec_per_px: float
    sampling_classification: str
    telescope_name: str = ""
    camera_name: str = ""


@dataclass
class CombinationAnalysis:
    """Equipment combination analysis results"""

    combination_id: str
    telescope: dict[str, Any] | None = None
    camera: dict[str, Any] | None = None
    mount: dict[str, Any] | None = None
    filters: list[dict[str, Any]] | None = None
    accessories: list[dict[str, Any]] | None = None
    fov_calculation: FOVCalculation | None = None
    suitability: list[str] | None = None
    recommendations: list[str] | None = None

    def __post_init__(self):
        if self.filters is None:
            self.filters = []
        if self.accessories is None:
            self.accessories = []
        if self.suitability is None:
            self.suitability = []
        if self.recommendations is None:
            self.recommendations = []


# ============================================================
# Record cleaning
#
# Shared equipment is listed next to everyone else's, and combinations of all members are scanned
# together: a field of the wrong type must cost that field only. Each field takes the type its
# data model above declares.
# ============================================================


def _clean_number(value: Any) -> float | None:
    number = finite_number(value)
    return value if number is not None and not isinstance(value, str) else number


def _clean_optional_text(value: Any) -> str | None:
    return text_or_empty(value) if isinstance(value, (str, int, float)) and not isinstance(value, bool) else None


def _clean_optional_bool(value: Any) -> bool | None:
    return _parse_optional_bool(value) if isinstance(value, (bool, int, float, str)) else None


def _clean_ids(value: Any) -> list[str]:
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


_FIELD_CLEANERS: dict[Any, Callable[[Any], Any]] = {
    str: text_or_empty,
    float: _clean_number,
    int: _clean_number,
    bool: lambda value: bool(_clean_optional_bool(value)),
    str | None: _clean_optional_text,
    float | None: _clean_number,
    bool | None: _clean_optional_bool,
    list[str] | None: _clean_ids,
}
_MODELS: dict[str, Any] = {
    'telescopes': Telescope,
    'cameras': Camera,
    'mounts': Mount,
    'filters': Filter,
    'accessories': Accessory,
    'combinations': EquipmentCombination,
}


def _field_cleaners(model: Any) -> dict[str, tuple[Callable[[Any], Any], Any]]:
    """``{field: (cleaner, value used for an unusable number)}`` of one data model."""
    cleaners: dict[str, tuple[Callable[[Any], Any], Any]] = {}
    for field in fields(model):
        fallback = field.default if field.default is not MISSING else 0.0
        cleaners[field.name] = (_FIELD_CLEANERS[field.type], fallback if field.type in (float, int) else None)
    return cleaners


_CLEANERS_BY_TYPE = {equipment_type: _field_cleaners(model) for equipment_type, model in _MODELS.items()}


def _clean_record(equipment_type: str, item: dict[str, Any]) -> dict[str, Any]:
    """A copy of ``item`` whose fields have the type of their data model.

    Absent fields stay absent (older records), except the id and the name every page relies on.
    """
    record = {'id': '', 'name': '', **item}
    for name, (cleaner, fallback) in _CLEANERS_BY_TYPE[equipment_type].items():
        if name in record:
            value = cleaner(record[name])
            record[name] = fallback if value is None else value
    return record


def _clean_records(equipment_type: str, items: Any) -> list[dict[str, Any]]:
    """The usable records of a stored list, each one cleaned (see :func:`_clean_record`)."""
    if not isinstance(items, list):
        return []
    return [_clean_record(equipment_type, item) for item in items if isinstance(item, dict)]


# ============================================================
# Storage (user_documents kind "equipment.<type>", one document per user and type)
# ============================================================


def equipment_kind(equipment_type: str) -> str:
    """user_documents kind holding one user's equipment of *equipment_type*."""
    return f'equipment.{equipment_type}'


def validate_equipment_data(data: list[int] | str | dict[str, Any]) -> tuple[bool, str]:
    """
    Validate an equipment document before it is stored

    Returns:
        Tuple of (is_valid, error_message)
    """
    if not isinstance(data, dict):
        return False, "JSON root must be an object"

    if 'items' not in data or not isinstance(data['items'], list):
        return False, "Missing or invalid 'items' array"

    return True, ""


def _load_equipment_document(user_id: str, equipment_type: str) -> dict[str, Any] | None:
    """The stored document, or None when there is none (or it cannot be used)."""
    try:
        data = documents.get_document(user_id, equipment_kind(equipment_type))
    except Exception as e:
        logger.error(f"Error loading {equipment_type} for {user_id}: {e}")
        return None
    if data is not None and not validate_equipment_data(data)[0]:
        logger.error(f"Stored {equipment_type} of {user_id} are malformed; starting from empty")
        return None
    if data is not None:
        data['items'] = _clean_records(equipment_type, data['items'])
    return data


def safe_save_equipment(user_id: str, equipment_type: str, data: dict[str, Any]) -> bool:
    """
    Validate and store a user's equipment of one type (one transaction, nothing half-written)

    Returns:
        True if save successful, False otherwise
    """
    is_valid, error_msg = validate_equipment_data(data)
    if not is_valid:
        logger.error(f"Validation failed for {equipment_type} of {user_id}: {error_msg}")
        return False
    try:
        documents.put_document(user_id, equipment_kind(equipment_type), data)
        return True
    except Exception as e:
        logger.error(f"Error during safe save: {e}")
        return False


def _iter_equipment_documents(equipment_type: str) -> Iterator[tuple[str, dict[str, Any]]]:
    """``(owner_id, data)`` for every user's document of *equipment_type* (malformed ones skipped)."""
    for owner_id, _doc_key, data in documents.list_documents(equipment_kind(equipment_type)):
        if isinstance(data, dict) and isinstance(data.get('items'), list):
            yield owner_id, {**data, 'items': _clean_records(equipment_type, data['items'])}


# ============================================================
# Shared Equipment Helpers
# ============================================================


def load_all_shared_equipment(equipment_type: str, exclude_user_id: str) -> list[dict[str, Any]]:
    """Return items marked is_shared=True from all users except exclude_user_id.

    Each returned item is annotated with owner_id and owner_username, and comes without the
    notes, which stay with its owner.
    """
    from utils.auth import user_manager

    user_map = user_manager.display_names_by_id()

    shared_items: list[dict[str, Any]] = []
    try:
        for owner_id, item in queries.shared_equipment(equipment_type, exclude_user_id):
            if not isinstance(item, dict):  # a row that could not be read
                continue
            annotated = _clean_record(equipment_type, item)
            annotated.pop('notes', None)
            annotated['owner_id'] = owner_id
            annotated['owner_username'] = user_map.get(owner_id, owner_id)
            shared_items.append(annotated)
    except Exception as e:
        logger.error(f"Error scanning shared equipment ({equipment_type}): {e}")

    return shared_items


_BASIC_EQUIPMENT_TYPES = ('telescopes', 'cameras', 'mounts', 'filters', 'accessories')


def index_owned_and_shared_equipment(user_id: str) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Build (own_by_id, shared_by_id) indexes across all 5 basic equipment types.

    Exposed (not module-private) so a caller that needs the same index for several combinations
    in one request (e.g. the combinations list endpoint) can build it once and pass it into
    compute_combination_share_status/compute_combination_validity_status via their
    `equipment_index` param, instead of each call re-scanning the equipment directory.
    """
    loaders = {
        'telescopes': load_user_telescopes,
        'cameras': load_user_cameras,
        'mounts': load_user_mounts,
        'filters': load_user_filters,
        'accessories': load_user_accessories,
    }
    own_by_id: dict[str, dict[str, Any]] = {}
    shared_by_id: dict[str, dict[str, Any]] = {}
    for eq_type in _BASIC_EQUIPMENT_TYPES:
        for item in loaders[eq_type](user_id).get('items', []):
            own_by_id[item['id']] = item
        for item in load_all_shared_equipment(eq_type, user_id):
            shared_by_id[item['id']] = item
    return own_by_id, shared_by_id


def index_telescopes_and_cameras(user_id: str) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Return (telescopes_by_id, cameras_by_id) merging this user's own + all shared items.

    Used by SkyTonight's combination-aware scoring to resolve a combination's
    telescope_id/camera_id into full equipment dicts without re-reading every equipment document
    per combination.
    """
    telescopes_by_id: dict[str, dict[str, Any]] = {}
    for item in load_user_telescopes(user_id).get('items', []):
        telescopes_by_id[item['id']] = item
    for item in load_all_shared_equipment('telescopes', user_id):
        telescopes_by_id[item['id']] = item

    cameras_by_id: dict[str, dict[str, Any]] = {}
    for item in load_user_cameras(user_id).get('items', []):
        cameras_by_id[item['id']] = item
    for item in load_all_shared_equipment('cameras', user_id):
        cameras_by_id[item['id']] = item

    return telescopes_by_id, cameras_by_id


def _combination_reference_ids(combination: dict[str, Any]) -> list[str]:
    """Flatten every equipment id a combination references into one list."""
    ref_ids: list[str] = []
    for field in ('telescope_id', 'camera_id', 'guide_camera_id', 'mount_id'):
        val = combination.get(field)
        if val:
            ref_ids.append(val)
    ref_ids.extend(combination.get('filter_ids') or [])
    ref_ids.extend(combination.get('accessory_ids') or [])
    return ref_ids


class EquipmentNotFoundError(LookupError):
    """The user owns no equipment, or no combination, with this id."""


class UnavailableEquipmentError(ValueError):
    """A combination names equipment that is neither the user's own nor shared with them."""


class EquipmentUse(NamedTuple):
    """What keeps an item from being deleted: its owner's combinations, by name, and how many
    combinations of other members, which are only counted."""

    own: list[str]
    others: int


def _component_ids(combination: dict[str, Any], equipment_type: str) -> set[str]:
    """The ids of one equipment type a combination, stored or submitted, is made of, as they are stored."""
    fields = queries.COMBINATION_SCALAR_FIELDS.get(equipment_type, ())
    ids = {_clean_optional_text(combination.get(field)) for field in fields}
    role = queries.COMBINATION_LIST_ROLES.get(equipment_type)
    if role:
        ids.update(_clean_ids(combination.get(f'{role}_ids')))
    return {equipment_id for equipment_id in ids if equipment_id}


def _check_components(user_id: str, combination: dict[str, Any], stored: dict[str, Any] | None = None) -> None:
    """Raise UnavailableEquipmentError unless every component is the user's own or shared with them.

    A component already in ``stored``, the combination being edited, may stay: the combination of
    a user whose friend stopped sharing a mount can still be renamed.
    """
    for equipment_type in _BASIC_EQUIPMENT_TYPES:
        added = _component_ids(combination, equipment_type) - _component_ids(stored or {}, equipment_type)
        if not added:
            continue
        own = (_load_equipment_document(user_id, equipment_type) or {}).get('items', [])
        shared = load_all_shared_equipment(equipment_type, user_id)
        if not added <= {item['id'] for item in (*own, *shared)}:
            raise UnavailableEquipmentError(f'{equipment_type}: not available to this user')


def _find_combinations_referencing(equipment_type: str, equipment_id: str) -> list[dict[str, Any]]:
    """Return {name, owner_id} for every combination (any user) referencing this equipment id.

    Used as a delete-guard: equipment referenced by a combination cannot be removed while the
    reference exists. Searches every user's combinations (not just the owner's) because a
    *shared* item can be referenced by another user's combination.
    """
    try:
        return queries.combinations_referencing(equipment_type, equipment_id)
    except Exception as e:
        logger.error(f"Error scanning combinations referencing {equipment_type}/{equipment_id}: {e}")
        return []


def _delete_equipment(
    user_id: str,
    equipment_type: str,
    equipment_id: str,
    load: Callable[[str], dict[str, Any]],
    save: Callable[[str, dict[str, Any]], bool],
) -> tuple[bool, EquipmentUse | None]:
    """Delete an item of the user, unless a combination is made with it.

    Raises EquipmentNotFoundError for an item that is not theirs, whoever uses it. Combinations of
    other members count while the item is shared: its owner takes it back by no longer sharing it.
    Returns (False, use) when it is in use, (False, None) on a generic failure.
    """
    try:
        data = load(user_id)
        item = next((item for item in data['items'] if item['id'] == equipment_id), None)
        if item is None:
            raise EquipmentNotFoundError(f'{equipment_type}: not found')
        references = _find_combinations_referencing(equipment_type, equipment_id)
        own = [reference['name'] for reference in references if reference['owner_id'] == user_id]
        others = len(references) - len(own) if item.get('is_shared') else 0
        if own or others:
            return False, EquipmentUse(own, others)
        data['items'] = [item for item in data['items'] if item['id'] != equipment_id]
        return save(user_id, data), None
    except EquipmentNotFoundError:
        raise
    except Exception as e:
        logger.error(f"Error deleting an item of {equipment_type}: {e}")
        return False, None


def compute_combination_validity_status(
    combination: dict[str, Any],
    user_id: str,
    equipment_index: tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Compute is_valid/invalid_reasons for a combination (feature.md's 'autocheck' requirement).

    Distinct from is_disabled (the combination's own explicit toggle): is_valid is computed
    automatically and turns False as soon as any referenced equipment item is disabled - or,
    defensively, no longer resolvable at all (covers combinations created before delete-guards
    existed, where a referenced item may already be gone).

    `equipment_index` lets a caller that's computing this for several combinations in one request
    (e.g. the combinations list endpoint) pass in a single `index_owned_and_shared_equipment`
    result instead of every combination re-scanning the equipment directory from scratch.
    """
    own_by_id, shared_by_id = equipment_index or index_owned_and_shared_equipment(user_id)

    invalid_reasons: list[str] = []
    disabled_component_ids: list[str] = []

    for eq_id in _combination_reference_ids(combination):
        item = own_by_id.get(eq_id) or shared_by_id.get(eq_id)
        if item is None:
            invalid_reasons.append(f'missing:{eq_id}')
            disabled_component_ids.append(eq_id)
        elif item.get('is_disabled', False):
            invalid_reasons.append(f'disabled:{eq_id}')
            disabled_component_ids.append(eq_id)

    return {
        'is_valid': not invalid_reasons,
        'invalid_reasons': invalid_reasons,
        'disabled_component_ids': disabled_component_ids,
    }


def compute_combination_share_status(
    combination: dict[str, Any],
    user_id: str,
    equipment_index: tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Compute is_shared, has_broken_share, and broken_items for a combination.

    A combination is 'shared' iff ALL constituent equipment items are accessible
    (own or from others) and have is_shared=True.
    'has_broken_share' is True when a referenced item can no longer be found in
    any user's shared pool (it was previously accessible but is now gone/unshared).

    `equipment_index` - see compute_combination_validity_status.
    """
    own_by_id, shared_by_id = equipment_index or index_owned_and_shared_equipment(user_id)
    ref_ids = _combination_reference_ids(combination)

    is_shared = True
    has_broken_share = False
    broken_items: list[str] = []

    for eq_id in ref_ids:
        if eq_id in own_by_id:
            if not own_by_id[eq_id].get('is_shared', False):
                is_shared = False
        elif eq_id in shared_by_id:
            pass  # still shared by owner, counts as shared
        else:
            # Not found anywhere - previously accessible but now gone/unshared
            is_shared = False
            has_broken_share = True
            broken_items.append(eq_id)

    # Build per-equipment-id metadata for the UI (shared status of each item)
    items_share_info: dict[str, dict[str, Any]] = {}
    for eq_id in ref_ids:
        if eq_id in own_by_id:
            item = own_by_id[eq_id]
            items_share_info[eq_id] = {
                'is_shared': bool(item.get('is_shared', False)),
                'owner_id': user_id,
                'owner_username': None,  # own item
            }
        elif eq_id in shared_by_id:
            item = shared_by_id[eq_id]
            items_share_info[eq_id] = {
                'is_shared': True,
                'owner_id': item.get('owner_id'),
                'owner_username': item.get('owner_username'),
            }
        else:
            items_share_info[eq_id] = {'is_shared': False, 'owner_id': None, 'owner_username': None}

    return {
        'is_shared': is_shared and bool(ref_ids),
        'has_broken_share': has_broken_share,
        'broken_items': broken_items,
        'items_share_info': items_share_info,
    }


def load_all_shared_combinations(exclude_user_id: str) -> list[dict[str, Any]]:
    """Return combinations from other users whose constituent equipment is all shared.

    Computes share status from the owner's perspective for each combination. The notes stay
    with the owner.
    """
    from utils.auth import user_manager

    user_map = user_manager.display_names_by_id()

    result: list[dict[str, Any]] = []
    try:
        for owner_id, data in _iter_equipment_documents('combinations'):
            if owner_id == exclude_user_id:
                continue
            for combo in data.get('items', []):
                try:
                    # Compute from the owner's perspective
                    status = compute_combination_share_status(combo, owner_id)
                    if not status['is_shared']:
                        continue
                    validity = compute_combination_validity_status(combo, owner_id)
                except Exception as e:
                    # The combinations of the other owners stay available
                    logger.error(f"Combination of user {owner_id} left out of the shared ones: {type(e).__name__}")
                    continue
                annotated = {**combo, **status, **validity}
                annotated.pop('notes', None)
                annotated['owner_id'] = owner_id
                annotated['owner_username'] = user_map.get(owner_id, owner_id)
                result.append(annotated)
    except Exception as e:
        logger.error(f"Error scanning shared combinations: {e}")

    return result


# ============================================================
# CRUD Operations - Telescopes
# ============================================================


def active_combinations_for_user(user_id: str) -> list[dict[str, Any]]:
    """Return the user's enabled and valid equipment combinations, own first then shared.

    See compute_combination_validity_status for what "valid" means.
    """
    combos_blob = load_user_combinations(user_id)
    own_combinations = list(combos_blob.get('items', []) if isinstance(combos_blob, dict) else [])

    active_combinations: list[dict[str, Any]] = []
    for combo in own_combinations:
        if combo.get('is_disabled'):
            continue
        validity = compute_combination_validity_status(combo, user_id)
        if validity['is_valid']:
            active_combinations.append(combo)
    for combo in load_all_shared_combinations(user_id):
        if combo.get('is_disabled') or not combo.get('is_valid', True):
            continue
        active_combinations.append(combo)
    return active_combinations


def load_user_telescopes(user_id: str) -> dict[str, Any]:
    """Load user's telescope profiles"""
    data = _load_equipment_document(user_id, 'telescopes')
    if data is None:
        return {'user_id': user_id, 'created_at': datetime.now(UTC).isoformat(), 'items': []}
    return data


def save_user_telescopes(user_id: str, data: dict[str, Any]) -> bool:
    """Save user's telescope profiles with safety checks"""
    data['updated_at'] = datetime.now(UTC).isoformat()
    return safe_save_equipment(user_id, 'telescopes', data)


def create_telescope(user_id: str, telescope_data: dict[str, Any]) -> dict[str, Any] | None:
    """Create a new telescope profile"""
    try:
        # Create telescope object with auto-calculated fields
        telescope = Telescope(
            id=str(uuid.uuid4()),
            name=telescope_data['name'],
            manufacturer=telescope_data.get('manufacturer', ''),
            telescope_type=telescope_data['telescope_type'],
            aperture_mm=float(telescope_data['aperture_mm']),
            focal_length_mm=float(telescope_data['focal_length_mm']),
            weight_kg=_get_float_or_none(telescope_data.get('weight_kg'), 0.0),
            reducer_barlow_factor=_get_float_or_none(telescope_data.get('reducer_barlow_factor'), 1.0),
            native_focal_ratio=0.0,  # Will be calculated
            effective_focal_length=0.0,  # Will be calculated
            effective_focal_ratio=0.0,  # Will be calculated
            notes=telescope_data.get('notes', ''),
            created_at=datetime.now(UTC).isoformat(),
            updated_at=datetime.now(UTC).isoformat(),
            is_shared=bool(telescope_data.get('is_shared', False)),
            is_disabled=bool(telescope_data.get('is_disabled', False)),
        )

        # Load existing data
        data = load_user_telescopes(user_id)

        # Add new telescope
        record = _clean_record('telescopes', asdict(telescope))
        data['items'].append(record)

        # Save
        if save_user_telescopes(user_id, data):
            return record
        return None

    except Exception as e:
        logger.error(f"Error creating telescope: {e}")
        return None


def get_telescope(user_id: str, telescope_id: str) -> dict[str, Any] | None:
    """Get a specific telescope profile"""
    data = load_user_telescopes(user_id)
    for item in data['items']:
        if item['id'] == telescope_id:
            return item
    return None


def update_telescope(user_id: str, telescope_id: str, telescope_data: dict[str, Any]) -> dict[str, Any] | None:
    """Update a telescope profile"""
    try:
        data = load_user_telescopes(user_id)

        for i, item in enumerate(data['items']):
            if item['id'] == telescope_id:
                # Update with recalculation
                telescope = Telescope(
                    id=telescope_id,
                    name=telescope_data['name'],
                    manufacturer=telescope_data.get('manufacturer', item.get('manufacturer', '')),
                    telescope_type=telescope_data['telescope_type'],
                    aperture_mm=float(telescope_data['aperture_mm']),
                    focal_length_mm=float(telescope_data['focal_length_mm']),
                    weight_kg=_get_float_or_none(
                        telescope_data.get('weight_kg'), _stored_float(item, 'weight_kg', 0.0)
                    ),
                    reducer_barlow_factor=_get_float_or_none(telescope_data.get('reducer_barlow_factor'), 1.0),
                    native_focal_ratio=0.0,
                    effective_focal_length=0.0,
                    effective_focal_ratio=0.0,
                    notes=telescope_data.get('notes', ''),
                    created_at=item.get('created_at', datetime.now(UTC).isoformat()),
                    updated_at=datetime.now(UTC).isoformat(),
                    is_shared=bool(telescope_data.get('is_shared', item.get('is_shared', False))),
                    is_disabled=bool(telescope_data.get('is_disabled', item.get('is_disabled', False))),
                )

                record = _clean_record('telescopes', asdict(telescope))
                data['items'][i] = record

                if save_user_telescopes(user_id, data):
                    return record
                return None

        return None

    except Exception as e:
        logger.error(f"Error updating telescope: {e}")
        return None


def delete_telescope(user_id: str, telescope_id: str) -> tuple[bool, EquipmentUse | None]:
    """Delete a telescope profile (see _delete_equipment)."""
    return _delete_equipment(user_id, 'telescopes', telescope_id, load_user_telescopes, save_user_telescopes)


# ============================================================
# CRUD Operations - Cameras
# ============================================================


def load_user_cameras(user_id: str) -> dict[str, Any]:
    """Load user's camera profiles"""
    data = _load_equipment_document(user_id, 'cameras')
    if data is None:
        return {'user_id': user_id, 'created_at': datetime.now(UTC).isoformat(), 'items': []}
    return data


def save_user_cameras(user_id: str, data: dict[str, Any]) -> bool:
    """Save user's camera profiles with safety checks"""
    data['updated_at'] = datetime.now(UTC).isoformat()
    return safe_save_equipment(user_id, 'cameras', data)


def create_camera(user_id: str, camera_data: dict[str, Any]) -> dict[str, Any] | None:
    """Create a new camera profile"""
    try:
        camera = Camera(
            id=str(uuid.uuid4()),
            name=camera_data['name'],
            manufacturer=camera_data['manufacturer'],
            sensor_width_mm=float(camera_data['sensor_width_mm']),
            sensor_height_mm=float(camera_data['sensor_height_mm']),
            resolution_width_px=int(camera_data['resolution_width_px']),
            resolution_height_px=int(camera_data['resolution_height_px']),
            pixel_size_um=float(camera_data['pixel_size_um']),
            sensor_type=camera_data['sensor_type'],
            weight_kg=_get_float_or_none(camera_data.get('weight_kg'), 0.0),
            sensor_diagonal_mm=0.0,  # Will be calculated
            cooling_supported=camera_data.get('cooling_supported', False),
            min_temperature_c=_get_float_or_none(camera_data.get('min_temperature_c')),
            read_noise_e=_get_float_or_none(camera_data.get('read_noise_e')),
            quantum_efficiency=_get_float_or_none(camera_data.get('quantum_efficiency')),
            notes=camera_data.get('notes', ''),
            created_at=datetime.now(UTC).isoformat(),
            updated_at=datetime.now(UTC).isoformat(),
            is_shared=bool(camera_data.get('is_shared', False)),
            is_disabled=bool(camera_data.get('is_disabled', False)),
        )

        data = load_user_cameras(user_id)
        record = _clean_record('cameras', asdict(camera))
        data['items'].append(record)

        if save_user_cameras(user_id, data):
            return record
        return None

    except Exception as e:
        logger.error(f"Error creating camera: {e}")
        return None


def get_camera(user_id: str, camera_id: str) -> dict[str, Any] | None:
    """Get a specific camera profile"""
    data = load_user_cameras(user_id)
    for item in data['items']:
        if item['id'] == camera_id:
            return item
    return None


def update_camera(user_id: str, camera_id: str, camera_data: dict[str, Any]) -> dict[str, Any] | None:
    """Update a camera profile"""
    try:
        data = load_user_cameras(user_id)

        for i, item in enumerate(data['items']):
            if item['id'] == camera_id:
                camera = Camera(
                    id=camera_id,
                    name=camera_data['name'],
                    manufacturer=camera_data['manufacturer'],
                    sensor_width_mm=float(camera_data['sensor_width_mm']),
                    sensor_height_mm=float(camera_data['sensor_height_mm']),
                    resolution_width_px=int(camera_data['resolution_width_px']),
                    resolution_height_px=int(camera_data['resolution_height_px']),
                    pixel_size_um=float(camera_data['pixel_size_um']),
                    sensor_type=camera_data['sensor_type'],
                    weight_kg=_get_float_or_none(camera_data.get('weight_kg'), _stored_float(item, 'weight_kg', 0.0)),
                    sensor_diagonal_mm=0.0,
                    cooling_supported=camera_data.get('cooling_supported', False),
                    min_temperature_c=_get_float_or_none(camera_data.get('min_temperature_c')),
                    read_noise_e=_get_float_or_none(camera_data.get('read_noise_e')),
                    quantum_efficiency=_get_float_or_none(camera_data.get('quantum_efficiency')),
                    notes=camera_data.get('notes', ''),
                    created_at=item.get('created_at', datetime.now(UTC).isoformat()),
                    updated_at=datetime.now(UTC).isoformat(),
                    is_shared=bool(camera_data.get('is_shared', item.get('is_shared', False))),
                    is_disabled=bool(camera_data.get('is_disabled', item.get('is_disabled', False))),
                )

                record = _clean_record('cameras', asdict(camera))
                data['items'][i] = record

                if save_user_cameras(user_id, data):
                    return record
                return None

        return None

    except Exception as e:
        logger.error(f"Error updating camera: {e}")
        return None


def delete_camera(user_id: str, camera_id: str) -> tuple[bool, EquipmentUse | None]:
    """Delete a camera profile, used by a combination to image or to guide (see _delete_equipment)."""
    return _delete_equipment(user_id, 'cameras', camera_id, load_user_cameras, save_user_cameras)


# ============================================================
# CRUD Operations - Mounts
# ============================================================


def load_user_mounts(user_id: str) -> dict[str, Any]:
    """Load user's mount profiles"""
    data = _load_equipment_document(user_id, 'mounts')
    if data is None:
        return {'user_id': user_id, 'created_at': datetime.now(UTC).isoformat(), 'items': []}
    return data


def save_user_mounts(user_id: str, data: dict[str, Any]) -> bool:
    """Save user's mount profiles with safety checks"""
    data['updated_at'] = datetime.now(UTC).isoformat()
    return safe_save_equipment(user_id, 'mounts', data)


def create_mount(user_id: str, mount_data: dict[str, Any]) -> dict[str, Any] | None:
    """Create a new mount profile"""
    try:
        mount = Mount(
            id=str(uuid.uuid4()),
            name=mount_data['name'],
            manufacturer=mount_data.get('manufacturer', ''),
            mount_type=mount_data['mount_type'],
            payload_capacity_kg=float(mount_data['payload_capacity_kg']),
            recommended_payload_kg=0.0,  # Will be calculated
            tracking_accuracy_arcsec=(
                float(mount_data['tracking_accuracy_arcsec']) if mount_data.get('tracking_accuracy_arcsec') else None
            ),
            guiding_supported=mount_data.get('guiding_supported', False),
            meridian_flip_required=_parse_optional_bool(mount_data.get('meridian_flip_required')),
            meridian_flip_delay_min=_get_float_or_none(mount_data.get('meridian_flip_delay_min'), 0.0),
            meridian_flip_duration_min=_get_float_or_none(mount_data.get('meridian_flip_duration_min'), 5.0),
            notes=mount_data.get('notes', ''),
            created_at=datetime.now(UTC).isoformat(),
            updated_at=datetime.now(UTC).isoformat(),
            is_shared=bool(mount_data.get('is_shared', False)),
            is_disabled=bool(mount_data.get('is_disabled', False)),
        )

        data = load_user_mounts(user_id)
        record = _clean_record('mounts', asdict(mount))
        data['items'].append(record)

        if save_user_mounts(user_id, data):
            return record
        return None

    except Exception as e:
        logger.error(f"Error creating mount: {e}")
        return None


def get_mount(user_id: str, mount_id: str) -> dict[str, Any] | None:
    """Get a specific mount profile.

    The v1.4 meridian-flip fields are backfilled for pre-v1.4 mount files so every
    caller (meridian-flip estimator, equipment UI) sees the resolved values.
    """
    data = load_user_mounts(user_id)
    for item in data['items']:
        if item['id'] == mount_id:
            return normalize_mount_flip_fields(item)
    return None


def update_mount(user_id: str, mount_id: str, mount_data: dict[str, Any]) -> dict[str, Any] | None:
    """Update a mount profile"""
    try:
        data = load_user_mounts(user_id)

        for i, item in enumerate(data['items']):
            if item['id'] == mount_id:
                mount = Mount(
                    id=mount_id,
                    name=mount_data['name'],
                    manufacturer=mount_data.get('manufacturer', ''),
                    mount_type=mount_data['mount_type'],
                    payload_capacity_kg=float(mount_data['payload_capacity_kg']),
                    recommended_payload_kg=0.0,
                    tracking_accuracy_arcsec=(
                        float(mount_data['tracking_accuracy_arcsec'])
                        if mount_data.get('tracking_accuracy_arcsec')
                        else None
                    ),
                    guiding_supported=mount_data.get('guiding_supported', False),
                    meridian_flip_required=_parse_optional_bool(
                        mount_data['meridian_flip_required']
                        if 'meridian_flip_required' in mount_data
                        else item.get('meridian_flip_required')
                    ),
                    meridian_flip_delay_min=_get_float_or_none(
                        mount_data.get('meridian_flip_delay_min'), _stored_float(item, 'meridian_flip_delay_min', 0.0)
                    ),
                    meridian_flip_duration_min=_get_float_or_none(
                        mount_data.get('meridian_flip_duration_min'),
                        _stored_float(item, 'meridian_flip_duration_min', 5.0),
                    ),
                    is_shared=bool(mount_data.get('is_shared', item.get('is_shared', False))),
                    is_disabled=bool(mount_data.get('is_disabled', item.get('is_disabled', False))),
                    notes=mount_data.get('notes', ''),
                    created_at=item.get('created_at', datetime.now(UTC).isoformat()),
                    updated_at=datetime.now(UTC).isoformat(),
                )

                record = _clean_record('mounts', asdict(mount))
                data['items'][i] = record

                if save_user_mounts(user_id, data):
                    return record
                return None

        return None

    except Exception as e:
        logger.error(f"Error updating mount: {e}")
        return None


def delete_mount(user_id: str, mount_id: str) -> tuple[bool, EquipmentUse | None]:
    """Delete a mount profile (see _delete_equipment)."""
    return _delete_equipment(user_id, 'mounts', mount_id, load_user_mounts, save_user_mounts)


# ============================================================
# CRUD Operations - Filters
# ============================================================


# An AstroBin filter id is the number in its equipment page URL
# (".../equipment/explorer/filter/1234/..."); the whole URL may be pasted.
_ASTROBIN_FILTER_URL = re.compile(r'/filter/(\d{1,12})(?:/|$|\?)')
_ASTROBIN_ID = re.compile(r'\d{1,12}')


def clean_astrobin_id(value: Any) -> str:
    """An AstroBin filter id from a bare number or a pasted equipment URL; '' when neither."""
    text = str(value or '').strip()
    if _ASTROBIN_ID.fullmatch(text):
        return text
    match = _ASTROBIN_FILTER_URL.search(text)
    return match.group(1) if match else ''


def load_user_filters(user_id: str) -> dict[str, Any]:
    """Load user's filter profiles"""
    data = _load_equipment_document(user_id, 'filters')
    if data is None:
        return {'user_id': user_id, 'created_at': datetime.now(UTC).isoformat(), 'items': []}
    return data


def save_user_filters(user_id: str, data: dict[str, Any]) -> bool:
    """Save user's filter profiles with safety checks"""
    data['updated_at'] = datetime.now(UTC).isoformat()
    return safe_save_equipment(user_id, 'filters', data)


def create_filter(user_id: str, filter_data: dict[str, Any]) -> dict[str, Any] | None:
    """Create a new filter profile"""
    try:
        filter_obj = Filter(
            id=str(uuid.uuid4()),
            name=filter_data['name'],
            manufacturer=filter_data.get('manufacturer', ''),
            filter_type=filter_data['filter_type'],
            central_wavelength_nm=(
                float(filter_data['central_wavelength_nm']) if filter_data.get('central_wavelength_nm') else None
            ),
            bandwidth_nm=float(filter_data['bandwidth_nm']) if filter_data.get('bandwidth_nm') else None,
            transmission_curve=filter_data.get('transmission_curve'),
            intended_use=filter_data.get('intended_use', ''),
            notes=filter_data.get('notes', ''),
            astrobin_id=clean_astrobin_id(filter_data.get('astrobin_id')),
            created_at=datetime.now(UTC).isoformat(),
            updated_at=datetime.now(UTC).isoformat(),
            is_shared=bool(filter_data.get('is_shared', False)),
            is_disabled=bool(filter_data.get('is_disabled', False)),
        )

        data = load_user_filters(user_id)
        record = _clean_record('filters', asdict(filter_obj))
        data['items'].append(record)

        if save_user_filters(user_id, data):
            return record
        return None

    except Exception as e:
        logger.error(f"Error creating filter: {e}")
        return None


def get_filter(user_id: str, filter_id: str) -> dict[str, Any] | None:
    """Get a specific filter profile"""
    data = load_user_filters(user_id)
    for item in data['items']:
        if item['id'] == filter_id:
            return item
    return None


def update_filter(user_id: str, filter_id: str, filter_data: dict[str, Any]) -> dict[str, Any] | None:
    """Update a filter profile"""
    try:
        data = load_user_filters(user_id)

        for i, item in enumerate(data['items']):
            if item['id'] == filter_id:
                filter_obj = Filter(
                    id=filter_id,
                    name=filter_data['name'],
                    manufacturer=filter_data.get('manufacturer', ''),
                    filter_type=filter_data['filter_type'],
                    central_wavelength_nm=(
                        float(filter_data['central_wavelength_nm'])
                        if filter_data.get('central_wavelength_nm')
                        else None
                    ),
                    bandwidth_nm=float(filter_data['bandwidth_nm']) if filter_data.get('bandwidth_nm') else None,
                    transmission_curve=filter_data.get('transmission_curve'),
                    intended_use=filter_data.get('intended_use', ''),
                    notes=filter_data.get('notes', ''),
                    astrobin_id=clean_astrobin_id(filter_data.get('astrobin_id')),
                    created_at=item.get('created_at', datetime.now(UTC).isoformat()),
                    updated_at=datetime.now(UTC).isoformat(),
                    is_shared=bool(filter_data.get('is_shared', item.get('is_shared', False))),
                    is_disabled=bool(filter_data.get('is_disabled', item.get('is_disabled', False))),
                )

                record = _clean_record('filters', asdict(filter_obj))
                data['items'][i] = record

                if save_user_filters(user_id, data):
                    return record
                return None

        return None

    except Exception as e:
        logger.error(f"Error updating filter: {e}")
        return None


def delete_filter(user_id: str, filter_id: str) -> tuple[bool, EquipmentUse | None]:
    """Delete a filter profile (see _delete_equipment)."""
    return _delete_equipment(user_id, 'filters', filter_id, load_user_filters, save_user_filters)


# ============================================================
# CRUD Operations - Accessories
# ============================================================


def load_user_accessories(user_id: str) -> dict[str, Any]:
    """Load user's accessory profiles"""
    data = _load_equipment_document(user_id, 'accessories')
    if data is None:
        return {
            'items': [],
            'created_at': datetime.now(UTC).isoformat(),
            'updated_at': datetime.now(UTC).isoformat(),
        }
    return data


def save_user_accessories(user_id: str, data: dict[str, Any]) -> bool:
    """Save user's accessory profiles"""
    return safe_save_equipment(user_id, 'accessories', data)


def create_accessory(user_id: str, accessory_data: dict[str, Any]) -> dict[str, Any] | None:
    """Create a new accessory profile"""
    try:
        accessory = Accessory(
            id=str(uuid.uuid4()),
            name=accessory_data['name'],
            manufacturer=accessory_data.get('manufacturer', ''),
            accessory_type=accessory_data.get('accessory_type', ''),
            weight_kg=_get_float_or_none(accessory_data.get('weight_kg'), 0.0),
            notes=accessory_data.get('notes', ''),
            created_at=datetime.now(UTC).isoformat(),
            updated_at=datetime.now(UTC).isoformat(),
            is_shared=bool(accessory_data.get('is_shared', False)),
            is_disabled=bool(accessory_data.get('is_disabled', False)),
        )

        data = load_user_accessories(user_id)
        record = _clean_record('accessories', asdict(accessory))
        data['items'].append(record)

        if save_user_accessories(user_id, data):
            return record
        return None
    except Exception as e:
        logger.error(f"Error creating accessory: {e}")
        return None


def get_accessory(user_id: str, accessory_id: str) -> dict[str, Any] | None:
    """Get a specific accessory profile"""
    data = load_user_accessories(user_id)
    for item in data['items']:
        if item['id'] == accessory_id:
            return item
    return None


def update_accessory(user_id: str, accessory_id: str, accessory_data: dict[str, Any]) -> dict[str, Any] | None:
    """Update an accessory profile"""
    try:
        data = load_user_accessories(user_id)

        for i, item in enumerate(data['items']):
            if item['id'] == accessory_id:
                accessory = Accessory(
                    id=accessory_id,
                    name=accessory_data['name'],
                    manufacturer=accessory_data.get('manufacturer', item.get('manufacturer', '')),
                    accessory_type=accessory_data.get('accessory_type', item.get('accessory_type', '')),
                    weight_kg=_get_float_or_none(
                        accessory_data.get('weight_kg'), _stored_float(item, 'weight_kg', 0.0)
                    ),
                    notes=accessory_data.get('notes', ''),
                    created_at=item.get('created_at', datetime.now(UTC).isoformat()),
                    updated_at=datetime.now(UTC).isoformat(),
                    is_shared=bool(accessory_data.get('is_shared', item.get('is_shared', False))),
                    is_disabled=bool(accessory_data.get('is_disabled', item.get('is_disabled', False))),
                )

                record = _clean_record('accessories', asdict(accessory))
                data['items'][i] = record

                if save_user_accessories(user_id, data):
                    return record
                return None

        return None
    except Exception as e:
        logger.error(f"Error updating accessory: {e}")
        return None


def delete_accessory(user_id: str, accessory_id: str) -> tuple[bool, EquipmentUse | None]:
    """Delete an accessory profile (see _delete_equipment)."""
    return _delete_equipment(user_id, 'accessories', accessory_id, load_user_accessories, save_user_accessories)


# ============================================================
# Field of View Calculator
# ============================================================


def angular_field_deg(sensor_mm: float, focal_length_mm: float) -> float:
    """Angle a flat sensor of *sensor_mm* covers behind *focal_length_mm*, in degrees.

    Exact for any lens that keeps straight lines straight. The usual "57.3 x sensor / focal"
    is the same for a telescope, but 17 % too wide for a 24 mm lens on a full-frame sensor.
    """
    return math.degrees(2.0 * math.atan(sensor_mm / (2.0 * focal_length_mm)))


def calculate_fov(
    telescope_focal_length_mm: float,
    camera_sensor_width_mm: float,
    camera_sensor_height_mm: float,
    camera_pixel_size_um: float,
    seeing_arcsec: float = 2.0,
) -> FOVCalculation:
    """
    Calculate Field of View and image scale

    Args:
        telescope_focal_length_mm: Effective focal length in mm
        camera_sensor_width_mm: Sensor width in mm
        camera_sensor_height_mm: Sensor height in mm
        camera_pixel_size_um: Pixel size in micrometers
        seeing_arcsec: Seeing conditions in arcseconds (default 2.0)

    Returns:
        FOVCalculation object with all calculated values
    """
    horizontal_fov_deg = round(angular_field_deg(camera_sensor_width_mm, telescope_focal_length_mm), 4)
    vertical_fov_deg = round(angular_field_deg(camera_sensor_height_mm, telescope_focal_length_mm), 4)

    # Diagonal FOV
    sensor_diagonal_mm = math.sqrt(camera_sensor_width_mm**2 + camera_sensor_height_mm**2)
    diagonal_fov_deg = round(angular_field_deg(sensor_diagonal_mm, telescope_focal_length_mm), 4)

    # Image scale (arcsec/pixel) = 206.265 × pixel size (µm) / focal length (mm)
    # Note: pixel size stays in micrometers, NOT converted to mm
    image_scale_arcsec_per_px = round(206.265 * camera_pixel_size_um / telescope_focal_length_mm, 4)

    # Sampling classification
    # Optimal: 2-3 pixels per FWHM
    # Nyquist: 2 pixels per FWHM
    optimal_min = seeing_arcsec / 3.0
    optimal_max = seeing_arcsec / 2.0

    if image_scale_arcsec_per_px < optimal_min:
        sampling_classification = SamplingClassification.OVERSAMPLED.value
    elif image_scale_arcsec_per_px > optimal_max:
        sampling_classification = SamplingClassification.UNDERSAMPLED.value
    else:
        sampling_classification = SamplingClassification.OPTIMAL.value

    return FOVCalculation(
        horizontal_fov_deg=horizontal_fov_deg,
        vertical_fov_deg=vertical_fov_deg,
        diagonal_fov_deg=diagonal_fov_deg,
        image_scale_arcsec_per_px=image_scale_arcsec_per_px,
        sampling_classification=sampling_classification,
    )


# ============================================================
# CRUD Operations - Equipment Combinations
# ============================================================


def load_user_combinations(user_id: str) -> dict[str, Any]:
    """Load user's equipment combinations"""
    data = _load_equipment_document(user_id, 'combinations')
    if data is None:
        return {'user_id': user_id, 'created_at': datetime.now(UTC).isoformat(), 'items': []}
    return data


def save_user_combinations(user_id: str, data: dict[str, Any]) -> bool:
    """Save user's equipment combinations with safety checks"""
    data['updated_at'] = datetime.now(UTC).isoformat()
    return safe_save_equipment(user_id, 'combinations', data)


def create_combination(user_id: str, combination_data: dict[str, Any]) -> dict[str, Any] | None:
    """Create a new equipment combination.

    Raises UnavailableEquipmentError when a component is neither the user's own nor shared with them.
    """
    _check_components(user_id, combination_data)
    try:
        # Validate: at minimum telescope or camera must be selected
        if not combination_data.get('telescope_id') and not combination_data.get('camera_id'):
            logger.error("At minimum a telescope or camera must be selected")
            return None

        # lens_focal_length_mm/lens_focal_ratio only make sense for a camera-only combination
        # (a lens mounted directly on the camera) - cleared whenever a telescope is selected so
        # a combination can't end up with both a telescope and stale lens optics on record.
        has_telescope = bool(combination_data.get('telescope_id'))
        combination = EquipmentCombination(
            id=str(uuid.uuid4()),
            name=combination_data['name'],
            telescope_id=combination_data.get('telescope_id'),
            camera_id=combination_data.get('camera_id'),
            mount_id=combination_data.get('mount_id'),
            filter_ids=combination_data.get('filter_ids', []),
            accessory_ids=combination_data.get('accessory_ids', []),
            notes=combination_data.get('notes', ''),
            created_at=datetime.now(UTC).isoformat(),
            updated_at=datetime.now(UTC).isoformat(),
            is_disabled=bool(combination_data.get('is_disabled', False)),
            guide_camera_id=combination_data.get('guide_camera_id') or None,
            lens_focal_length_mm=(
                None if has_telescope else _get_float_or_none(combination_data.get('lens_focal_length_mm'))
            ),
            lens_focal_ratio=None if has_telescope else _get_float_or_none(combination_data.get('lens_focal_ratio')),
        )

        data = load_user_combinations(user_id)
        record = _clean_record('combinations', asdict(combination))
        data['items'].append(record)

        if save_user_combinations(user_id, data):
            return record
        return None

    except Exception as e:
        logger.error(f"Error creating combination: {e}")
        return None


def get_combination(user_id: str, combination_id: str) -> dict[str, Any] | None:
    """Get a specific equipment combination"""
    data = load_user_combinations(user_id)
    for item in data['items']:
        if item['id'] == combination_id:
            return item
    return None


def find_accessible_combination(user_id: str, combination_id: str | None) -> dict[str, Any] | None:
    """The combination a user may use: their own, else one shared with them, else None."""
    if not combination_id:
        return None
    return get_combination(user_id, combination_id) or next(
        (combination for combination in load_all_shared_combinations(user_id) if combination['id'] == combination_id),
        None,
    )


def update_combination(user_id: str, combination_id: str, combination_data: dict[str, Any]) -> dict[str, Any] | None:
    """Update an equipment combination.

    Raises UnavailableEquipmentError when a component it did not have yet is neither the user's own
    nor shared with them.
    """
    stored = get_combination(user_id, combination_id)
    if stored is None:
        return None
    _check_components(user_id, combination_data, stored)
    try:
        data = load_user_combinations(user_id)

        for i, item in enumerate(data['items']):
            if item['id'] == combination_id:
                # Validate: at minimum telescope or camera must be selected
                if not combination_data.get('telescope_id') and not combination_data.get('camera_id'):
                    logger.error("At minimum a telescope or camera must be selected")
                    return None

                # See create_combination: lens fields are camera-only optics and are cleared
                # whenever a telescope is selected, even if the submitted payload still carries
                # stale values from before a telescope was added.
                has_telescope = bool(combination_data.get('telescope_id'))
                combination = EquipmentCombination(
                    id=combination_id,
                    name=combination_data['name'],
                    telescope_id=combination_data.get('telescope_id'),
                    camera_id=combination_data.get('camera_id'),
                    mount_id=combination_data.get('mount_id'),
                    filter_ids=combination_data.get('filter_ids', []),
                    accessory_ids=combination_data.get('accessory_ids', []),
                    notes=combination_data.get('notes', ''),
                    created_at=item.get('created_at', datetime.now(UTC).isoformat()),
                    updated_at=datetime.now(UTC).isoformat(),
                    is_disabled=bool(combination_data.get('is_disabled', item.get('is_disabled', False))),
                    guide_camera_id=combination_data.get('guide_camera_id') or None,
                    lens_focal_length_mm=(
                        None if has_telescope else _get_float_or_none(combination_data.get('lens_focal_length_mm'))
                    ),
                    lens_focal_ratio=(
                        None if has_telescope else _get_float_or_none(combination_data.get('lens_focal_ratio'))
                    ),
                )

                record = _clean_record('combinations', asdict(combination))
                data['items'][i] = record

                if save_user_combinations(user_id, data):
                    return record
                return None

        return None

    except Exception as e:
        logger.error(f"Error updating combination: {e}")
        return None


def delete_combination(user_id: str, combination_id: str) -> tuple[bool, str | None]:
    """Delete an equipment combination of the user.

    Raises EquipmentNotFoundError for a combination that is not theirs. Refuses deletion while an
    Astrodex picture still references it ('in_use_by_picture'), a Plan My Night plan is pinned to
    it ('in_use_by_plan'), or an Observation Log session references it ('in_use_by_session'). What
    the other members recorded with it counts while it is shared with them.
    """
    from observation.astrodex import count_pictures_for_combination
    from observation.observation_sessions import count_sessions_for_combination
    from observation.plan_my_night import count_plans_for_combination

    try:
        data = load_user_combinations(user_id)
        combination = next((item for item in data['items'] if item['id'] == combination_id), None)
        if combination is None:
            raise EquipmentNotFoundError('combinations: not found')
        # None: the records of every member
        only_user = None if compute_combination_share_status(combination, user_id)['is_shared'] else user_id
        if count_pictures_for_combination(combination_id, only_user) > 0:
            return False, 'in_use_by_picture'
        if count_plans_for_combination(combination_id, only_user) > 0:
            return False, 'in_use_by_plan'
        if count_sessions_for_combination(combination_id, only_user) > 0:
            return False, 'in_use_by_session'
        data['items'] = [item for item in data['items'] if item['id'] != combination_id]
        return save_user_combinations(user_id, data), None
    except EquipmentNotFoundError:
        raise
    except Exception as e:
        logger.error(f"Error deleting combination: {e}")
        return False, None


# ============================================================
# Equipment Combination Analysis
# ============================================================


def analyze_combination(user_id: str, combination_id: str) -> CombinationAnalysis | None:
    """Analyze an equipment combination for imaging suitability"""
    try:
        combination = get_combination(user_id, combination_id)
        if not combination:
            return None

        telescope_id_value = combination.get('telescope_id')
        camera_id_value = combination.get('camera_id')
        mount_id_value = combination.get('mount_id')

        telescope_id: str | None = telescope_id_value if isinstance(telescope_id_value, str) else None
        camera_id: str | None = camera_id_value if isinstance(camera_id_value, str) else None
        mount_id: str | None = mount_id_value if isinstance(mount_id_value, str) else None

        telescope = get_telescope(user_id, telescope_id) if telescope_id else None
        camera = get_camera(user_id, camera_id) if camera_id else None
        mount = get_mount(user_id, mount_id) if mount_id else None

        filter_items: list[dict[str, Any]] = []
        for filter_id in combination.get('filter_ids', []) or []:
            filter_obj = get_filter(user_id, filter_id)
            if filter_obj:
                filter_items.append(filter_obj)

        accessory_items: list[dict[str, Any]] = []
        for accessory_id in combination.get('accessory_ids', []) or []:
            accessory_obj = get_accessory(user_id, accessory_id)
            if accessory_obj:
                accessory_items.append(accessory_obj)

        fov_result = None
        suitability: list[str] = []
        recommendations: list[str] = []

        if telescope and camera:
            focal_length = telescope.get('effective_focal_length') or telescope.get('focal_length_mm')
            if (
                focal_length
                and camera.get('sensor_width_mm')
                and camera.get('sensor_height_mm')
                and camera.get('pixel_size_um')
            ):
                fov_result = calculate_fov(
                    telescope_focal_length_mm=float(focal_length),
                    camera_sensor_width_mm=float(camera['sensor_width_mm']),
                    camera_sensor_height_mm=float(camera['sensor_height_mm']),
                    camera_pixel_size_um=float(camera['pixel_size_um']),
                )
                fov_result.telescope_name = telescope.get('name', '')
                fov_result.camera_name = camera.get('name', '')

                if fov_result.sampling_classification == SamplingClassification.OPTIMAL.value:
                    suitability.append("Balanced setup for typical seeing conditions")
                elif fov_result.sampling_classification == SamplingClassification.UNDERSAMPLED.value:
                    suitability.append("Better suited for wide-field targets")
                    recommendations.append("Use a longer focal length or smaller pixel camera for finer details")
                else:
                    suitability.append("Better suited for high-resolution imaging")
                    recommendations.append("Use binning or shorter focal length for easier guiding")

                if fov_result.diagonal_fov_deg >= 2.0:
                    suitability.append("Well suited for large nebulae and wide fields")
                elif fov_result.diagonal_fov_deg <= 0.5:
                    suitability.append("Well suited for compact targets like galaxies and planetary nebulae")
            else:
                recommendations.append("Complete telescope and camera specifications to compute FOV")
        else:
            recommendations.append("Select both a telescope and a camera for full optical analysis")

        if mount and telescope:
            camera_weight = float(camera.get('weight_kg', 0.0) or 0.0) if camera else 0.0
            total_payload = float(telescope.get('weight_kg', 0.0) or 0.0) + camera_weight
            recommended_payload = float(mount.get('recommended_payload_kg', 0.0) or 0.0)
            if total_payload > 0 and recommended_payload > 0:
                if total_payload <= recommended_payload:
                    suitability.append("Payload is within recommended mount limits")
                else:
                    recommendations.append("Payload may be too high for optimal tracking performance")

        if not suitability:
            suitability.append("Basic equipment combination is valid")
        if not recommendations:
            recommendations.append("No critical issues detected")

        return CombinationAnalysis(
            combination_id=combination_id,
            telescope=telescope,
            camera=camera,
            mount=mount,
            filters=filter_items,
            accessories=accessory_items,
            fov_calculation=fov_result,
            suitability=suitability,
            recommendations=recommendations,
        )
    except Exception as e:
        logger.error(f"Error analyzing combination: {e}")
        return None


# ============================================================
# Utility Functions
# ============================================================


def get_all_equipment_summary(user_id: str) -> dict[str, Any]:
    """Get a summary of all user equipment"""
    return {
        'telescopes_count': len(load_user_telescopes(user_id).get('items', [])),
        'cameras_count': len(load_user_cameras(user_id).get('items', [])),
        'mounts_count': len(load_user_mounts(user_id).get('items', [])),
        'filters_count': len(load_user_filters(user_id).get('items', [])),
        'combinations_count': len(load_user_combinations(user_id).get('items', [])),
    }
