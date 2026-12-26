"""Build the vector basemap styles and their icons, served from static/map-styles/.

Downloads the VersaTiles styles published by the OpenStreetMap Foundation for its
Shortbread vector tiles (CC0, https://vector.openstreetmap.org/styles/shortbread/)
and writes three styles for the Leaflet maps:

- light.json: VersaTiles Colorful
- dark.json:  VersaTiles Eclipse
- red.json:   Eclipse recoloured to dim reds only, for the night vision theme

The styles name each icon, and the publisher renames icons between releases, so the icon
set (CC0 too) is saved next to the styles, in static/map-styles/sprites/: the two always
come from the same build.

Every URL in the styles is rewritten under a placeholder origin, which static/js/utils.js
swaps for the real origin at runtime, so the browser never contacts a third party: tiles
and glyphs point at the server's own /api/map-tiles proxy, sprites at the saved icon set.

Run again after a Shortbread major version (the tile URL embeds the version) or to pick up
style fixes, then bump _MAP_STYLES_VERSION in static/js/utils.js:

    python scripts/build_map_styles.py
"""

from __future__ import annotations

import colorsys
import hashlib
import json
import os
import re
import sys
from typing import Any

import requests

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTPUT_DIR = os.path.join(ROOT_DIR, 'static', 'map-styles')
SPRITES_DIR_NAME = 'sprites'

STYLE_BASE_URL = 'https://vector.openstreetmap.org/styles/shortbread'
SOURCE_STYLES = {'light': 'colorful', 'dark': 'eclipse'}
RED_BASE = 'dark'

# Must match _MAP_STYLE_ORIGIN in static/js/utils.js and the routes in backend/blueprints/misc.py
PLACEHOLDER_ORIGIN = 'https://myastroboard.invalid'
TILES_URL = f'{PLACEHOLDER_ORIGIN}/api/map-tiles/vector/{{z}}/{{x}}/{{y}}.mvt'
GLYPHS_URL = f'{PLACEHOLDER_ORIGIN}/api/map-tiles/fonts/{{fontstack}}/{{range}}.pbf'
# The icon set the styles draw from: an index and an image, for standard and high density screens
SPRITE_ID = 'base'
SPRITE_SUFFIXES = ('.json', '.png', '@2x.json', '@2x.png')
_PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'

ATTRIBUTION = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
USER_AGENT = 'MyAstroBoard style builder (+https://github.com/myastroboard/myastroboard)'

# Brightest red the night vision style may use, and the green/blue share kept to soften it
RED_MAX = 190
# Contrast of the conversion: Eclipse draws light labels on a dark grey ground, and this keeps the
# labels bright while bringing the ground down to a near-black red (about 18 out of 255)
RED_GAMMA = 1.25
RED_GREEN_RATIO = 0.10
RED_BLUE_RATIO = 0.06

# Place labels start at these zoom levels at the latest: the minimaps (location cards, picture
# and session locations) show a whole area at MapLibre zoom 8, where regions and cities alone
# leave too few landmarks to recognise a site.
LABEL_MINZOOM = {'label-place-town': 8, 'label-place-village': 10}

_COLOR_RE = re.compile(r'^(rgba?|hsla?)\(([^)]*)\)$|^#([0-9a-fA-F]{3,8})$')


def fetch_style(name: str) -> dict[str, Any]:
    """Download one published style."""
    resp = requests.get(f'{STYLE_BASE_URL}/{name}.json', headers={'User-Agent': USER_AGENT}, timeout=30)
    resp.raise_for_status()
    return resp.json()


def fetch_sprites() -> dict[str, bytes]:
    """Download the icon set as {suffix: content}, refusing anything but two indexes and two images."""
    files: dict[str, bytes] = {}
    for suffix in SPRITE_SUFFIXES:
        url = f'{STYLE_BASE_URL}/sprites/{SPRITE_ID}{suffix}'
        resp = requests.get(url, headers={'User-Agent': USER_AGENT}, timeout=30)
        resp.raise_for_status()
        if suffix.endswith('.png') and not resp.content.startswith(_PNG_SIGNATURE):
            raise ValueError(f'Not a PNG image: {url}')
        files[suffix] = resp.content
    if set(json.loads(files['.json'])) != set(json.loads(files['@2x.json'])):
        raise ValueError('The standard and high density icon sets do not hold the same icons')
    return files


def sprite_url(files: dict[str, bytes]) -> str:
    """URL of the saved icon set. It carries a digest of the files, so a browser that cached the
    previous set never pairs it with new styles; MapLibre inserts each suffix before the query."""
    digest = hashlib.sha256()
    for suffix in SPRITE_SUFFIXES:
        content = files[suffix]
        # Git may check the text files out with CRLF line endings
        digest.update(content if suffix.endswith('.png') else content.replace(b'\r\n', b'\n'))
    version = digest.hexdigest()[:12]
    return f'{PLACEHOLDER_ORIGIN}/static/map-styles/{SPRITES_DIR_NAME}/{SPRITE_ID}?v={version}'


def icon_names(node: Any) -> set[str]:
    """Names, without the set prefix, of every icon a style (or a part of it) draws."""
    if isinstance(node, str):
        prefix, _, icon = node.partition(':')
        return {icon} if prefix == SPRITE_ID and icon else set()
    if isinstance(node, dict):
        node = list(node.values())
    if isinstance(node, list):
        return set().union(*(icon_names(item) for item in node))
    return set()


def check_icons(style: dict[str, Any], name: str, files: dict[str, bytes]) -> None:
    """Refuse a style that names an icon missing from the icon set: it would be blank on the map."""
    missing = icon_names(style['layers']) - set(json.loads(files['.json']))
    if missing:
        raise ValueError(f'Icons of the {name} style missing from the icon set: {sorted(missing)}')


def localize(style: dict[str, Any], name: str, sprites: str) -> dict[str, Any]:
    """Point every external URL of a style at this server (``sprites``: the saved icon set's URL)
    and apply LABEL_MINZOOM."""
    if set(style['sources']) != {'versatiles-shortbread'}:
        raise ValueError(f'Unexpected sources in the {name} style: {sorted(style["sources"])}')
    # A string is the older form of a single, unnamed icon set
    published = style['sprite'] if isinstance(style['sprite'], list) else [{'id': 'default'}]
    sprite_ids = [sprite['id'] for sprite in published]
    if sprite_ids != [SPRITE_ID]:
        raise ValueError(f'Unexpected icon sets in the {name} style: {sprite_ids}')
    source = style['sources']['versatiles-shortbread']
    source['tiles'] = [TILES_URL]
    source['attribution'] = ATTRIBUTION
    source.pop('url', None)
    style['glyphs'] = GLYPHS_URL
    style['sprite'] = [{'id': SPRITE_ID, 'url': sprites}]
    # Only drawn on a tilted map, which Leaflet never shows, and make_red() would leave it blue
    style.pop('sky', None)
    style['name'] = f'MyAstroBoard {name}'
    for layer in style['layers']:
        if layer['id'] in LABEL_MINZOOM:
            layer['minzoom'] = min(layer.get('minzoom', 0), LABEL_MINZOOM[layer['id']])
    return style


def parse_color(value: str) -> tuple[float, float, float, float] | None:
    """Parse a CSS color used by the styles into (r, g, b, a) with r, g, b in 0-255."""
    match = _COLOR_RE.match(value.strip())
    if not match:
        return None
    func, args, hex_digits = match.groups()
    if hex_digits:
        digits = hex_digits if len(hex_digits) > 4 else ''.join(c * 2 for c in hex_digits)
        r, g, b = (int(digits[i : i + 2], 16) for i in (0, 2, 4))
        a = int(digits[6:8], 16) / 255 if len(digits) == 8 else 1.0
        return r, g, b, a
    parts = [p.strip() for p in args.split(',')]
    a = float(parts[3]) if len(parts) == 4 else 1.0
    if func.startswith('rgb'):
        r, g, b = (float(p) for p in parts[:3])
        return r, g, b, a
    h = float(parts[0]) / 360
    s = float(parts[1].rstrip('%')) / 100
    lightness = float(parts[2].rstrip('%')) / 100
    r, g, b = colorsys.hls_to_rgb(h, lightness, s)
    return r * 255, g * 255, b * 255, a


def to_red(value: str) -> str:
    """Map a color to a red that follows its perceived brightness, dimmed for night vision."""
    parsed = parse_color(value)
    if parsed is None:
        return value
    r, g, b, a = parsed
    luminance = (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255
    red = RED_MAX * luminance**RED_GAMMA
    return f'rgba({round(red)},{round(red * RED_GREEN_RATIO)},{round(red * RED_BLUE_RATIO)},{round(a, 3)})'


def _recolor(node: Any) -> Any:
    if isinstance(node, str):
        return to_red(node)
    if isinstance(node, list):
        return [_recolor(item) for item in node]
    if isinstance(node, dict):
        return {key: _recolor(value) for key, value in node.items()}
    return node


def make_red(style: dict[str, Any]) -> dict[str, Any]:
    """Recolor every paint color of a style to reds; drop the colored (non-SDF) fill patterns."""
    red = json.loads(json.dumps(style))
    for layer in red['layers']:
        paint = layer.get('paint')
        if not paint:
            continue
        paint.pop('fill-pattern', None)
        for key in list(paint):
            if key.endswith('-color'):
                paint[key] = _recolor(paint[key])
    red['name'] = 'MyAstroBoard red'
    return red


def write_style(variant: str, style: dict[str, Any]) -> str:
    path = os.path.join(OUTPUT_DIR, f'{variant}.json')
    with open(path, 'w', encoding='utf-8', newline='\n') as fh:
        json.dump(style, fh, ensure_ascii=True, separators=(',', ':'))
        fh.write('\n')
    return path


def write_sprites(files: dict[str, bytes]) -> str:
    folder = os.path.join(OUTPUT_DIR, SPRITES_DIR_NAME)
    os.makedirs(folder, exist_ok=True)
    for suffix, content in files.items():
        with open(os.path.join(folder, SPRITE_ID + suffix), 'wb') as fh:
            fh.write(content)
    return folder


def main() -> int:
    # Everything is downloaded and checked before the first file is written
    sprites = fetch_sprites()
    styles = {}
    for variant, name in SOURCE_STYLES.items():
        style = localize(fetch_style(name), variant, sprite_url(sprites))
        check_icons(style, variant, sprites)
        styles[variant] = style
    styles['red'] = make_red(styles[RED_BASE])

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    folder = write_sprites(sprites)
    print(f'icons: {len(json.loads(sprites[".json"]))} -> {os.path.relpath(folder, ROOT_DIR)}')
    for variant, style in styles.items():
        path = write_style(variant, style)
        print(f'{variant}: {len(style["layers"])} layers -> {os.path.relpath(path, ROOT_DIR)}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
