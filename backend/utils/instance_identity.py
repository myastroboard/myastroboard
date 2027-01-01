"""The instance's own name, logo and short description, set by the admin.

An instance shared by a club or a family says whose it is: on the sign-in page, in the header, in
the browser tab and for the installed app. Nothing set means the instance looks as it always did,
and "Powered by MyAstroBoard", the footer and the About page never change.

All of it is public: the sign-in page shows it to anybody who can reach the instance. The name and
the description are plain text, escaped wherever they are shown. The logo is decoded and written
again as PNG pictures of a few fixed sizes, so what is served is never the file that was sent (an
SVG, which can carry a script, is not accepted at all).

The values come from the application settings, which a restored backup writes as it finds them:
``get_identity()`` checks them again on every read.
"""

import hashlib
import io
import os
import re
import secrets
from dataclasses import dataclass
from typing import Any

from PIL import Image

from db import settings_store
from utils import app_settings, image_decode, user_identity
from utils.constants import DATA_DIR
from utils.image_privacy import strip_image_metadata
from utils.logging_config import get_logger
from utils.uploads import complete_file, remove_quietly

logger = get_logger(__name__)

DEFAULT_NAME = 'MyAstroBoard'
INSTANCE_DIR = os.path.join(DATA_DIR, 'instance')

NAME_MAX_LENGTH = user_identity.DISPLAY_NAME_MAX_LENGTH
DESCRIPTION_MAX_LENGTH = 280
LOGO_MAX_UPLOAD_BYTES = 8 * 1024 * 1024
LOGO_EXTENSIONS = frozenset({'png', 'jpg', 'jpeg', 'webp'})

LOGO_MAX_SIDE = 512
# Square icons on a transparent background, for the browser tab and the installed app
_ICON_SIZES = (32, 192, 512)
# iOS and the maskable icons of Android fill what is transparent themselves (in black): these
# have the background of the app, and a margin because their edges are cut off.
_BACKGROUND = (0x0B, 0x12, 0x20)
_APPLE_ICON, _APPLE_ICON_SIZE, _APPLE_ICON_ROOM = 'icon-apple', 180, 0.82
_MASKABLE_ICON, _MASKABLE_ICON_SIZE, _MASKABLE_ICON_ROOM = 'icon-maskable', 512, 0.6

LOGO_VARIANTS = ('logo', *(f'icon-{size}' for size in _ICON_SIZES), _APPLE_ICON, _MASKABLE_ICON)

_LOGO_VERSION = re.compile(r'[0-9a-f]{16}')
# The end of the file name of each picture: a name that comes from an address is looked up, never used
_LOGO_FILE_ENDINGS = {variant: f'_{variant}.png' for variant in LOGO_VARIANTS}


class IdentityError(ValueError):
    """A rejected change; ``key`` is the i18n key of the message shown to the admin."""

    def __init__(self, message: str, key: str):
        super().__init__(message)
        self.key = key


@dataclass(frozen=True)
class InstanceIdentity:
    """What the pages show. ``logo`` is the version of the current logo, '' without one."""

    name: str = DEFAULT_NAME
    description: str = ''
    logo: str = ''

    @property
    def is_custom(self) -> bool:
        return self.name != DEFAULT_NAME or bool(self.logo)

    @property
    def version(self) -> str:
        """Changes with the name or the logo, so that the manifest is fetched again."""
        return hashlib.sha256(f'{self.name}\n{self.logo}'.encode()).hexdigest()[:12] if self.is_custom else ''

    def logo_path(self, variant: str = 'logo') -> str | None:
        """Address of a logo picture under the root of the app, None without a logo."""
        return f'/instance/{variant}.png?v={self.logo}' if self.logo else None


# --- Text ----------------------------------------------------------------------------------


def normalize_name(value: Any) -> str:
    """The name as it is stored, '' when there is none. Raises ``IdentityError``."""
    try:
        name = user_identity.normalize_display_name(value)
    except user_identity.ProfileError as error:
        if error.key.endswith('_length'):
            raise IdentityError('The name is too long', 'settings.instance_name_too_long') from error
        raise IdentityError('The name contains invalid characters', 'settings.instance_name_invalid') from error
    if name and not user_identity.name_key(name):
        raise IdentityError('The name shows nothing', 'settings.instance_name_invalid')
    return name or ''


def normalize_description(value: Any) -> str:
    """The description, line breaks kept. Raises ``IdentityError``."""
    if value is not None and not isinstance(value, str):
        raise IdentityError('The description must be text', 'settings.instance_description_too_long')
    text = user_identity.clean_multiline_text(value or '')
    if len(text) > DESCRIPTION_MAX_LENGTH:
        raise IdentityError('The description is too long', 'settings.instance_description_too_long')
    return text


def _valid_or_empty(normalize: Any, value: Any) -> str:
    try:
        return normalize(value)
    except IdentityError:
        return ''


def get_identity() -> InstanceIdentity:
    """The identity to show. A value that is not valid, or a logo without its file, counts as unset."""
    settings = app_settings.get_app_settings()
    logo = settings.get('instance_logo')
    if not isinstance(logo, str) or logo_file(logo) is None:
        logo = ''
    return InstanceIdentity(
        name=_valid_or_empty(normalize_name, settings.get('instance_name')) or DEFAULT_NAME,
        description=_valid_or_empty(normalize_description, settings.get('instance_description')),
        logo=logo,
    )


# --- Logo ----------------------------------------------------------------------------------


def _logo_file_path(version: str, variant: str) -> str | None:
    """Where a picture of the logo is stored; None for a name that is not one of ours."""
    ending = _LOGO_FILE_ENDINGS.get(variant)
    if ending is None or not _LOGO_VERSION.fullmatch(version):
        return None
    return os.path.join(INSTANCE_DIR, f'{version}{ending}')


def logo_file(version: str, variant: str = 'logo') -> str | None:
    """Path of a stored picture of the logo, None when there is none."""
    path = _logo_file_path(version, variant)
    return path if path and os.path.isfile(path) else None


def _on_square(logo: Image.Image, size: int, room: float = 1.0, background: tuple[int, int, int] | None = None):
    """The whole logo centred on a square, taking up ``room`` of its side."""
    ratio = size * room / max(logo.size)
    resized = logo.resize(
        (max(1, round(logo.width * ratio)), max(1, round(logo.height * ratio))), Image.Resampling.LANCZOS
    )
    square = Image.new('RGBA', (size, size), (*background, 255) if background else (0, 0, 0, 0))
    square.alpha_composite(resized, ((size - resized.width) // 2, (size - resized.height) // 2))
    return square.convert('RGB') if background else square


def process_logo(data: bytes) -> dict[str, bytes]:
    """The PNG pictures made from an uploaded logo, by variant. Raises ``IdentityError``."""
    if not data:
        raise IdentityError('Empty file', 'settings.instance_logo_invalid')
    if len(data) > LOGO_MAX_UPLOAD_BYTES:
        raise IdentityError('The logo is too large', 'settings.instance_logo_too_large')
    try:
        logo = image_decode.fit_inside(strip_image_metadata(data), LOGO_MAX_SIDE, alpha=True).convert('RGBA')
    except image_decode.PictureTooLargeError as error:
        raise IdentityError('The logo is too large', 'settings.instance_logo_too_large') from error
    except Exception as error:
        raise IdentityError(f'Not a readable picture: {error}', 'settings.instance_logo_invalid') from error

    pictures = {
        'logo': logo,
        **{f'icon-{size}': _on_square(logo, size) for size in _ICON_SIZES},
        _APPLE_ICON: _on_square(logo, _APPLE_ICON_SIZE, _APPLE_ICON_ROOM, _BACKGROUND),
        _MASKABLE_ICON: _on_square(logo, _MASKABLE_ICON_SIZE, _MASKABLE_ICON_ROOM, _BACKGROUND),
    }
    encoded: dict[str, bytes] = {}
    for variant, picture in pictures.items():
        output = io.BytesIO()
        picture.save(output, format='PNG', optimize=True)
        encoded[variant] = output.getvalue()
    return encoded


def _remove_logo_files(version: Any) -> None:
    for variant in LOGO_VARIANTS:
        path = logo_file(version, variant) if isinstance(version, str) else None
        if path:
            remove_quietly(path)


def _replace_logo_setting(version: str) -> Any:
    """Store the version of the logo and nothing else; return the previous one."""

    def _swap(current: Any) -> tuple[dict[str, Any], Any]:
        settings = dict(current) if isinstance(current, dict) else {}
        previous = settings.get('instance_logo')
        settings['instance_logo'] = version
        return settings, previous

    return settings_store.modify_setting(app_settings.APP_SETTINGS_KEY, _swap)


def set_logo(data: bytes) -> str:
    """Replace the logo with an uploaded picture; return its version. Raises ``IdentityError``."""
    pictures = process_logo(data)
    version = secrets.token_hex(8)
    os.makedirs(INSTANCE_DIR, exist_ok=True)
    try:
        for variant, content in pictures.items():
            path = _logo_file_path(version, variant)
            if path is None:  # pragma: no cover - both parts of the name are made here
                raise ValueError(f'Unknown logo picture: {variant}')
            with complete_file(path) as handle:
                handle.write(content)
        previous = _replace_logo_setting(version)
    except BaseException:
        _remove_logo_files(version)
        raise
    _remove_logo_files(previous)
    return version


def remove_logo() -> None:
    """Go back to the MyAstroBoard logo."""
    _remove_logo_files(_replace_logo_setting(''))


# --- Installed app and notifications -------------------------------------------------------------------------


def notification_icon() -> str:
    """The picture shown with the notifications of this instance."""
    return get_identity().logo_path('icon-192') or '/static/ico/android/launchericon-192x192.png'


def personalize_manifest(manifest: dict[str, Any], identity: InstanceIdentity) -> dict[str, Any]:
    """The web app manifest under the name and logo of the instance."""
    personalized = {**manifest, 'name': identity.name, 'short_name': identity.name}
    if identity.logo:
        icons = [(f'icon-{size}', size, 'any') for size in (192, 512)]
        icons.append((_MASKABLE_ICON, _MASKABLE_ICON_SIZE, 'maskable'))
        personalized['icons'] = [
            {'src': identity.logo_path(variant), 'sizes': f'{size}x{size}', 'type': 'image/png', 'purpose': purpose}
            for variant, size, purpose in icons
        ]
    return personalized
