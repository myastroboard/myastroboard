"""
MyAstroBoard - Flask Backend API
Provides astronomy planning and configuration management
"""

import atexit
import json
import os
import sys
from types import FrameType
from typing import TYPE_CHECKING, Any

from flask import (
    Flask,
    Response,
    abort,
    g,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from flask_compress import Compress

# Add backend to path for imports
sys.path.insert(0, os.path.dirname(__file__))

# Schema upgrade + one-shot import of the pre-1.7 JSON files, before any module below
# loads data (utils.auth builds the user manager at import time).
from db import bootstrap as db_bootstrap

db_bootstrap.ensure_database_ready()

from astropy.utils import iers as _iers

# Keep auto_download off; the cache scheduler downloads IERS-A to a known path
# (data/cache/iers/finals2000A.all) every 21 days via update_iers_cache().
_iers.conf.auto_download = False
_iers.conf.auto_max_age = None

# If IERS-A was previously downloaded, load it into this worker's memory from the
# known path so all Gunicorn workers benefit without any network call at startup.
try:
    from astropy.utils.iers import IERS_A as _IERS_A
    from astropy.utils.iers import IERS_Auto as _IERS_Auto
    from astropy.utils.iers import earth_orientation_table as _eot

    from utils.constants import IERS_CACHE_FILE as _IERS_CACHE_FILE

    if os.path.exists(_IERS_CACHE_FILE):  # pragma: no branch
        _table = _IERS_A.open(_IERS_CACHE_FILE)
        # astropy annotates IERS_Auto.iers_table as IERS_Auto | None; this atomic swap installs the downloaded IERS_A
        # table and never passes through None
        _IERS_Auto.iers_table = _table  # pyright: ignore[reportAttributeAccessIssue]
        # IERS_Auto.open() with auto_download=False always overwrites iers_table with the
        # bundled (old) table, bypassing our downloaded one. Setting earth_orientation_table
        # directly ensures coordinate transforms (get_polar_motion) use the fresh data.
        _eot.set(_table)
except Exception:  # pragma: no cover
    pass  # No file yet; scheduler will download it on first cycle

from astroweather import moon_planner  # noqa: F401
from cache import cache_store  # noqa: F401
from equipment import equipment_profiles  # noqa: F401

# Domain modules re-exported here (not used directly by this module) because the test
# suite patches them via monkeypatch.setattr(app.<module>, ...) - a stable seam even
# though the actual route logic that calls them now lives in backend/blueprints/*.py.
from observation import (
    astrodex,  # noqa: F401
    plan_my_night,
)
from skytonight.skytonight_storage import get_scheduler_lock_file as get_skytonight_scheduler_lock_file
from space import (
    css_passes,  # noqa: F401
    iss_passes,  # noqa: F401
)
from utils import (
    account_sessions,
    demo_mode,
    instance_identity,
    request_limits,
    request_origin,
    response_headers,
)

# Authentication
# user_manager is unused directly by this module but kept as a test-patching seam,
# same reason as the re-exports below (monkeypatch.setattr(app.user_manager, ...)).
from utils.auth import get_current_user, user_manager  # noqa: F401
from utils.constants import DATA_DIR_CACHE
from utils.i18n_utils import DEFAULT_LANGUAGE, SUPPORTED_LANGUAGES
from utils.json_provider import PlainJSONProvider
from utils.logging_config import get_logger
from utils.txtconf_loader import get_repo_version

# Declares the re-exports above as intentional (not dead code) for static analysis -
# their only consumers are tests doing monkeypatch.setattr(app.<name>, ...).
__all__ = [
    "app",
    "user_manager",
    "astrodex",
    "cache_store",
    "css_passes",
    "equipment_profiles",
    "iss_passes",
    "moon_planner",
    "plan_my_night",
]

# Initialize logger for this module
if TYPE_CHECKING:
    from cache.cache_scheduler import CacheScheduler

logger = get_logger(__name__)

STATIC_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'static'))
TEMPLATE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'templates'))

app = Flask(__name__, template_folder=TEMPLATE_DIR, static_folder=STATIC_DIR)
app.json = PlainJSONProvider(app)

# Count the requests in flight so background calculations pause for them (one process serves
# everything; see utils/request_activity.py).
from utils.request_activity import RequestActivityMiddleware

app.wsgi_app = RequestActivityMiddleware(app.wsgi_app)

# Closest to Flask, so it checks the sub-path whatever layer set it (proxy headers, ingress, gunicorn)
from utils import ingress as _ingress

app.wsgi_app = _ingress.SubPathMiddleware(app.wsgi_app)

# Load persistent app settings (replaces SECRET_KEY / TRUST_PROXY_HEADERS /
# SESSION_COOKIE_SECURE / VAPID_CONTACT_EMAIL environment variables).
from utils import app_settings as _app_settings

_startup_settings = _app_settings.get_app_settings()

# Time-based log retention (App settings -> Logs), read live from app settings
from utils.logging_config import refresh_log_levels, set_log_level_provider, set_log_retention_provider

set_log_retention_provider(_app_settings.get_log_retention_days)

# Log file / console levels (Parameters -> Logs), unless LOG_LEVEL / CONSOLE_LOG_LEVEL are set
set_log_level_provider(_app_settings.get_log_levels)

# Configure reverse proxy support - configurable via App settings -> Network -> Reverse proxy
if _startup_settings['trust_proxy_headers']:  # pragma: no cover
    from utils.proxy_headers import ProxyHeadersMiddleware

    app.wsgi_app = ProxyHeadersMiddleware(app.wsgi_app, _startup_settings['proxy_addresses'])
    logger.info(
        "Proxy headers trusted (Trust proxy headers is on), "
        f"from {', '.join(app.wsgi_app.addresses) or ('any address' if app.wsgi_app.from_anywhere else 'nobody')}"
    )

# Home Assistant ingress: outermost, so it consumes the Supervisor's X-Forwarded-* before the others
if _ingress.ingress_enabled():  # pragma: no cover - env flag set by the HA app only
    app.wsgi_app = _ingress.IngressMiddleware(app.wsgi_app)
    logger.info("Home Assistant ingress enabled")
app.session_interface = _ingress.IngressAwareSessionInterface()

# Configure session
app.secret_key = _app_settings.load_or_generate_secret_key()
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
# The Secure flag follows the saved setting live (IngressAwareSessionInterface.get_cookie_secure)
app.config['PERMANENT_SESSION_LIFETIME'] = account_sessions.SESSION_LIFETIME  # remember-me
# The cookie is only sent when the session changes, see account_sessions.extend_remembered_session()
app.config['SESSION_REFRESH_EACH_REQUEST'] = False

# Enable gzip/brotli compression for all responses
Compress(app)

# SkyTonight scheduler management (routes now live in blueprints.skytonight_api)
from blueprints.admin import admin_bp
from blueprints.astrodex import astrodex_bp
from blueprints.astrodex_stream import astrodex_stream_bp
from blueprints.astronomy import astronomy_bp
from blueprints.auth import auth_bp
from blueprints.community import community_bp
from blueprints.connectors import connectors_bp
from blueprints.connectors_allsky import connectors_allsky_bp
from blueprints.connectors_mqtt import connectors_mqtt_bp
from blueprints.connectors_myastrodisplay import connectors_myastrodisplay_bp
from blueprints.connectors_myastroshine import connectors_myastroshine_bp
from blueprints.equipment import equipment_bp
from blueprints.exports import exports_bp
from blueprints.imaging_projects import imaging_projects_bp
from blueprints.instance import instance_bp
from blueprints.locations import locations_bp
from blueprints.misc import misc_bp
from blueprints.mqtt_connections import mqtt_connections_bp
from blueprints.observation_sessions import observation_sessions_bp
from blueprints.plan_my_night import plan_my_night_bp
from blueprints.progress import progress_bp
from blueprints.public_page import public_page_bp
from blueprints.public_page_settings import public_page_settings_bp
from blueprints.push import push_bp
from blueprints.session_analytics import session_analytics_bp

# Domain Blueprints (see backend/blueprints/)
from blueprints.skytonight_api import skytonight_bp
from blueprints.tracking import tracking_bp
from blueprints.weather import weather_bp
from skytonight import transients
from skytonight.skytonight_scheduler_manager import get_or_create_skytonight_scheduler

app.register_blueprint(skytonight_bp)
app.register_blueprint(auth_bp)
app.register_blueprint(push_bp)
app.register_blueprint(locations_bp)
app.register_blueprint(connectors_bp)
app.register_blueprint(connectors_allsky_bp)
app.register_blueprint(connectors_myastroshine_bp)
app.register_blueprint(connectors_mqtt_bp)
app.register_blueprint(connectors_myastrodisplay_bp)
app.register_blueprint(mqtt_connections_bp)
app.register_blueprint(astrodex_stream_bp)
app.register_blueprint(admin_bp)
app.register_blueprint(misc_bp)
app.register_blueprint(instance_bp)
app.register_blueprint(weather_bp)
app.register_blueprint(tracking_bp)
app.register_blueprint(astronomy_bp)
app.register_blueprint(plan_my_night_bp)
app.register_blueprint(astrodex_bp)
app.register_blueprint(equipment_bp)
app.register_blueprint(observation_sessions_bp)
app.register_blueprint(session_analytics_bp)
app.register_blueprint(imaging_projects_bp)
app.register_blueprint(progress_bp)
app.register_blueprint(community_bp)
app.register_blueprint(public_page_bp)
app.register_blueprint(public_page_settings_bp)
app.register_blueprint(exports_bp)


# ============================================================
# API Utils
# ============================================================


_MAINTENANCE_ALLOWED_ENDPOINTS = {'static', 'misc.health_simple_api'}


@app.before_request
def block_requests_in_maintenance():
    """After a failed legacy data import, serve nothing but a 503 (see db/bootstrap.py)."""
    if not db_bootstrap.is_maintenance() or request.endpoint in _MAINTENANCE_ALLOWED_ENDPOINTS:
        return None
    message = (
        'MyAstroBoard could not import its data files into the new database. Nothing was lost: the '
        'original files are untouched and a copy is in data/backups/. See the application log and the '
        'import report in data/backups/, then restart, or go back to the previous version.'
    )
    if request.path.startswith('/api/'):
        return {'error': 'maintenance', 'message': message}, 503
    return Response(message, status=503, mimetype='text/plain')


@app.before_request
def refuse_other_pages():
    """Writes, and archive downloads, come from this app's own pages (or a program), not from a page
    of another service open in the same browser (see utils/request_origin.py)."""
    if request_origin.must_come_from_this_app() and request_origin.is_from_another_site():
        return request_origin.refused_response()
    return None


@app.before_request
def block_demo_writes():
    """Public demo (DEMO_MODE=true): refuse every write made from the shared demo account."""
    if demo_mode.blocked_demo_write(request.method, request.endpoint):
        logger.debug(f"Demo mode: blocked {request.method} {request.path}")
        return demo_mode.demo_read_only_response()
    return None


@app.before_request
def refuse_large_bodies():
    """Bound the size of every request body before it is read (see utils/request_limits.py)."""
    return request_limits.refuse_large_body()


@app.before_request
def sync_log_levels():
    """Pick up log levels changed in another gunicorn worker (throttled, a file stat at most)."""
    refresh_log_levels()


@app.before_request
def log_session_restoration():
    """Log when a user session is restored from cookie"""
    # The public pages are the same for everybody: they never look at the session
    if request.blueprint == public_page_bp.name:
        return
    # Only log for non-static routes and when session exists
    if request.endpoint and not request.endpoint.startswith('static'):
        if 'username' in session and not hasattr(g, 'session_logged'):
            # Mark that we've logged this session to avoid duplicate logs
            g.session_logged = True

            # Check if this is a cookie restoration (not a fresh login)
            if request.endpoint not in ['auth.login', 'auth.auth_status']:
                if not session.get('_session_restored_logged'):
                    user = get_current_user()
                    if user:
                        is_permanent = session.permanent
                        logger.info(
                            f"Session restored from cookie for user {user.username} "
                            f"(permanent: {is_permanent}, endpoint: {request.endpoint})"
                        )
                        # Log once per session to avoid request spam
                        session['_session_restored_logged'] = True


@app.context_processor
def inject_base_path() -> dict[str, Any]:
    """``base``: the URL prefix the app is served under ('' at the root, the HA ingress path otherwise).

    Templates write ``{{ base }}/static/...`` instead of ``/static/...`` and expose it in
    ``<meta name="app-base">``, which static/js/api_helper.js reads into ``APP_BASE_PATH`` (see appUrl()).
    """
    try:
        privacy_link = _app_settings.privacy_notice_link(request.script_root)
    except Exception as error:  # a settings read error must never break a page
        logger.warning(f'Could not read the privacy notice setting: {error}')
        privacy_link = None
    try:
        identity = instance_identity.get_identity()
    except Exception as error:
        logger.warning(f'Could not read the identity of the instance: {error}')
        identity = instance_identity.InstanceIdentity()
    return {
        'base': request.script_root,
        'demo_mode': demo_mode.is_demo_mode(),
        # The operator's privacy notice (GDPR Art. 13), linked from the login page and the footer
        'privacy_notice_link': privacy_link,
        # Name, logo and description of the instance (the MyAstroBoard ones unless the admin set them)
        'instance': identity,
    }


@app.after_request
def protect_answers(response: Response) -> Response:
    """Keep the browser from reading data or files as a page of the app (see utils/response_headers.py)."""
    return response_headers.protect(response)


@app.after_request
def set_cache_headers(response: Response) -> Response:
    """Long-term cache headers for versioned static assets, no shared copy of anything else by default."""
    if request.endpoint == 'static' or request.path.startswith('/static/'):
        # In development/debug, always bypass browser cache so frontend changes are visible immediately.
        in_debug_mode = (
            app.debug or os.environ.get('FLASK_DEBUG') == '1' or os.environ.get('FLASK_ENV') == 'development'
        )
        if in_debug_mode:
            response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
            response.headers['Pragma'] = 'no-cache'
            response.headers['Expires'] = '0'
            return response

        # Versioned assets (e.g. ?v=1.2.3) are content-addressed - safe to cache for 1 year
        if request.args.get('v'):
            response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
        elif request.path.startswith('/static/ico/'):
            # Icon files are frequently replaced with same filenames across releases.
            # Force revalidation for unversioned icon URLs to avoid stale homescreen/app icons.
            response.headers['Cache-Control'] = 'no-cache, must-revalidate'
        else:
            # Unversioned static assets get a short cache with revalidation
            response.headers['Cache-Control'] = 'public, max-age=3600, must-revalidate'
    elif 'Cache-Control' not in response.headers:
        # Pages and redirects depend on the session and on the sub-path, data and files on who asks: a
        # shared cache in front of the app (proxy, CDN) must not serve one visitor's copy to another
        response.headers['Cache-Control'] = 'no-store' if response.mimetype == 'text/html' else 'private'
    return response


def _session_user():
    """The signed-in user; a session that is no longer accepted is cleared.

    The API only refuses it (see ``utils.auth._session_account``): the pages are where its cookie
    is removed, as the browser asks for them with the newest one it has.
    """
    if 'username' not in session:
        return None
    user = get_current_user()
    if user is None:
        session.clear()
    return user


@app.route('/')
def index():
    """Render main dashboard or redirect to login"""
    if not _session_user():
        # Public demo: a visitor lands straight in the app, signed in on the demo account
        if not (demo_mode.is_demo_mode() and demo_mode.sign_in_demo_visitor(user_manager)):
            return redirect(url_for('login_page'))

    # Get version for cache busting
    version = get_repo_version()

    return render_template('index.html', version=version, transients_enabled=transients.is_enabled())


@app.route('/login')
def login_page():
    """Render login page - redirect to dashboard if already authenticated"""
    if _session_user():
        # Public demo: a visitor already browsing as the demo account still reaches the real
        # sign-in form with ?signin (the maintainer's own account, see docs/DEMO_MODE.md)
        if not (demo_mode.is_demo_session() and 'signin' in request.args):
            return redirect(url_for('index'))
    # Public demo: /login leads into the demo, unless ?signin asks for the real sign-in form
    # (the maintainer's own account, see docs/DEMO_MODE.md)
    if demo_mode.is_demo_mode() and 'signin' not in request.args:
        return redirect(url_for('index'))
    # Get version for cache busting
    version = get_repo_version()

    seo_indexable = bool(_app_settings.get_app_settings().get('search_engine_indexing', False))

    return render_template('login.html', version=version, seo_indexable=seo_indexable)


@app.route('/privacy')
def privacy_notice_page():
    """The operator's privacy notice: public, so it can be read before signing in (GDPR Art. 13).

    An address set by the operator wins (redirect); else the text they wrote is shown here;
    404 when neither is set.
    """
    notice = _app_settings.get_privacy_notice()
    if notice['url']:
        return redirect(notice['url'])
    if not notice['text']:
        abort(404)
    return render_template(
        'privacy.html',
        version=get_repo_version(),
        notice_text=notice['text'],
        signed_in=_session_user() is not None,
    )


# English is the manifest without a language in its name
_LOCALIZED_MANIFESTS = {
    lang: f'manifest.{lang}.webmanifest' for lang in SUPPORTED_LANGUAGES if lang != DEFAULT_LANGUAGE
}


def _manifest_response(filename: str) -> Response:
    """A PWA manifest of the static folder, under the name and logo of the instance when it has its own."""
    identity = instance_identity.get_identity()
    if identity.is_custom:
        with open(os.path.join(STATIC_DIR, filename), encoding='utf-8') as handle:
            manifest = instance_identity.personalize_manifest(json.load(handle), identity)
        response = Response(json.dumps(manifest), mimetype='application/manifest+json')
    else:
        response = send_from_directory(STATIC_DIR, filename, mimetype='application/manifest+json')
    response.headers['Cache-Control'] = 'no-cache, must-revalidate'
    return response


@app.route('/manifest.webmanifest')
def web_manifest():
    """Serve PWA web manifest (English / default)"""
    return _manifest_response('manifest.webmanifest')


@app.route('/manifest.<lang>.webmanifest')
def web_manifest_localized(lang: str):
    """Serve localized PWA web manifest"""
    filename = _LOCALIZED_MANIFESTS.get(lang)
    if filename is None:
        return '', 404
    return _manifest_response(filename)


@app.route('/sw.js')
def service_worker():
    """Serve service worker from root scope for full-app coverage"""
    response = send_from_directory(STATIC_DIR, 'sw.js', mimetype='application/javascript')
    response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    return response


@app.route('/offline.html')
def offline_page():
    """Serve offline fallback page used by service worker"""
    return send_from_directory(STATIC_DIR, 'offline.html')


_ROBOTS_TXT_INDEXABLE = (
    "User-agent: *\n"
    "Allow: /login\n"
    "Allow: /static/\n"
    "Disallow: /api/\n"
    "Disallow: /data/\n"
    "Disallow: /offline.html\n"
    "Disallow: /sw.js\n"
    "Disallow: /manifest.webmanifest\n"
    "Disallow: /manifest.fr.webmanifest\n"
    "Disallow: /manifest.es.webmanifest\n"
    "Disallow: /manifest.de.webmanifest\n"
    "Disallow: /manifest.it.webmanifest\n"
    "Disallow: /manifest.pt.webmanifest\n"
    "Disallow: /manifest.ca.webmanifest\n"
)
_ROBOTS_TXT_PRIVATE = "User-agent: *\nDisallow: /\n"
_ROBOTS_TXT_PUBLIC_PAGES = "Allow: /u/\nAllow: /static/css/public_page.css\nAllow: /static/vendor/bootstrap-icons/\n"


@app.route('/robots.txt')
def robots_txt():
    """Serve robots.txt - only allows crawling /login when an admin has
    opted in via App settings -> Identity & sharing -> Privacy & search engines (search_engine_indexing).
    Private (Disallow: /) by default so self-hosted instances are not
    crawlable out of the box.

    Public pages (/u/) may be read once the admin allows them, otherwise a link to one shows
    without its preview: what is indexed is decided by each page (noindex unless its owner and
    the admin both want it)."""
    indexable = bool(_app_settings.get_app_settings().get('search_engine_indexing', False))
    content = _ROBOTS_TXT_INDEXABLE if indexable else _ROBOTS_TXT_PRIVATE
    if _app_settings.public_pages_enabled():
        content = content.replace('User-agent: *\n', f'User-agent: *\n{_ROBOTS_TXT_PUBLIC_PAGES}', 1)
    response = Response(content, mimetype='text/plain')
    response.headers['Cache-Control'] = 'public, max-age=3600, must-revalidate'
    return response


# ============================================================
# Scheduler Management
# ============================================================


def get_or_create_cache_scheduler() -> CacheScheduler | None:
    """Get the cache scheduler instance, creating it if necessary"""
    if 'cache_scheduler' not in app.config:
        logger.debug("Creating cache scheduler instance...")
        try:
            from cache.cache_scheduler import CacheScheduler

            cache_scheduler = CacheScheduler()
            # Store the instance regardless of whether it started
            # (it may already be running in another process)
            app.config['cache_scheduler'] = cache_scheduler
            if cache_scheduler.start():
                logger.debug("Cache scheduler created and started successfully.")
            else:
                logger.debug("Cache scheduler not started - already running in another process.")
        except Exception as e:  # pragma: no cover
            logger.error(f"Failed to create cache scheduler: {e}")
            return None
    return app.config.get('cache_scheduler')


# ============================================================
# Application Startup Initialization
# ============================================================

try:
    _purged_plan_count = plan_my_night.purge_legacy_telescope_plans()
    if _purged_plan_count:
        logger.info(  # pragma: no cover - depends on real legacy files existing before this module's first import
            f'Purged {_purged_plan_count} legacy telescope-keyed plan file(s) on startup'
        )
except Exception as e:  # pragma: no cover
    logger.error(f'Failed to purge legacy plan files on startup: {e}', exc_info=True)

# The three schedulers below spawn real, persistent background threads that keep
# running - and keep overwriting shared in-memory caches - for the life of the
# process. Test modules import this file at pytest collection time (before any
# fixture can intervene), so left unguarded these threads race live against
# whatever a test just monkeypatched, causing order-dependent failures far from
# the scheduler code itself. Tests that exercise these functions directly (e.g.
# TestCacheSchedulerManagement) call get_or_create_cache_scheduler() /
# get_or_create_skytonight_scheduler() / push_scheduler.start() themselves and
# are unaffected by skipping the auto-start below.
_AUTOSTART_SCHEDULERS = 'pytest' not in sys.modules

if _AUTOSTART_SCHEDULERS:  # pragma: no cover - never true while imported under pytest
    # CPU / memory / file system this worker really has, for issue reports from small hosts
    from utils.constants import DATA_DIR as _HOST_DATA_PATH
    from utils.system_info import log_host_summary
    from utils.txtconf_loader import get_repo_version as _get_repo_version

    log_host_summary(_HOST_DATA_PATH, _get_repo_version().strip())

    # Connector credentials moved out of config.json (v1.6): move any that a previous
    # version stored there into the sidecar before the next backup can ship them.
    # A one-shot config rewrite; guarded like the schedulers so the test suite's shared
    # config file is never rewritten at import time.
    try:
        from utils.connector_secrets import migrate_all_legacy_secrets as _migrate_secrets
        from utils.connector_secrets import without_address_credentials as _without_address_credentials
        from utils.mqtt_connections import bind_passwords as _bind_passwords
        from utils.mqtt_connections import legacy_mqtt_pending as _legacy_mqtt_pending
        from utils.mqtt_connections import migrate_legacy_mqtt as _migrate_legacy_mqtt
        from utils.repo_config import load_config as _load_config_for_secrets
        from utils.repo_config import read_raw_config as _read_raw_config
        from utils.repo_config import save_config as _save_config_for_secrets

        # The MQTT connector's broker became a shared connection (after 1.7.1): the config already
        # reads that way (repo_config normalizes it), this persists it and moves the password.
        _stored_config = _read_raw_config()
        _legacy_mqtt = _legacy_mqtt_pending(_stored_config)
        # Same for the addresses that hold a user name and a password: read without them already
        _addresses_cleaned = _without_address_credentials(dict(_stored_config or {}))
        _startup_config = _load_config_for_secrets()
        _secrets_moved = _migrate_secrets(_startup_config)
        if _migrate_legacy_mqtt(_startup_config) or _secrets_moved or _legacy_mqtt or _addresses_cleaned:
            _save_config_for_secrets(_startup_config)
            logger.info('Connector credentials and MQTT broker settings migrated out of the connector blocks')
        if _addresses_cleaned:
            logger.warning('A user name and a password were removed from the address of a connector')
        _bind_passwords(_startup_config)
    except Exception as e:
        logger.error(f'Failed to migrate connector credentials on startup: {e}', exc_info=True)

    try:
        from utils.backup_archive import clear_interrupted_restore as _clear_interrupted_restore

        _clear_interrupted_restore()
    except Exception as e:
        logger.error(f'Failed to remove the working files of an interrupted restore: {e}', exc_info=True)

    # Public demo on a fresh install: the demo location, before the first calculations
    if demo_mode.is_demo_mode():
        try:
            from demo import demo_life as _demo_life

            _demo_life.apply_demo_location()
        except Exception as e:
            logger.error(f'Demo mode: failed to set the demo location: {e}', exc_info=True)

    # Initialize cache scheduler FIRST so its cache_ready_event can be passed to
    # the SkyTonight scheduler, ensuring DSO calculations run on warm caches.
    try:
        logger.info("Initializing cache scheduler on application startup...")
        get_or_create_cache_scheduler()
    except Exception as e:  # pragma: no cover
        logger.error(f"Failed to initialize cache scheduler on startup: {e}", exc_info=True)

    try:
        logger.info('Initializing SkyTonight scheduler on application startup...')
        _cache_sched = app.config.get('cache_scheduler')
        get_or_create_skytonight_scheduler(
            app, cache_ready_event=_cache_sched.cache_ready_event if _cache_sched is not None else None
        )
    except Exception as e:  # pragma: no cover
        logger.error(f'Failed to initialize SkyTonight scheduler on startup: {e}', exc_info=True)

    # Public demo: seed the demo account, then give it tonight's plans every night
    if demo_mode.is_demo_mode():
        try:
            from demo import demo_life as _demo_life

            _demo_life.start()
        except Exception as e:
            logger.error(f'Demo mode: failed to start the demo data loop: {e}', exc_info=True)

    # No notifications on a public demo: nobody may subscribe, so nothing to send
    if not demo_mode.is_demo_mode():
        try:
            logger.info('Initializing push notification scheduler on application startup...')
            from utils import push_scheduler as _push_scheduler

            _push_scheduler.start()
        except Exception as e:  # pragma: no cover
            logger.error(f'Failed to initialize push scheduler on startup: {e}', exc_info=True)

    try:
        # Idle until the MQTT connector is enabled in Parameters -> Connectors; then it keeps
        # the broker connection and publishes on its own interval (see connectors/mqtt_publisher.py).
        logger.info('Initializing MQTT publisher on application startup...')
        from connectors import mqtt_publisher as _mqtt_publisher

        _mqtt_publisher.start()
    except Exception as e:  # pragma: no cover
        logger.error(f'Failed to initialize MQTT publisher on startup: {e}', exc_info=True)

    try:
        # Idle until a connector asks for MQTT topics (AllSky sensor data); then it keeps one
        # client per connector and stores their last message (see connectors/mqtt_subscriber.py).
        logger.info('Initializing MQTT subscriber on application startup...')
        from connectors import mqtt_subscriber as _mqtt_subscriber

        _mqtt_subscriber.start()
    except Exception as e:  # pragma: no cover
        logger.error(f'Failed to initialize MQTT subscriber on startup: {e}', exc_info=True)

try:
    # Generate VAPID keys early so the first /api/push/vapid-public-key request is instant.
    # A one-shot file write, not a recurring thread, so this stays unconditional.
    from utils.push_manager import load_or_generate_vapid_keys as _init_vapid

    _init_vapid()
except Exception as e:  # pragma: no cover
    logger.error(f'Failed to generate VAPID keys on startup: {e}', exc_info=True)

try:
    # Warm the system-metrics disk-usage cache in the background so the first
    # Parameters -> Metrics page load isn't blocked on a cold recursive scan
    # (slow on Docker-Desktop-on-Windows bind mounts).
    from utils.metrics_collector import prime_disk_space_details_cache as _prime_metrics_cache

    _prime_metrics_cache()
except Exception as e:  # pragma: no cover
    logger.error(f'Failed to prime metrics disk-usage cache on startup: {e}', exc_info=True)


if demo_mode.is_demo_mode():  # pragma: no cover - startup notice only
    logger.warning(
        f"DEMO_MODE is on: visitors are signed in automatically on the read-only demo account "
        f"{demo_mode.demo_username()!r} (see docs/DEMO_MODE.md)"
    )
    if not _startup_settings['trust_proxy_headers']:
        logger.warning(
            "DEMO_MODE: reverse proxy headers are not trusted - behind a tunnel or proxy every visitor "
            "then shares the proxy's IP (sign-in throttling, trusted networks). "
            "Turn on App settings -> Network -> Reverse proxy."
        )


# Ensure schedulers are stopped when the worker exits
# (covers gunicorn workers that never reach the __main__ finally block)
def _stop_schedulers_on_exit():  # pragma: no cover
    # MQTT first, so Home Assistant gets the "offline" message before the other
    # (bounded) waits; the whole sequence must fit the container stop timeout.
    try:
        from connectors import mqtt_publisher as _mp

        _mp.stop()
    except Exception as e:
        logger.warning(f"Error stopping MQTT publisher on exit: {e}")
    try:
        from connectors import mqtt_subscriber as _ms

        _ms.stop()
    except Exception as e:
        logger.warning(f"Error stopping MQTT subscriber on exit: {e}")
    skytonight_scheduler = app.config.get('skytonight_scheduler')
    if skytonight_scheduler:
        try:
            skytonight_scheduler.stop()
        except Exception as e:  # pragma: no cover
            logger.warning(f'Error stopping SkyTonight scheduler on exit: {e}')
    cache_scheduler = app.config.get('cache_scheduler')
    if cache_scheduler:
        try:
            cache_scheduler.stop()
        except Exception as e:  # pragma: no cover
            logger.warning(f"Error stopping cache scheduler on exit: {e}")
    try:
        from utils import push_scheduler as _ps

        _ps.stop()
    except Exception as e:  # pragma: no cover
        logger.warning(f"Error stopping push scheduler on exit: {e}")


atexit.register(_stop_schedulers_on_exit)

# Handle SIGTERM explicitly so cleanup runs even when gunicorn forces a fast
# worker shutdown (atexit is not guaranteed to fire on SIGTERM in all workers).
try:
    import signal as _signal

    def _sigterm_handler(signum: int, frame: FrameType | None):  # pragma: no cover
        _stop_schedulers_on_exit()
        # Restore default handler and re-raise so gunicorn can complete its shutdown.
        _signal.signal(_signal.SIGTERM, _signal.SIG_DFL)
        os.kill(os.getpid(), _signal.SIGTERM)

    _signal.signal(_signal.SIGTERM, _sigterm_handler)
except Exception:  # pragma: no cover
    pass  # Signal registration is best-effort (e.g. not the main thread)

# (moved cache scheduler startup above; this block is intentionally empty)

# ============================================================

if __name__ == '__main__':  # pragma: no cover
    # Running directly with Flask development server
    in_debug_mode = os.environ.get('FLASK_DEBUG') == '1'

    try:
        # Run Flask app
        app.run(host='0.0.0.0', port=5000, debug=in_debug_mode, use_reloader=in_debug_mode)
    finally:
        # Ensure scheduler stops gracefully on shutdown
        skytonight_scheduler = app.config.get('skytonight_scheduler')
        if skytonight_scheduler:
            skytonight_scheduler.stop()
            logger.info('SkyTonight scheduler stopped.')

            skytonight_lock_file = app.config.get('skytonight_scheduler_lock_file')
            if skytonight_lock_file:
                try:
                    skytonight_lock_file.close()
                    os.unlink(get_skytonight_scheduler_lock_file())
                    logger.info('SkyTonight scheduler lock file cleaned up.')
                except Exception as e:
                    logger.warning(f'Failed to clean up SkyTonight lock file: {e}')

        scheduler = app.config.get('scheduler')
        if scheduler:
            scheduler.stop()
            logger.info("Scheduler stopped.")

            # Clean up lock file if we have it
            lock_file = app.config.get('scheduler_lock_file')
            if lock_file:
                try:
                    lock_file.close()
                    os.unlink(os.path.join(DATA_DIR_CACHE, 'scheduler.lock'))
                    logger.info("Scheduler lock file cleaned up.")
                except Exception as e:
                    logger.warning(f"Failed to clean up lock file: {e}")

        cache_scheduler = app.config.get('cache_scheduler')
        if cache_scheduler:
            cache_scheduler.stop()
            logger.info("Cache scheduler stopped.")
