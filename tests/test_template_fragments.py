"""Guard: the fragments of the main page stay whole, findable and used.

templates/index.html keeps the head, the navigation, the footer and the scripts, and includes one
fragment per main tab (templates/tabs/) and per modal (templates/modals/). The sub-tabs of My settings
and App settings have their own, in tabs/my_settings/ and tabs/parameters/.
"""

import re
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

import pytest

TEMPLATES_DIR = Path(__file__).resolve().parents[1] / 'templates'
FRAGMENTS = sorted(
    path.relative_to(TEMPLATES_DIR).as_posix()
    for folder in ('tabs', 'modals')
    for path in (TEMPLATES_DIR / folder).rglob('*.html')
)

_BOM = chr(0xFEFF)
_JINJA = re.compile(r'\{%.*?%\}|\{\{.*?\}\}|\{#.*?#\}', re.S)
_INCLUDE = re.compile(r'\{%-?\s*include\s+"((?:tabs|modals)/[^"]+)"')
_VOID_TAGS = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'source', 'track', 'wbr'}


class _Outline(HTMLParser):
    """The ids of the elements at the top level, the elements left open, and the stray closing tags."""

    def __init__(self):
        super().__init__()
        self.root_ids = []
        self.open_tags = []
        self.stray_tags = []

    def handle_starttag(self, tag, attrs):
        if not self.open_tags:
            self.root_ids.append(dict(attrs).get('id'))
        if tag not in _VOID_TAGS:
            self.open_tags.append(tag)

    def handle_endtag(self, tag):
        if tag in _VOID_TAGS:
            return
        if self.open_tags and self.open_tags[-1] == tag:
            self.open_tags.pop()
        else:
            self.stray_tags.append(f'</{tag}> on line {self.getpos()[0]}')


def _outline(text):
    outline = _Outline()
    outline.feed(_JINJA.sub('', text))
    outline.close()
    return outline


@pytest.mark.unit
@pytest.mark.parametrize('name', FRAGMENTS)
def test_a_fragment_is_one_whole_element_named_after_its_file(name):
    """Each fragment closes all it opens, and holds the one tab, sub-tab or modal its file is named after."""
    text = (TEMPLATES_DIR / name).read_text(encoding='utf-8')
    outline = _outline(text)
    assert not outline.stray_tags and not outline.open_tags
    assert [re.sub('-(tab|subtab|modal)$', '', str(i)).replace('-', '_') for i in outline.root_ids] == [Path(name).stem]
    # It would be sent in the middle of the page
    assert _BOM not in text


@pytest.mark.unit
def test_every_fragment_is_included_once():
    """No fragment is left out of the page, or in it twice (its ids would be too)."""
    included = Counter(
        name for path in TEMPLATES_DIR.rglob('*.html') for name in _INCLUDE.findall(path.read_text(encoding='utf-8'))
    )
    assert included == Counter(FRAGMENTS)


@pytest.mark.unit
def test_the_outline_sees_a_broken_fragment():
    """The check notices an element left open, a stray closing tag and a second top-level element."""
    assert _outline('<div id="a-tab"><p>x</p>').open_tags == ['div']
    assert _outline('<div id="a-tab"></div></div>').stray_tags == ['</div> on line 1']
    assert _outline('<div id="a-tab"><br></div><p id="b"></p>').root_ids == ['a-tab', 'b']
