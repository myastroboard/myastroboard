"""Instance identity Blueprint. Routes: /instance/<variant>.png, /api/admin/instance/logo

The logo is served without a session, since the sign-in page shows it. The name and the
description are saved with the other application settings (``blueprints/admin.py``).
"""

from flask import Blueprint, jsonify, request, send_file, session

from utils import instance_identity
from utils.auth import admin_required
from utils.logging_config import get_logger

logger = get_logger(__name__)

instance_bp = Blueprint('instance', __name__)

# Constant texts only: an IdentityError can carry the text of the exception behind it, which stays in the log
_ERROR_MESSAGES = {
    'settings.instance_logo_invalid': 'Not a usable picture',
    'settings.instance_logo_too_large': 'The logo is too large',
}


def _logo_error(key: str):
    return jsonify({'error': _ERROR_MESSAGES[key], 'error_key': key}), 400


@instance_bp.route('/instance/<variant>.png', methods=['GET'])
def get_instance_logo(variant: str):
    """A picture of the instance's logo (public); 404 without a logo."""
    version = instance_identity.get_identity().logo
    path = instance_identity.logo_file(version, variant) if version else None
    if path is None:
        return jsonify({'error': 'No logo'}), 404
    response = send_file(path, mimetype='image/png')
    # Only the address of the current logo never changes content
    if request.args.get('v') == version:
        response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
    else:
        response.headers['Cache-Control'] = 'no-cache'
    return response


@instance_bp.route('/api/admin/instance/logo', methods=['POST'])
@admin_required
def upload_instance_logo():
    """Replace the logo of the instance (multipart ``file``): PNG, JPEG or WebP, re-encoded."""
    try:
        upload = request.files.get('file')
        if upload is None or not upload.filename:
            return _logo_error('settings.instance_logo_invalid')
        extension = upload.filename.rsplit('.', 1)[-1].lower() if '.' in upload.filename else ''
        if extension not in instance_identity.LOGO_EXTENSIONS:
            return _logo_error('settings.instance_logo_invalid')
        instance_identity.set_logo(upload.read(instance_identity.LOGO_MAX_UPLOAD_BYTES + 1))
        logger.info(f"Instance logo replaced by {session.get('username', '?')}")
        return jsonify({'status': 'success', 'logo_path': instance_identity.get_identity().logo_path()})
    except instance_identity.IdentityError as error:
        logger.warning(f'Instance logo refused: {error}')
        return _logo_error(error.key)
    except Exception as error:
        logger.error(f'Error storing the instance logo: {error}')
        return jsonify({'error': 'Internal server error'}), 500


@instance_bp.route('/api/admin/instance/logo', methods=['DELETE'])
@admin_required
def delete_instance_logo():
    """Remove the logo of the instance; the MyAstroBoard one takes its place."""
    try:
        instance_identity.remove_logo()
        logger.info(f"Instance logo removed by {session.get('username', '?')}")
        return jsonify({'status': 'success', 'logo_path': None})
    except Exception as error:
        logger.error(f'Error removing the instance logo: {error}')
        return jsonify({'error': 'Internal server error'}), 500
