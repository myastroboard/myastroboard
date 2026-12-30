"""Multi-night imaging projects (v1.10): storage, linking, progress and season outlook.

A project is a **commitment**: one target, one combination, an integration goal and,
optionally, one goal per filter ("20 h: 8 h H-alpha, 6 h OIII, 6 h SII"). It is not a
wishlist item (an intent): a project can be born from one, then both live apart.

Design rules
------------
1. **Progress is never stored.** It is recomputed on every read from the Observation Log
   entries carrying the project's id (``project_id``), like the wishlist's "captured"
   flag: editing an entry or deleting a session is reflected at once.
2. **An entry is linked once, then the link is the user's.** When an entry is added
   without an explicit ``project_id``, :func:`match_project` picks the newest active
   project on the same target (a project still in preparation when none is active); the
   user can change or remove the link afterwards. Changing equipment never breaks it.
3. **The target identity is frozen at creation**, resolved like a wishlist item, so the
   visibility pass is a numeric loop and a moving target never gets a stale position.

Storage mirrors the wishlist: one document per user in the database (``user_documents``,
kind ``imaging_projects``), split into ``imaging_projects`` and
``imaging_project_filter_goals`` (``db/collections.py``), validated before every write.
Projects are private to their owner.

This module never imports the Observation Log: the blueprint loads the entries and hands
them over, the same split the wishlist uses for its "captured" state.
"""

import uuid
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

from db import documents
from observation import target_coordinates, visibility_calendar
from observation.record_fields import MAX_INTEGRATION_MINUTES, clean_aliases
from observation.session_analytics import entry_integration_minutes
from observation.wishlist import is_moving_target, target_keys
from utils import moon_filter_advice
from utils.constants import MAX_IMAGING_PROJECTS
from utils.json_values import finite_number
from utils.logging_config import get_logger

logger = get_logger(__name__)

# user_documents kind of the per-user projects
PROJECTS_KIND = 'imaging_projects'

STATUS_PLANNING = 'planning'
STATUS_ACTIVE = 'active'
STATUS_PAUSED = 'paused'
STATUS_DONE = 'done'
STATUS_ABANDONED = 'abandoned'
STATUSES = (STATUS_PLANNING, STATUS_ACTIVE, STATUS_PAUSED, STATUS_DONE, STATUS_ABANDONED)
DEFAULT_STATUS = STATUS_ACTIVE
# Statuses a new Observation Log entry may be linked to automatically, by preference
LINKABLE_STATUSES = (STATUS_ACTIVE, STATUS_PLANNING)

# Fields a PATCH may change. The target identity, the ids and the dates are set at creation.
UPDATABLE_FIELDS = ('status', 'combination_id', 'combination_name', 'goal_minutes', 'filter_goals', 'notes')

MAX_FILTER_GOALS = 10
FILTER_NAME_MAX_LENGTH = 64
# 2000 hours: far beyond any real project, small enough to reject a typo in seconds
GOAL_MAX_MINUTES = 120_000.0
_MAX_NOTES_LENGTH = 2000

# The season outlook samples one night a week over this many weeks
OUTLOOK_WEEKS = 26
# A night counts as "visible" for a project with at least this many observable dark hours
MIN_USEFUL_HOURS = 1.0

# Filter names that identify a line or broadband filter when it is not one of the user's
# equipment filters (a goal typed by hand, a FITS FILTER header): normalized name -> type
_FILTER_NAME_TYPES = {
    'ha': 'h-alpha',
    'h-alpha': 'h-alpha',
    'halpha': 'h-alpha',
    'h alpha': 'h-alpha',
    'oiii': 'oiii',
    'o3': 'oiii',
    'sii': 'sii',
    's2': 'sii',
    'l': 'luminance',
    'lum': 'luminance',
    'luminance': 'luminance',
    'r': 'rgb',
    'g': 'rgb',
    'b': 'rgb',
    'red': 'rgb',
    'green': 'rgb',
    'blue': 'rgb',
}
# Under a Moon, the line filter that copes best comes first: moonlight is scattered
# sunlight, strongest in the blue, so OIII suffers most (same order as the moon advice)
_LINE_ORDER = {'h-alpha': 0, 'sii': 1, 'narrowband': 2, 'dual-band': 3, 'oiii': 4}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _clean_text(value: Any, max_length: int = _MAX_NOTES_LENGTH) -> str:
    return str(value or '').strip()[:max_length]


def _optional_text(value: Any, max_length: int = 200) -> str | None:
    cleaned = _clean_text(value, max_length)
    return cleaned or None


def _coerce_minutes(value: Any) -> float | None:
    """A goal in minutes, or None when absent or out of range."""
    if value is None or isinstance(value, bool) or value == '':
        return None
    try:
        minutes = float(value)
    except TypeError, ValueError, OverflowError:
        return None
    if minutes != minutes or minutes <= 0 or minutes > GOAL_MAX_MINUTES:  # NaN, zero, negative, typo
        return None
    return round(minutes, 1)


def normalize_filter_name(value: Any) -> str:
    """The key a filter is matched on: its name, trimmed and case-folded."""
    return ' '.join(str(value or '').split()).casefold()


def coerce_filter_goals(value: Any) -> list[dict[str, Any]]:
    """Clean a client list of filter goals: named, positive, one row per filter name."""
    if not isinstance(value, list):
        return []
    goals: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in value:
        if not isinstance(row, dict):
            continue
        name = _clean_text(row.get('filter'), FILTER_NAME_MAX_LENGTH)
        key = normalize_filter_name(name)
        minutes = _coerce_minutes(row.get('goal_minutes'))
        if not key or key in seen or minutes is None:
            continue
        seen.add(key)
        goals.append(
            {
                'filter': name,
                'filter_id': _optional_text(row.get('filter_id'), 64),
                'goal_minutes': minutes,
            }
        )
        if len(goals) >= MAX_FILTER_GOALS:
            break
    return goals


def coerce_framing(value: Any) -> dict[str, Any] | None:
    """A saved framing (absolute centre and sensor rotation), or None when unusable."""
    if not isinstance(value, dict):
        return None
    ra_deg = _as_float(value.get('ra_deg'))
    dec_deg = _as_float(value.get('dec_deg'))
    rotation_deg = _as_float(value.get('rotation_deg') or 0)
    if ra_deg is None or dec_deg is None or rotation_deg is None:
        return None
    if not (0.0 <= ra_deg < 360.0 and -90.0 <= dec_deg <= 90.0 and 0.0 <= rotation_deg < 180.0):
        return None
    return {
        'ra_deg': round(ra_deg, 5),
        'dec_deg': round(dec_deg, 5),
        'rotation_deg': round(rotation_deg, 1),
        'combination_id': _optional_text(value.get('combination_id'), 64),
        'saved_at': _now_iso(),
    }


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


def _default_payload(user_id: str, username: str | None = None) -> dict[str, Any]:
    now = _now_iso()
    return {'user_id': user_id, 'username': username or 'unknown', 'projects': [], 'created_at': now, 'updated_at': now}


def load_user_projects(user_id: str, username: str | None = None) -> dict[str, Any]:
    """Load a user's projects. Never raises: a malformed stored value yields an empty payload."""
    try:
        data = documents.get_document(user_id, PROJECTS_KIND)
    except Exception as error:
        logger.error(f'Error loading imaging projects for user {user_id}: {error}')
        return _default_payload(user_id, username)

    if not isinstance(data, dict):
        if data is not None:
            logger.error(f'Stored imaging projects of user {user_id} are malformed; starting from empty')
        return _default_payload(user_id, username)

    data.setdefault('user_id', user_id)
    data.setdefault('username', username or 'unknown')
    data.setdefault('created_at', _now_iso())
    data.setdefault('updated_at', _now_iso())
    projects = data.get('projects')
    data['projects'] = (
        [project for project in projects if isinstance(project, dict)] if isinstance(projects, list) else []
    )
    for project in data['projects']:
        if 'catalogue_aliases' in project:
            project['catalogue_aliases'] = clean_aliases(project['catalogue_aliases'])
    return data


def validate_projects_data(data: Any) -> tuple[bool, str]:
    """Validate a well-formed projects payload before it is stored."""
    if not isinstance(data, dict):
        return False, 'JSON root is not a dictionary'
    if not isinstance(data.get('projects'), list):
        return False, "Missing or invalid 'projects' field"
    seen: set[str] = set()
    for index, project in enumerate(data['projects']):
        if not isinstance(project, dict):
            return False, f'Project {index} must be an object'
        project_id = project.get('id')
        if not project_id or project_id in seen:
            return False, f'Project {index} has a missing or duplicate id'
        seen.add(project_id)
        if not project.get('name'):
            return False, f"Project {index} missing 'name' field"
        if project.get('status') not in STATUSES:
            return False, f'Project {index} has an invalid status'
        if _coerce_minutes(project.get('goal_minutes')) is None:
            return False, f'Project {index} has an invalid goal'
    return True, ''


def save_user_projects(user_id: str, data: dict[str, Any], username: str | None = None) -> bool:
    """Validate and store a user's projects (one transaction, nothing half-written)."""
    try:
        data['user_id'] = user_id
        data['updated_at'] = _now_iso()
        if username:
            data['username'] = username
        data.setdefault('username', username or 'unknown')
        data.setdefault('created_at', _now_iso())
        is_valid, error_message = validate_projects_data(data)
        if not is_valid:
            raise ValueError(f'JSON validation failed: {error_message}')
        documents.put_document(user_id, PROJECTS_KIND, data)
        return True
    except Exception as error:
        logger.error(f'Error saving imaging projects for user {user_id}: {error}')
        return False


def get_project(user_id: str, project_id: str) -> dict[str, Any] | None:
    """One project of the user, or None."""
    for project in load_user_projects(user_id)['projects']:
        if project.get('id') == project_id:
            return project
    return None


# ---------------------------------------------------------------------------
# Create, update, delete
# ---------------------------------------------------------------------------


class ProjectError(ValueError):
    """A project payload the user must fix; ``code`` is the API error key."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _goal_from(goal_minutes: Any, filter_goals: list[dict[str, Any]]) -> float:
    """The total goal: the one given, else the sum of the filter goals."""
    goal = _coerce_minutes(goal_minutes)
    if goal is None and filter_goals:
        goal = _coerce_minutes(sum(row['goal_minutes'] for row in filter_goals))
    if goal is None:
        raise ProjectError('invalid_goal')
    return goal


def _apply_status(project: dict[str, Any], status: Any) -> None:
    value = str(status or '').strip().lower()
    if value not in STATUSES:
        raise ProjectError('invalid_status')
    if value == project.get('status'):
        return
    project['status'] = value
    project['completed_at'] = _now_iso() if value == STATUS_DONE else None


def build_project(payload: dict[str, Any]) -> dict[str, Any]:
    """Build a new project from a client payload (raises :class:`ProjectError`)."""
    name = _clean_text(payload.get('name'), 200)
    if not name:
        raise ProjectError('missing_name')
    catalogue = _clean_text(payload.get('catalogue'), 80)
    identity = target_coordinates.resolve_target(name, catalogue, payload.get('ra'), payload.get('dec'))
    moving = is_moving_target(identity['category'], payload.get('type') or identity['object_type'])
    filter_goals = coerce_filter_goals(payload.get('filter_goals'))
    now = _now_iso()

    project: dict[str, Any] = {
        'id': str(uuid.uuid4()),
        'name': name,
        'catalogue': catalogue,
        'type': _clean_text(payload.get('type') or identity['object_type'], 80),
        'constellation': _clean_text(payload.get('constellation') or identity['constellation'], 80),
        'catalogue_group_id': _clean_text(payload.get('catalogue_group_id') or identity['group_id'], 120),
        'catalogue_aliases': clean_aliases(payload.get('catalogue_aliases')),
        'target_id': _optional_text(identity['target_id'], 120),
        'ra_deg': None if moving else identity['ra_deg'],
        'dec_deg': None if moving else identity['dec_deg'],
        'moving': moving,
        'status': DEFAULT_STATUS,
        'combination_id': _optional_text(payload.get('combination_id'), 64),
        'combination_name': _optional_text(payload.get('combination_name')),
        'goal_minutes': _goal_from(payload.get('goal_minutes'), filter_goals),
        'filter_goals': filter_goals,
        'notes': _clean_text(payload.get('notes')),
        'framing': None,
        'wishlist_item_id': _optional_text(payload.get('wishlist_item_id'), 80),
        'completed_at': None,
        'created_at': now,
        'updated_at': now,
    }
    if payload.get('status') is not None:
        _apply_status(project, payload.get('status'))
    return project


def create_project(user_id: str, username: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Create and store a project (raises :class:`ProjectError`)."""
    data = load_user_projects(user_id, username)
    if len(data['projects']) >= MAX_IMAGING_PROJECTS:
        raise ProjectError('too_many_projects')
    project = build_project(payload)
    data['projects'].append(project)
    if not save_user_projects(user_id, data, username):
        raise ProjectError('save_failed')
    return project


def update_project(user_id: str, project_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
    """Apply a PATCH; None when the project does not exist (raises :class:`ProjectError`)."""
    data = load_user_projects(user_id)
    for project in data['projects']:
        if project.get('id') != project_id:
            continue
        if 'filter_goals' in updates:
            project['filter_goals'] = coerce_filter_goals(updates['filter_goals'])
        if 'goal_minutes' in updates:
            project['goal_minutes'] = _goal_from(updates['goal_minutes'], project.get('filter_goals') or [])
        if 'status' in updates:
            _apply_status(project, updates['status'])
        if 'combination_id' in updates:
            project['combination_id'] = _optional_text(updates['combination_id'], 64)
            project['combination_name'] = _optional_text(updates.get('combination_name'))
        elif 'combination_name' in updates:
            project['combination_name'] = _optional_text(updates['combination_name'])
        if 'notes' in updates:
            project['notes'] = _clean_text(updates['notes'])
        project['updated_at'] = _now_iso()
        if not save_user_projects(user_id, data):
            raise ProjectError('save_failed')
        return project
    return None


def set_framing(user_id: str, project_id: str, framing: dict[str, Any] | None) -> dict[str, Any] | None:
    """Store (or clear, with None) the project's framing; None when the project does not exist."""
    data = load_user_projects(user_id)
    for project in data['projects']:
        if project.get('id') != project_id:
            continue
        project['framing'] = framing
        project['updated_at'] = _now_iso()
        if not save_user_projects(user_id, data):
            raise ProjectError('save_failed')
        return project
    return None


def delete_project(user_id: str, project_id: str) -> bool:
    """Remove one project (its log entries stay; the blueprint unlinks them)."""
    data = load_user_projects(user_id)
    remaining = [project for project in data['projects'] if project.get('id') != project_id]
    if len(remaining) == len(data['projects']):
        return False
    data['projects'] = remaining
    return save_user_projects(user_id, data)


def mark_active(user_id: str, *project_ids: str) -> None:
    """Move projects still in preparation to "in progress" (their first logged entry)."""
    if not project_ids:
        return
    data = load_user_projects(user_id)
    started = [
        project
        for project in data['projects']
        if project.get('id') in project_ids and project.get('status') == STATUS_PLANNING
    ]
    for project in started:
        project['status'] = STATUS_ACTIVE
        project['updated_at'] = _now_iso()
    if started:
        save_user_projects(user_id, data)


# ---------------------------------------------------------------------------
# Linking log entries
# ---------------------------------------------------------------------------


def project_keys(project: dict[str, Any]) -> set[Any]:
    """Every identifier the project's target is known by."""
    return target_keys(project.get('name'), project.get('catalogue_group_id'), project.get('catalogue_aliases'))


def entry_keys(entry: dict[str, Any]) -> set[Any]:
    """Every identifier a log entry's target is known by."""
    return target_keys(entry.get('name'), entry.get('catalogue_group_id'), entry.get('catalogue_aliases'))


def match_project(projects: Sequence[dict[str, Any]], entry: dict[str, Any]) -> dict[str, Any] | None:
    """The project a new entry on this target counts towards, or None.

    The newest active project on the same target; a project still in preparation only
    when none is active. Paused, done and abandoned projects never collect new entries.
    """
    return _match([(project, project_keys(project)) for project in projects], entry)


def _match(known: Sequence[tuple[dict[str, Any], set[Any]]], entry: dict[str, Any]) -> dict[str, Any] | None:
    """``match_project`` over projects that come with their identifiers."""
    keys = entry_keys(entry)
    if not keys:
        return None
    for status in LINKABLE_STATUSES:
        candidates = [project for project, names in known if project.get('status') == status and names & keys]
        if candidates:
            return max(candidates, key=lambda project: str(project.get('created_at') or ''))
    return None


def project_linker(projects: Sequence[dict[str, Any]]) -> Callable[[dict[str, Any]], str | None]:
    """A callback giving the id of the project a new entry counts towards (plan and file imports)."""
    known = [(project, project_keys(project)) for project in projects]

    def link(entry: dict[str, Any]) -> str | None:
        match = _match(known, entry)
        return str(match['id']) if match else None

    return link


def linkable_ids(projects: Iterable[dict[str, Any]]) -> set[str]:
    """Ids a client may link an entry to: every project of the user, whatever its status."""
    return {str(project['id']) for project in projects if project.get('id')}


# ---------------------------------------------------------------------------
# Progress (derived, never stored)
# ---------------------------------------------------------------------------


def _as_float(value: Any) -> float | None:
    return finite_number(value)


def _entry_minutes(entry: dict[str, Any]) -> float:
    return entry_integration_minutes(entry)


def _row_minutes(row: dict[str, Any]) -> float:
    frames = _as_float(row.get('frame_count'))
    sub_exposure = _as_float(row.get('sub_exposure_seconds'))
    if frames and sub_exposure and frames > 0 and sub_exposure > 0:
        return min(frames * sub_exposure / 60.0, MAX_INTEGRATION_MINUTES)
    return 0.0


def _goal_slot_key(
    row: dict[str, Any],
    by_filter: dict[str, dict[str, Any]],
    goal_ids: dict[str, str],
    goal_types: dict[str, str],
    equipment_filters: dict[str, dict[str, Any]],
) -> str:
    """The goal a breakdown row counts towards: the same equipment filter, else the same
    name, else the only goal of the same filter type (a capture linked to "Baader H-alpha
    7nm" fills the goal typed "Ha"); a row matching no goal keeps a slot of its own."""
    filter_id = str(row.get('filter_id') or '')
    if filter_id and filter_id in goal_ids:
        return goal_ids[filter_id]
    key = normalize_filter_name(row.get('filter'))
    if key in by_filter:
        return key
    filter_type = filter_type_of(row, equipment_filters)
    if filter_type and filter_type in goal_types:
        return goal_types[filter_type]
    return key


def compute_progress(
    project: dict[str, Any],
    logged: Iterable[tuple[str, dict[str, Any]]],
    equipment_filters: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Progress of one project from its linked entries, given as ``(night date, entry)``.

    Integration with a per-filter breakdown counts towards that filter's goal; the rest
    is reported as unfiltered and counts towards the total only. *equipment_filters* (by
    id) gives the type of a linked filter, so a capture counts towards a goal typed by hand.
    """
    equipment_filters = equipment_filters or {}
    goal = _as_float(project.get('goal_minutes')) or 0.0
    by_filter: dict[str, dict[str, Any]] = {}
    goal_ids: dict[str, str] = {}
    types_seen: dict[str, list[str]] = {}
    for row in project.get('filter_goals') or []:
        if isinstance(row, dict):
            key = normalize_filter_name(row.get('filter'))
            by_filter[key] = {
                'filter': row.get('filter'),
                'filter_id': row.get('filter_id'),
                'goal_minutes': row.get('goal_minutes'),
                'done_minutes': 0.0,
                'frame_count': 0,
            }
            if row.get('filter_id'):
                goal_ids[str(row['filter_id'])] = key
            filter_type = filter_type_of(row, equipment_filters)
            if filter_type:
                types_seen.setdefault(filter_type, []).append(key)
    # A type shared by several goals (R, G and B are all "rgb") cannot pick one of them
    goal_types = {filter_type: keys[0] for filter_type, keys in types_seen.items() if len(keys) == 1}

    total = 0.0
    frames_total = 0
    unfiltered = 0.0
    nights: set[str] = set()
    entries = 0
    for night_date, entry in logged:
        minutes = _entry_minutes(entry)
        breakdown = [row for row in entry.get('filter_breakdown') or [] if isinstance(row, dict)]
        if minutes <= 0 and not breakdown:
            continue
        entries += 1
        total += minutes
        frames_total += int(_as_float(entry.get('frame_count')) or 0)
        if night_date:
            nights.add(night_date)
        if not breakdown:
            unfiltered += minutes
            continue
        for row in breakdown:
            key = _goal_slot_key(row, by_filter, goal_ids, goal_types, equipment_filters)
            slot = by_filter.setdefault(
                key,
                {
                    'filter': row.get('filter'),
                    'filter_id': row.get('filter_id'),
                    'goal_minutes': None,
                    'done_minutes': 0.0,
                    'frame_count': 0,
                },
            )
            slot['done_minutes'] += _row_minutes(row)
            slot['frame_count'] += int(_as_float(row.get('frame_count')) or 0)

    filters = []
    for slot in by_filter.values():
        slot_goal = _as_float(slot['goal_minutes'])
        done = round(slot['done_minutes'], 1)
        filters.append(
            {
                **slot,
                'done_minutes': done,
                'remaining_minutes': round(max(slot_goal - done, 0.0), 1) if slot_goal else None,
                'percent': round(min(done / slot_goal * 100.0, 100.0), 1) if slot_goal else None,
            }
        )

    sorted_nights = sorted(nights)
    return {
        'done_minutes': round(total, 1),
        'goal_minutes': goal,
        'remaining_minutes': round(max(goal - total, 0.0), 1),
        'percent': round(min(total / goal * 100.0, 100.0), 1) if goal else 0.0,
        'frame_count': frames_total,
        'entry_count': entries,
        'night_count': len(sorted_nights),
        'first_night': sorted_nights[0] if sorted_nights else None,
        'last_night': sorted_nights[-1] if sorted_nights else None,
        'unfiltered_minutes': round(unfiltered, 1),
        'filters': filters,
    }


# ---------------------------------------------------------------------------
# Season outlook and tonight's advice
# ---------------------------------------------------------------------------


def filter_type_of(goal: dict[str, Any], equipment_filters: dict[str, dict[str, Any]]) -> str | None:
    """The type of a goal's filter: the equipment filter's own, else read from its name."""
    item = equipment_filters.get(str(goal.get('filter_id') or ''))
    if item and item.get('filter_type'):
        return str(item['filter_type']).strip().lower()
    return _FILTER_NAME_TYPES.get(normalize_filter_name(goal.get('filter')))


def advised_filter(
    progress: dict[str, Any],
    level: str | None,
    equipment_filters: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    """The filter to shoot tonight among the goals not reached yet, or None.

    Under a moderate or bright Moon, a line filter (H-alpha first, OIII last); on a dark
    or partly dark night, a broadband filter first, since those need the dark sky and the
    line filters can wait for the Moon. Within a family, the most remaining time.
    """
    open_goals = [row for row in progress.get('filters') or [] if (row.get('remaining_minutes') or 0) > 0]
    if not open_goals:
        return None

    def family(row: dict[str, Any]) -> str | None:
        return moon_filter_advice.filter_family(filter_type_of(row, equipment_filters))

    line = [
        row
        for row in open_goals
        if family(row) in (moon_filter_advice.FAMILY_NARROWBAND, moon_filter_advice.FAMILY_DUAL_BAND)
    ]
    broad = [row for row in open_goals if family(row) == moon_filter_advice.FAMILY_BROADBAND]
    moonlit = level in (moon_filter_advice.LEVEL_MODERATE, moon_filter_advice.LEVEL_MOONLIT)

    def by_line_order(row: dict[str, Any]) -> tuple[int, float]:
        kind = filter_type_of(row, equipment_filters) or ''
        return (_LINE_ORDER.get(kind, 2), -(row.get('remaining_minutes') or 0))

    def by_remaining(row: dict[str, Any]) -> float:
        return -(row.get('remaining_minutes') or 0)

    if moonlit:
        if not line:
            return {'filter': None, 'reason': 'wait_dark'}
        return {'filter': sorted(line, key=by_line_order)[0]['filter'], 'reason': 'moon_line'}
    if broad and level is not None:
        return {'filter': sorted(broad, key=by_remaining)[0]['filter'], 'reason': 'dark_broadband'}
    return {'filter': sorted(open_goals, key=by_remaining)[0]['filter'], 'reason': 'most_remaining'}


def tonight_moon_level(context: dict[str, Any]) -> str | None:
    """The Moon level of a night context, on the same scale as the moon advice."""
    dark_hours, moonless_dark_hours = visibility_calendar.context_dark_hours(context)
    return moon_filter_advice.moon_level(context.get('moon_illumination_pct'), moonless_dark_hours, dark_hours)


def season_outlook(
    projects: Sequence[dict[str, Any]],
    location: dict[str, Any],
    reference_date: date | None = None,
    weeks: int = OUTLOOK_WEEKS,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Visibility tonight and over the coming weeks, for each project with a fixed position.

    Samples one night a week (shared night grids, cached per location). Returns one row
    per project, in input order, and the night's own facts (Moon level, dark hours).

    - ``tonight_hours``: observable dark hours tonight;
    - ``next_window``: the first sampled night with at least ``MIN_USEFUL_HOURS``;
    - ``season_end``: the first sampled night after that window where the target drops
      below it again, None when it stays up past the sampled weeks;
    - ``weeks_left``: whole weeks from today to ``season_end``.
    """
    today = reference_date or date.today()
    rows: list[dict[str, Any]] = [
        {
            'tonight_hours': None,
            'tonight_moonless_hours': None,
            'max_altitude_tonight': None,
            'transit_tonight': None,
            'next_window': None,
            'season_end': None,
            'weeks_left': None,
            'outlook_weeks': weeks,
        }
        for _ in projects
    ]
    night: dict[str, Any] = {'moon_level': None, 'moon_illumination_pct': None, 'dark_hours': None}
    placed = [
        (index, float(project['ra_deg']), float(project['dec_deg']))
        for index, project in enumerate(projects)
        if project.get('ra_deg') is not None and project.get('dec_deg') is not None
    ]

    alt_min, alt_max = visibility_calendar.observing_constraints()
    _lat, _lon, _tz, horizon_profile = visibility_calendar.location_geometry(location)
    visible: dict[int, list[tuple[date, bool]]] = {index: [] for index, _ra, _dec in placed}

    with visibility_calendar.epoch_guard(today.year):
        for week in range(max(1, weeks)):
            night_date = today + timedelta(weeks=week)
            try:
                context = visibility_calendar.night_context_for(location, night_date)
            except Exception as error:
                logger.warning(f'Project outlook sample failed on {night_date}: {error}')
                continue
            if week == 0:
                dark_hours, _moonless = visibility_calendar.context_dark_hours(context)
                night = {
                    'moon_level': tonight_moon_level(context),
                    'moon_illumination_pct': round(float(context.get('moon_illumination_pct') or 0.0), 1),
                    'dark_hours': round(dark_hours, 2),
                }
            for index, ra_deg, dec_deg in placed:
                sample = visibility_calendar.sample_target_in_context(
                    context, ra_deg, dec_deg, alt_min, alt_max, horizon_profile
                )
                if week == 0:
                    rows[index].update(
                        {
                            'tonight_hours': sample['observable_hours'],
                            'tonight_moonless_hours': sample['moonless_observable_hours'],
                            'max_altitude_tonight': sample['max_altitude'],
                            'transit_tonight': sample['transit_local_time'],
                        }
                    )
                visible[index].append((night_date, sample['observable_hours'] >= MIN_USEFUL_HOURS))

    for index, samples in visible.items():
        start = next((position for position, (_day, ok) in enumerate(samples) if ok), None)
        if start is None:
            continue
        rows[index]['next_window'] = samples[start][0].isoformat()
        end = next(
            (samples[position][0] for position in range(start + 1, len(samples)) if not samples[position][1]), None
        )
        if end is not None:
            rows[index]['season_end'] = end.isoformat()
            rows[index]['weeks_left'] = max((end - today).days // 7, 0)
    return rows, night
