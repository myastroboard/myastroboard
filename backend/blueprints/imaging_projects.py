"""Imaging Projects Blueprint (v1.10). Routes: /api/imaging-projects*

Multi-night imaging projects are strictly self-scoped, like the Observation Log they
are measured against: a user only ever sees and changes their own.

The project logic lives in ``observation/imaging_projects.py``; this module loads the
user's log entries and equipment and hands them over, the same split the wishlist routes
use (``blueprints/session_analytics.py``).
"""

from collections import defaultdict
from typing import TYPE_CHECKING, Any

from flask import Blueprint, Response, jsonify, request

from equipment import equipment_profiles
from observation import imaging_projects, observation_sessions, session_analytics
from utils.auth import get_current_user, login_required, user_required
from utils.constants import MAX_IMAGING_PROJECTS
from utils.logging_config import get_logger
from utils.route_helpers import _resolve_active_location

if TYPE_CHECKING:
    from utils.auth import User

logger = get_logger(__name__)

imaging_projects_bp = Blueprint('imaging_projects', __name__)

# ProjectError code -> HTTP status
_ERROR_STATUS = {'save_failed': 500, 'too_many_projects': 409}


def _error(error: imaging_projects.ProjectError) -> tuple[Response, int]:
    return jsonify({'error': error.code}), _ERROR_STATUS.get(error.code, 400)


def _logged_by_project(user: User) -> dict[str, list[dict[str, Any]]]:
    """The user's log entries linked to a project, by project id, with their night."""
    sessions = observation_sessions.get_user_sessions(user.user_id)
    linked: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for session, night, entry in session_analytics.iter_entries(sessions):
        project_id = entry.get('project_id')
        if project_id:
            linked[str(project_id)].append(
                {'date': session_analytics.entry_date(night), 'session_id': session.get('id'), 'entry': entry}
            )
    return linked


def _with_progress(
    project: dict[str, Any], logged: list[dict[str, Any]], filters: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    copied = dict(project)
    copied['progress'] = imaging_projects.compute_progress(
        project, [(row['date'], row['entry']) for row in logged], filters
    )
    return copied


def _resolve_combination(payload: dict[str, Any], user: User) -> str | None:
    """Check the combination is the user's (or shared with them) and freeze its name."""
    if 'combination_id' not in payload:
        return None
    combination_id = str(payload.get('combination_id') or '').strip()
    if not combination_id:
        payload['combination_id'] = None
        payload['combination_name'] = None
        return None
    combination = equipment_profiles.get_combination(user.user_id, combination_id) or next(
        (
            item
            for item in equipment_profiles.load_all_shared_combinations(user.user_id)
            if item.get('id') == combination_id
        ),
        None,
    )
    if not combination:
        return 'unknown_combination'
    payload['combination_name'] = combination.get('name')
    return None


def _equipment_filters(user: User) -> dict[str, dict[str, Any]]:
    """The user's own and shared filters, by id (their type drives tonight's advice)."""
    items = [
        *equipment_profiles.load_user_filters(user.user_id).get('items', []),
        *equipment_profiles.load_all_shared_equipment('filters', user.user_id),
    ]
    return {str(item['id']): item for item in items if isinstance(item, dict) and item.get('id')}


def _outlook(projects: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    """Season outlook rows at the active location; empty rows when the ephemeris fails."""
    location = _resolve_active_location()
    try:
        rows, night = imaging_projects.season_outlook(projects, location)
    except Exception as error:
        logger.error(f'Could not compute the imaging projects outlook for location {location.get("id")}: {error}')
        rows, night = [{} for _ in projects], {}
    return rows, night, location


@imaging_projects_bp.route('/api/imaging-projects', methods=['GET'])
@login_required
def list_imaging_projects() -> Response | tuple[Response, int]:
    """The user's projects with their derived progress and, by default, the season outlook."""
    try:
        user = get_current_user()
        if not user:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401

        projects = imaging_projects.load_user_projects(user.user_id, user.username)['projects']
        logged = _logged_by_project(user)
        filters = _equipment_filters(user)
        rows = [_with_progress(project, logged.get(str(project.get('id')), []), filters) for project in projects]
        payload: dict[str, Any] = {'projects': rows, 'max_projects': MAX_IMAGING_PROJECTS}

        if str(request.args.get('outlook', '1')).strip().lower() not in ('0', 'false', 'no'):
            outlook, night, location = _outlook(rows)
            for project, row in zip(rows, outlook, strict=False):
                project['outlook'] = row
            payload.update({'night': night, 'location_id': location.get('id'), 'location_name': location.get('name')})
        return jsonify(payload)
    except Exception as error:
        logger.error(f'Error listing imaging projects: {error}')
        return jsonify({'error': 'Internal server error'}), 500


@imaging_projects_bp.route('/api/imaging-projects', methods=['POST'])
@user_required
def create_imaging_project() -> Response | tuple[Response, int]:
    """Create a project; ``link_existing`` also links the earlier unlinked log entries on its target."""
    try:
        user = get_current_user()
        if not user:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401

        payload = dict(request.get_json(silent=True) or {})
        combination_error = _resolve_combination(payload, user)
        if combination_error:
            return jsonify({'error': combination_error}), 400
        try:
            project = imaging_projects.create_project(user.user_id, user.username, payload)
        except imaging_projects.ProjectError as error:
            return _error(error)

        linked = 0
        if payload.get('link_existing'):
            keys = imaging_projects.project_keys(project)
            linked = observation_sessions.set_entries_project(
                user.user_id,
                project['id'],
                lambda entry: not entry.get('project_id') and bool(imaging_projects.entry_keys(entry) & keys),
            )
        logged = _logged_by_project(user).get(project['id'], [])
        return jsonify(
            {
                'status': 'success',
                'data': _with_progress(project, logged, _equipment_filters(user)),
                'linked_entries': linked,
            }
        ), 201
    except Exception as error:
        logger.error(f'Error creating an imaging project: {error}')
        return jsonify({'error': 'Internal server error'}), 500


@imaging_projects_bp.route('/api/imaging-projects/tonight', methods=['GET'])
@login_required
def imaging_projects_tonight() -> Response | tuple[Response, int]:
    """Projects in progress that are up tonight, most urgent first, with the filter to shoot.

    Urgency: the fewest weeks left in the season, then the most time left to shoot.
    """
    try:
        user = get_current_user()
        if not user:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401

        projects = [
            project
            for project in imaging_projects.load_user_projects(user.user_id, user.username)['projects']
            if project.get('status') == imaging_projects.STATUS_ACTIVE
        ]
        logged = _logged_by_project(user)
        filters = _equipment_filters(user)
        rows = [_with_progress(project, logged.get(str(project.get('id')), []), filters) for project in projects]
        outlook, night, location = _outlook(rows)

        tonight = []
        for project, row in zip(rows, outlook, strict=False):
            if (row.get('tonight_hours') or 0) < imaging_projects.MIN_USEFUL_HOURS:
                continue
            project['outlook'] = row
            project['advice'] = imaging_projects.advised_filter(project['progress'], night.get('moon_level'), filters)
            tonight.append(project)

        def urgency(project: dict[str, Any]) -> tuple[float, float]:
            weeks_left = project['outlook'].get('weeks_left')
            return (
                float(weeks_left) if weeks_left is not None else float('inf'),
                -float(project['progress'].get('remaining_minutes') or 0),
            )

        tonight.sort(key=urgency)
        return jsonify(
            {
                'projects': tonight,
                'night': night,
                'location_id': location.get('id'),
                'location_name': location.get('name'),
            }
        )
    except Exception as error:
        logger.error(f'Error listing tonight imaging projects: {error}')
        return jsonify({'error': 'Internal server error'}), 500


@imaging_projects_bp.route('/api/imaging-projects/<project_id>', methods=['GET'])
@login_required
def get_imaging_project(project_id: str) -> Response | tuple[Response, int]:
    """One project with its progress and the log entries that count towards it."""
    try:
        user = get_current_user()
        if not user:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401

        project = imaging_projects.get_project(user.user_id, project_id)
        if not project:
            return jsonify({'error': 'Imaging project not found'}), 404
        logged = sorted(_logged_by_project(user).get(project_id, []), key=lambda row: row['date'] or '')
        result = _with_progress(project, logged, _equipment_filters(user))
        result['entries'] = [
            {
                'session_id': row['session_id'],
                'entry_id': row['entry'].get('id'),
                'date': row['date'],
                'integration_minutes': session_analytics.entry_integration_minutes(row['entry']),
                'frame_count': row['entry'].get('frame_count'),
                'filters': [
                    item.get('filter') for item in row['entry'].get('filter_breakdown') or [] if isinstance(item, dict)
                ],
                'combination_name': row['entry'].get('combination_name'),
            }
            for row in logged
        ]
        return jsonify(result)
    except Exception as error:
        logger.error(f'Error reading imaging project {project_id}: {error}')
        return jsonify({'error': 'Internal server error'}), 500


@imaging_projects_bp.route('/api/imaging-projects/<project_id>', methods=['PATCH'])
@user_required
def update_imaging_project(project_id: str) -> Response | tuple[Response, int]:
    """Change a project's status, combination, goals or notes."""
    try:
        user = get_current_user()
        if not user:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401

        payload = dict(request.get_json(silent=True) or {})
        if not any(field in payload for field in imaging_projects.UPDATABLE_FIELDS):
            return jsonify({'error': 'Nothing to update'}), 400
        combination_error = _resolve_combination(payload, user)
        if combination_error:
            return jsonify({'error': combination_error}), 400
        try:
            project = imaging_projects.update_project(user.user_id, project_id, payload)
        except imaging_projects.ProjectError as error:
            return _error(error)
        if not project:
            return jsonify({'error': 'Imaging project not found'}), 404
        logged = _logged_by_project(user).get(project_id, [])
        return jsonify({'status': 'success', 'data': _with_progress(project, logged, _equipment_filters(user))})
    except Exception as error:
        logger.error(f'Error updating imaging project {project_id}: {error}')
        return jsonify({'error': 'Internal server error'}), 500


@imaging_projects_bp.route('/api/imaging-projects/<project_id>', methods=['DELETE'])
@user_required
def delete_imaging_project(project_id: str) -> Response | tuple[Response, int]:
    """Delete a project. Its log entries stay in the log, unlinked."""
    try:
        user = get_current_user()
        if not user:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401

        if not imaging_projects.delete_project(user.user_id, project_id):
            return jsonify({'error': 'Imaging project not found'}), 404
        unlinked = observation_sessions.set_entries_project(
            user.user_id, None, lambda entry: entry.get('project_id') == project_id
        )
        return jsonify({'status': 'success', 'unlinked_entries': unlinked})
    except Exception as error:
        logger.error(f'Error deleting imaging project {project_id}: {error}')
        return jsonify({'error': 'Internal server error'}), 500


@imaging_projects_bp.route('/api/imaging-projects/<project_id>/framing', methods=['PUT'])
@user_required
def save_imaging_project_framing(project_id: str) -> Response | tuple[Response, int]:
    """Save the framing chosen in the simulator: absolute centre, sensor rotation, combination."""
    try:
        user = get_current_user()
        if not user:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401

        framing = imaging_projects.coerce_framing(request.get_json(silent=True))
        if framing is None:
            return jsonify({'error': 'invalid_framing'}), 400
        try:
            project = imaging_projects.set_framing(user.user_id, project_id, framing)
        except imaging_projects.ProjectError as error:
            return _error(error)
        if not project:
            return jsonify({'error': 'Imaging project not found'}), 404
        return jsonify({'status': 'success', 'data': project})
    except Exception as error:
        logger.error(f'Error saving the framing of imaging project {project_id}: {error}')
        return jsonify({'error': 'Internal server error'}), 500


@imaging_projects_bp.route('/api/imaging-projects/<project_id>/framing', methods=['DELETE'])
@user_required
def clear_imaging_project_framing(project_id: str) -> Response | tuple[Response, int]:
    """Forget the project's saved framing."""
    try:
        user = get_current_user()
        if not user:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401

        try:
            project = imaging_projects.set_framing(user.user_id, project_id, None)
        except imaging_projects.ProjectError as error:
            return _error(error)
        if not project:
            return jsonify({'error': 'Imaging project not found'}), 404
        return jsonify({'status': 'success', 'data': project})
    except Exception as error:
        logger.error(f'Error clearing the framing of imaging project {project_id}: {error}')
        return jsonify({'error': 'Internal server error'}), 500
