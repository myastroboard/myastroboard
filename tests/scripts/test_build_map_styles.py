"""Tests for scripts/build_map_styles.py: localized and night vision basemap styles."""

import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

_SPEC = importlib.util.spec_from_file_location('build_map_styles', ROOT / 'scripts' / 'build_map_styles.py')
build_map_styles = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(build_map_styles)

PNG = build_map_styles._PNG_SIGNATURE
SPRITE_INDEX = b'{"icon-bus": {}}\n'
SPRITES = {'.json': SPRITE_INDEX, '.png': PNG + b'1x', '@2x.json': SPRITE_INDEX, '@2x.png': PNG + b'2x'}
SPRITE_URL = 'https://myastroboard.invalid/static/map-styles/sprites/base?v=1'


def _style():
    """A small VersaTiles-shaped style."""
    return {
        'version': 8,
        'name': 'versatiles-eclipse',
        'sources': {
            'versatiles-shortbread': {
                'type': 'vector',
                'url': 'https://tiles.versatiles.org/tiles/osm.json',
                'tiles': ['https://tiles.versatiles.org/tiles/osm/{z}/{x}/{y}'],
            }
        },
        'glyphs': 'https://tiles.versatiles.org/assets/glyphs/{fontstack}/{range}.pbf',
        'sprite': [{'id': 'base', 'url': 'https://tiles.versatiles.org/assets/sprites/base'}],
        'sky': {'sky-color': '#0000ff'},
        'layers': [
            {'id': 'background', 'type': 'background', 'paint': {'background-color': '#ffffff'}},
            {
                'id': 'water',
                'type': 'fill',
                'paint': {
                    'fill-color': ['interpolate', ['linear'], ['zoom'], 5, 'rgb(0,0,0)', 10, 'hsla(0,0%,100%,0.5)'],
                    'fill-pattern': 'hatch',
                    'fill-opacity': 0.8,
                },
            },
            {'id': 'label-place-town', 'type': 'symbol', 'minzoom': 9, 'layout': {}},
            {'id': 'label-place-village', 'type': 'symbol', 'minzoom': 11},
            {'id': 'empty-paint', 'type': 'line', 'paint': {}},
            {'id': 'road', 'type': 'line', 'paint': {'line-color': {'stops': [[5, '#000']]}, 'line-width': 2}},
        ],
    }


@pytest.mark.unit
def test_localize_points_every_url_at_this_server():
    """Tiles, glyphs and sprites go through the placeholder origin; town and village labels show earlier."""
    style = build_map_styles.localize(_style(), 'dark', SPRITE_URL)
    source = style['sources']['versatiles-shortbread']
    assert source['tiles'] == [build_map_styles.TILES_URL]
    assert 'url' not in source
    assert source['attribution'] == build_map_styles.ATTRIBUTION
    assert style['glyphs'] == build_map_styles.GLYPHS_URL
    assert style['sprite'] == [{'id': 'base', 'url': SPRITE_URL}]
    assert 'sky' not in style
    assert style['name'] == 'MyAstroBoard dark'
    minzooms = {layer['id']: layer.get('minzoom') for layer in style['layers']}
    assert minzooms['label-place-town'] == 8
    assert minzooms['label-place-village'] == 10
    assert 'versatiles.org' not in json.dumps(style)


@pytest.mark.unit
def test_localize_rejects_unexpected_sources():
    """A style with another tile source would leak requests to a third party, so it is refused."""
    style = _style()
    style['sources']['other'] = {'type': 'raster'}
    with pytest.raises(ValueError, match='Unexpected sources in the light style'):
        build_map_styles.localize(style, 'light', SPRITE_URL)


@pytest.mark.unit
def test_localize_never_delays_a_label():
    """A label the published style already shows earlier keeps its own zoom level."""
    style = _style()
    town = next(layer for layer in style['layers'] if layer['id'] == 'label-place-town')
    village = next(layer for layer in style['layers'] if layer['id'] == 'label-place-village')
    town['minzoom'] = 7
    del village['minzoom']
    build_map_styles.localize(style, 'light', SPRITE_URL)
    assert town['minzoom'] == 7
    assert village['minzoom'] == 0


@pytest.mark.unit
@pytest.mark.parametrize(
    'sprite',
    [
        [{'id': 'basics', 'url': 'https://example.org/basics'}],
        [{'id': 'base', 'url': 'https://example.org/base'}, {'id': 'extras', 'url': 'https://example.org/extras'}],
        'https://example.org/sprites',
    ],
)
def test_localize_rejects_unexpected_icon_sets(sprite):
    """A renamed or additional icon set, which the build does not save, stops it."""
    style = _style()
    style['sprite'] = sprite
    with pytest.raises(ValueError, match='Unexpected icon sets in the dark style'):
        build_map_styles.localize(style, 'dark', SPRITE_URL)


@pytest.mark.unit
@pytest.mark.parametrize('variant', ['light', 'dark', 'red'])
def test_committed_styles_match_the_committed_icons(variant):
    """Every icon a shipped style names exists in the shipped icon set, and its URL carries that set's digest."""
    folder = ROOT / 'static' / 'map-styles'
    files = {
        suffix: (folder / 'sprites' / f'{build_map_styles.SPRITE_ID}{suffix}').read_bytes()
        for suffix in build_map_styles.SPRITE_SUFFIXES
    }
    raw = (folder / f'{variant}.json').read_text(encoding='utf-8')
    style = json.loads(raw)
    assert style['sprite'] == [{'id': build_map_styles.SPRITE_ID, 'url': build_map_styles.sprite_url(files)}]
    assert set(re.findall(r'"([a-z]+):(?:icon|marking|pattern)-', raw)) == {build_map_styles.SPRITE_ID}
    assert len(build_map_styles.icon_names(style['layers'])) > 50
    build_map_styles.check_icons(style, variant, files)


@pytest.mark.unit
def test_icon_names_are_found_inside_expressions():
    """Icons are read from plain values and nested expressions; other sets and plain text are ignored."""
    layers = [
        {'layout': {'icon-image': 'base:icon-bus'}},
        {'layout': {'icon-image': ['match', ['get', 'kind'], 'bar', 'base:icon-bar', ['concat', 'base:icon-pub']]}},
        {'id': 'base', 'filter': ['==', 'a', 1], 'layout': {'icon-image': 'other:icon-cafe'}},
    ]
    assert build_map_styles.icon_names(layers) == {'icon-bus', 'icon-bar', 'icon-pub'}


@pytest.mark.unit
def test_check_icons_rejects_an_icon_the_set_does_not_hold():
    """A style naming an icon absent from the icon set stops the build instead of leaving a blank on the map."""
    style = {'layers': [{'layout': {'icon-image': 'base:icon-bus'}}]}
    build_map_styles.check_icons(style, 'light', SPRITES)
    style['layers'].append({'layout': {'icon-image': 'base:icon-tram'}})
    with pytest.raises(ValueError, match=r"Icons of the light style missing from the icon set: \['icon-tram'\]"):
        build_map_styles.check_icons(style, 'light', SPRITES)


@pytest.mark.unit
def test_sprite_url_follows_the_content_of_the_icon_set():
    """The URL changes with any of the four files, but not with the line endings of a Windows checkout."""
    url = build_map_styles.sprite_url(SPRITES)
    assert re.fullmatch(r'https://myastroboard\.invalid/static/map-styles/sprites/base\?v=[0-9a-f]{12}', url)
    for suffix, content in SPRITES.items():
        assert build_map_styles.sprite_url({**SPRITES, suffix: content + b' '}) != url
    assert build_map_styles.sprite_url({**SPRITES, '.json': b'{"icon-bus": {}}\r\n'}) == url


@pytest.mark.unit
@pytest.mark.parametrize(
    ('value', 'expected'),
    [
        ('#fff', (255, 255, 255, 1.0)),
        ('#f008', (255, 0, 0, 0x88 / 255)),
        ('#336699', (0x33, 0x66, 0x99, 1.0)),
        ('#33669980', (0x33, 0x66, 0x99, 0x80 / 255)),
        ('rgb(10, 20, 30)', (10.0, 20.0, 30.0, 1.0)),
        ('rgba(10,20,30,0.25)', (10.0, 20.0, 30.0, 0.25)),
        ('hsl(0, 100%, 50%)', (255.0, 0.0, 0.0, 1.0)),
        ('hsla(120,100%,50%,0.5)', (0.0, 255.0, 0.0, 0.5)),
        (' #000 ', (0, 0, 0, 1.0)),
    ],
)
def test_parse_color_reads_every_css_form(value, expected):
    """Hex (3, 4, 6, 8 digits), rgb(a) and hsl(a) all parse to 0-255 channels and an alpha."""
    assert build_map_styles.parse_color(value) == pytest.approx(expected)


@pytest.mark.unit
@pytest.mark.parametrize('value', ['red', 'interpolate', '#12', 'var(--x)'])
def test_parse_color_rejects_other_strings(value):
    """Named colors and expression operators are not parsed."""
    assert build_map_styles.parse_color(value) is None


@pytest.mark.unit
def test_to_red_keeps_brightness_and_alpha_under_the_cap():
    """White maps to the capped red, black stays black, alpha is kept; non-colors pass through."""
    assert build_map_styles.to_red('#ffffff') == 'rgba(190,19,11,1.0)'
    assert build_map_styles.to_red('rgba(0,0,0,0.5)') == 'rgba(0,0,0,0.5)'
    assert build_map_styles.to_red('linear') == 'linear'
    dim = build_map_styles.parse_color(build_map_styles.to_red('#808080'))
    assert 0 < dim[0] < build_map_styles.RED_MAX
    assert dim[1] < dim[0] * 0.2 and dim[2] < dim[0] * 0.2


@pytest.mark.unit
def test_committed_red_style_keeps_a_near_black_ground():
    """The night vision map has a very dark ground and clearly brighter place names."""
    style = json.loads((ROOT / 'static' / 'map-styles' / 'red.json').read_text(encoding='utf-8'))
    paints = {layer['id']: layer.get('paint', {}) for layer in style['layers']}
    ground = build_map_styles.parse_color(paints['background']['background-color'])
    label = build_map_styles.parse_color(paints['label-place-town']['text-color'])
    assert ground[0] <= 25
    assert 120 <= label[0] <= build_map_styles.RED_MAX


@pytest.mark.unit
def test_make_red_recolors_paint_colors_only():
    """Every *-color paint value (inside expressions too) turns red; patterns go; the source is untouched."""
    source = build_map_styles.localize(_style(), 'dark', SPRITE_URL)
    red = build_map_styles.make_red(source)
    assert red['name'] == 'MyAstroBoard red'
    assert red['layers'][0]['paint']['background-color'] == 'rgba(190,19,11,1.0)'
    water = red['layers'][1]['paint']
    assert water['fill-color'] == ['interpolate', ['linear'], ['zoom'], 5, 'rgba(0,0,0,1.0)', 10, 'rgba(190,19,11,0.5)']
    assert 'fill-pattern' not in water
    assert water['fill-opacity'] == 0.8
    assert red['layers'][5]['paint'] == {'line-color': {'stops': [[5, 'rgba(0,0,0,1.0)']]}, 'line-width': 2}
    assert source['layers'][1]['paint']['fill-pattern'] == 'hatch'
    assert source['layers'][0]['paint']['background-color'] == '#ffffff'


@pytest.mark.unit
def test_fetch_style_downloads_with_a_user_agent(monkeypatch):
    """The style is fetched from the published URL with the builder's User-Agent and a timeout."""
    calls = []

    class _Response:
        def raise_for_status(self):
            calls.append('checked')

        def json(self):
            return {'ok': True}

    def fake_get(url, headers, timeout):
        calls.append((url, headers['User-Agent'], timeout))
        return _Response()

    monkeypatch.setattr(build_map_styles.requests, 'get', fake_get)
    assert build_map_styles.fetch_style('eclipse') == {'ok': True}
    assert calls == [(f'{build_map_styles.STYLE_BASE_URL}/eclipse.json', build_map_styles.USER_AGENT, 30), 'checked']


def _serve_sprites(monkeypatch, files):
    """Answer the icon set downloads from ``files``; return the list of requested URLs."""
    calls = []

    class _Response:
        def __init__(self, content):
            self.content = content

        def raise_for_status(self):
            pass

    def fake_get(url, headers, timeout):
        assert headers['User-Agent'] == build_map_styles.USER_AGENT and timeout == 30
        calls.append(url)
        return _Response(files[url.removeprefix(f'{build_map_styles.STYLE_BASE_URL}/sprites/base')])

    monkeypatch.setattr(build_map_styles.requests, 'get', fake_get)
    return calls


@pytest.mark.unit
def test_fetch_sprites_downloads_the_four_files(monkeypatch):
    """The index and the image of the icon set are downloaded at both pixel ratios."""
    calls = _serve_sprites(monkeypatch, SPRITES)
    assert build_map_styles.fetch_sprites() == SPRITES
    assert [url.rsplit('/', 1)[1] for url in calls] == ['base.json', 'base.png', 'base@2x.json', 'base@2x.png']


@pytest.mark.unit
@pytest.mark.parametrize(
    ('suffix', 'content', 'error'),
    [
        ('@2x.png', b'<html>error</html>', 'Not a PNG image'),
        ('.json', b'<html>error</html>', None),
        ('@2x.json', b'{"icon-tram": {}}', 'do not hold the same icons'),
    ],
    ids=['image', 'index', 'mismatch'],
)
def test_fetch_sprites_rejects_unusable_files(monkeypatch, suffix, content, error):
    """An error page served as a file, or two indexes that disagree, stops the build."""
    _serve_sprites(monkeypatch, {**SPRITES, suffix: content})
    with pytest.raises(ValueError, match=error):
        build_map_styles.fetch_sprites()


@pytest.mark.unit
def test_main_writes_nothing_when_an_icon_is_missing(tmp_path, monkeypatch):
    """The styles and icons on disk stay as they were when the published ones do not match."""
    monkeypatch.setattr(build_map_styles, 'ROOT_DIR', str(tmp_path))
    monkeypatch.setattr(build_map_styles, 'OUTPUT_DIR', str(tmp_path / 'map-styles'))
    monkeypatch.setattr(build_map_styles, 'fetch_sprites', lambda: SPRITES)

    def fake_fetch(name):
        style = _style()
        style['layers'].append({'id': 'poi', 'type': 'symbol', 'layout': {'icon-image': 'base:icon-tram'}})
        return style

    monkeypatch.setattr(build_map_styles, 'fetch_style', fake_fetch)
    with pytest.raises(ValueError, match='icon-tram'):
        build_map_styles.main()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.unit
def test_main_writes_three_compact_ascii_styles_and_their_icons(tmp_path, monkeypatch, capsys):
    """main() writes light, dark and red styles as one-line ASCII JSON, and the icon set as published."""
    out_dir = tmp_path / 'map-styles'
    monkeypatch.setattr(build_map_styles, 'ROOT_DIR', str(tmp_path))
    monkeypatch.setattr(build_map_styles, 'OUTPUT_DIR', str(out_dir))
    fetched = []

    def fake_fetch(name):
        fetched.append(name)
        style = _style()
        style['layers'][0]['paint']['background-color'] = '#000000' if name == 'eclipse' else '#ffffff'
        style['metadata'] = {'note': 'caf' + chr(0xE9)}
        return style

    monkeypatch.setattr(build_map_styles, 'fetch_style', fake_fetch)
    monkeypatch.setattr(build_map_styles, 'fetch_sprites', lambda: SPRITES)
    assert build_map_styles.main() == 0
    assert fetched == ['colorful', 'eclipse']
    assert sorted(path.name for path in out_dir.iterdir()) == ['dark.json', 'light.json', 'red.json', 'sprites']
    for path in out_dir.glob('*.json'):
        raw = path.read_bytes()
        assert raw.isascii()
        assert raw.count(b'\n') == 1
        assert json.loads(raw)['sprite'][0]['url'] == build_map_styles.sprite_url(SPRITES)
    assert {path.name: path.read_bytes() for path in (out_dir / 'sprites').iterdir()} == {
        f'base{suffix}': content for suffix, content in SPRITES.items()
    }
    red = json.loads((out_dir / 'red.json').read_text(encoding='utf-8'))
    assert red['layers'][0]['paint']['background-color'] == 'rgba(0,0,0,1.0)'
    assert 'red: 6 layers' in capsys.readouterr().out
