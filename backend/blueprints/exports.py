"""Exports Blueprint: target lists and acquisitions sent to other tools (backend/exports/).

Routes:
- GET  /api/exports/formats                                          the formats per kind
- GET  /api/plan-my-night/export/<format>                            the current plan
- GET  /api/wishlist/export/<format>                                 the wishlist
- POST /api/skytonight/export/<format>                               SkyTonight rows posted
- GET  /api/observation-sessions/<session_id>/entries/<entry_id>/export/<format>
- GET  /api/astrodex/items/<item_id>/export/<format>                 every log entry of an object

A target-list format answers with the file; an acquisition format (text to paste) with
``{format, content, filename}``.
"""

import io
import re
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from flask import Blueprint, Response, jsonify, request, send_file

from exports import registry, sources
from exports.models import KIND_ACQUISITION, KIND_TARGETS, Acquisition, ExportContext, ExportFormat, ExportTarget
from observation import astrodex, plan_my_night, wishlist
from utils.auth import get_current_user, login_required
from utils.i18n_utils import I18nManager
from utils.logging_config import get_logger
from utils.route_helpers import _resolve_active_location

logger = get_logger(__name__)

exports_bp = Blueprint('exports', __name__)

_APP_NAME = 'MyAstroBoard'
_SAFE_FILE_PART = re.compile(r'[^\w\-]+')


def _language() -> str:
    requested = request.args.get('lang') or request.headers.get('Accept-Language', 'en')
    requested = str(requested).split(',')[0].split('-')[0].lower()
    return requested if requested in I18nManager.get_supported_languages() else 'en'


def _local_now() -> datetime:
    """Now at the user's active location, for list dates; UTC when its timezone is unknown."""
    try:
        timezone = _resolve_active_location().get('timezone')
        if timezone:
            return datetime.now(ZoneInfo(str(timezone)))
    except Exception as error:  # an unreadable timezone only changes the date written
        logger.debug(f'Export date falls back to UTC: {error}')
    return datetime.now(UTC)


def _file_part(text: str) -> str:
    return _SAFE_FILE_PART.sub('_', text.strip()).strip('_')[:60]


def _unknown_format() -> tuple[Response, int]:
    return jsonify({'error': 'Unknown export format'}), 400


def _send_targets(
    export_format: ExportFormat, targets: list[ExportTarget], title: str, file_stem: str
) -> Response | tuple[Response, int]:
    if export_format.needs_coordinates:
        targets = [target for target in targets if target.placed]
    if not targets:
        return jsonify({'error': 'No targets to export', 'reason': 'empty'}), 404
    i18n = I18nManager(_language())
    context = ExportContext(
        title=f'{_APP_NAME} - {title}',
        generated_at=_local_now().strftime('%Y-%m-%d %H:%M:%S'),
        labels={'description': i18n.t('exports.list_description')},
    )
    content = export_format.render(targets, context)
    file_name = f'{file_stem}_{export_format.key}.{export_format.extension}'
    return send_file(
        io.BytesIO(content.encode('utf-8')),
        as_attachment=True,
        mimetype=export_format.mimetype,
        download_name=file_name,
    )


def _send_acquisition(
    export_format: ExportFormat, acquisition: Acquisition | None, file_stem: str
) -> Response | tuple[Response, int]:
    if acquisition is None or not acquisition.rows:
        return jsonify({'error': 'Nothing captured to export', 'reason': 'empty'}), 404
    i18n = I18nManager(_language())
    context = ExportContext(
        labels={
            # Placeholders are passed through so the format fills them itself.
            'total_one': i18n.t('exports.caption_total_one', duration='{duration}'),
            'total_many': i18n.t('exports.caption_total_many', duration='{duration}', count='{count}'),
        }
    )
    return jsonify(
        {
            'format': export_format.key,
            'content': export_format.render(acquisition, context),
            'filename': f'{file_stem}_{export_format.key}.{export_format.extension}',
        }
    )


@exports_bp.route('/api/exports/formats', methods=['GET'])
@login_required
def list_export_formats() -> Response:
    """The export formats per kind, for the Export menus."""
    return jsonify({'formats': registry.describe()})


@exports_bp.route('/api/plan-my-night/export/<format_key>', methods=['GET'])
@login_required
def export_plan_my_night(format_key: str) -> Response | tuple[Response, int]:
    """The current plan (?combination_id=) as a target list."""
    export_format = registry.get_format(KIND_TARGETS, format_key)
    if export_format is None:
        return _unknown_format()
    try:
        user = get_current_user()
        if not user:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401
        payload = plan_my_night.get_plan_with_timeline(
            user.user_id, user.username, combination_id=request.args.get('combination_id') or None
        )
        plan = payload.get('plan') or {}
        plan_date = str(plan.get('plan_date') or _local_now().date().isoformat())
        scope = str(plan.get('combination_name') or '').strip()
        i18n = I18nManager(_language())
        title = i18n.t('exports.title_plan', date=plan_date) + (f' ({scope})' if scope else '')
        stem = '_'.join(part for part in ('plan-my-night', plan_date.replace('-', ''), _file_part(scope)) if part)
        return _send_targets(export_format, sources.targets_from_plan(payload), title, stem)
    except Exception as error:
        logger.error(f'Error exporting Plan My Night as {format_key}: {error}')
        return jsonify({'error': 'Internal server error'}), 500


@exports_bp.route('/api/wishlist/export/<format_key>', methods=['GET'])
@login_required
def export_wishlist(format_key: str) -> Response | tuple[Response, int]:
    """The wishlist as a target list, in the order it was added."""
    export_format = registry.get_format(KIND_TARGETS, format_key)
    if export_format is None:
        return _unknown_format()
    try:
        user = get_current_user()
        if not user:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401
        items = wishlist.load_user_wishlist(user.user_id, user.username).get('items', [])
        title = I18nManager(_language()).t('exports.title_wishlist')
        return _send_targets(export_format, sources.targets_from_wishlist(items), title, 'wishlist')
    except Exception as error:
        logger.error(f'Error exporting the wishlist as {format_key}: {error}')
        return jsonify({'error': 'Internal server error'}), 500


@exports_bp.route('/api/skytonight/export/<format_key>', methods=['POST'])
@login_required
def export_skytonight(format_key: str) -> Response | tuple[Response, int]:
    """The SkyTonight rows the browser lists (filters applied), posted as ``{targets: [...]}``."""
    export_format = registry.get_format(KIND_TARGETS, format_key)
    if export_format is None:
        return _unknown_format()
    body: Any = request.get_json(silent=True)
    records = body.get('targets') if isinstance(body, dict) else None
    if not isinstance(records, list):
        return jsonify({'error': "'targets' must be a list"}), 400
    try:
        day = _local_now().date().isoformat()
        title = I18nManager(_language()).t('exports.title_skytonight', date=day)
        return _send_targets(
            export_format, sources.targets_from_records(records), title, f'skytonight_{day.replace("-", "")}'
        )
    except Exception as error:
        logger.error(f'Error exporting SkyTonight results as {format_key}: {error}')
        return jsonify({'error': 'Internal server error'}), 500


@exports_bp.route('/api/observation-sessions/<session_id>/entries/<entry_id>/export/<format_key>', methods=['GET'])
@login_required
def export_log_entry(session_id: str, entry_id: str, format_key: str) -> Response | tuple[Response, int]:
    """What was captured on one Observation Log target, as text to paste."""
    export_format = registry.get_format(KIND_ACQUISITION, format_key)
    if export_format is None:
        return _unknown_format()
    try:
        user = get_current_user()
        if not user:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401
        pairs = sources.entry_pairs(user.user_id, session_id, entry_id)
        if not pairs:
            return jsonify({'error': 'Entry not found'}), 404
        acquisition = sources.acquisition_from_entries(pairs, sources.astrobin_filter_ids(user.user_id))
        stem = _file_part(acquisition.target_name if acquisition else 'target') or 'target'
        return _send_acquisition(export_format, acquisition, stem)
    except Exception as error:
        logger.error(f'Error exporting log entry {entry_id} as {format_key}: {error}')
        return jsonify({'error': 'Internal server error'}), 500


@exports_bp.route('/api/astrodex/items/<item_id>/export/<format_key>', methods=['GET'])
@login_required
def export_astrodex_item(item_id: str, format_key: str) -> Response | tuple[Response, int]:
    """Every Observation Log entry linked to one Astrodex object, nights together, as text to paste."""
    export_format = registry.get_format(KIND_ACQUISITION, format_key)
    if export_format is None:
        return _unknown_format()
    try:
        user = get_current_user()
        if not user:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401
        if not astrodex.get_astrodex_item(user.user_id, item_id):
            return jsonify({'error': 'Item not found'}), 404
        pairs = sources.astrodex_item_pairs(user.user_id, item_id)
        acquisition = sources.acquisition_from_entries(pairs, sources.astrobin_filter_ids(user.user_id))
        stem = _file_part(acquisition.target_name if acquisition else 'target') or 'target'
        return _send_acquisition(export_format, acquisition, stem)
    except Exception as error:
        logger.error(f'Error exporting Astrodex item {item_id} as {format_key}: {error}')
        return jsonify({'error': 'Internal server error'}), 500
