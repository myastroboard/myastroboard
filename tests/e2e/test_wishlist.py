"""Browser end-to-end tests of the Wishlist sub-tab (wishlist.js)."""

import pytest

pytestmark = pytest.mark.e2e


def _wish(item_id, name, captured):
    return {
        'id': item_id,
        'name': name,
        'captured': captured,
        'type': 'Open Cluster',
        'constellation': 'Taurus',
        'placed': True,
        'moving': False,
        'observable_hours_next': 7.0,
        'best_month': 1,
        'priority': 'normal',
        'notes': 'A note',
    }


WISHLIST = {
    'items': [_wish('1', 'Pleiades', False), _wish('2', 'NGC 1039', True)],
    'progress': {'captured': 1, 'total': 2},
    'max_items': 100,
    'location_name': 'Paris',
    'visibility_included': True,
}

# Contrast ratio of each text and icon of the rows, every opacity and translucent layer applied,
# over a mid grey: the page behind the panel is a gradient, which has no single colour
CONTRASTS = """() => {
    const context = document.createElement('canvas').getContext('2d', { willReadFrequently: true });
    const parse = colour => {
        context.clearRect(0, 0, 1, 1);
        context.fillStyle = colour;
        context.fillRect(0, 0, 1, 1);
        const [r, g, b, a] = context.getImageData(0, 0, 1, 1).data;
        return [r, g, b, a / 255];
    };
    const over = (top, under) => [0, 1, 2].map(i => top[i] * top[3] + under[i] * (1 - top[3]));
    const luminance = colour => {
        const [r, g, b] = colour.map(v => v / 255).map(v => v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
        return 0.2126 * r + 0.7152 * g + 0.0722 * b;
    };
    const hasText = el => el.matches('i.bi') || [...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim());
    return [...document.querySelectorAll('.wishlist-item-row *')]
        .filter(el => el.tagName !== 'OPTION' && hasText(el))
        .map(el => {
            const chain = [];
            for (let node = el; !node.matches('#wishlist-display'); node = node.parentElement) chain.unshift(node);
            let background = [128, 128, 128];
            let opacity = 1;
            chain.forEach(node => {
                const style = getComputedStyle(node);
                opacity *= Number(style.opacity);
                background = over(parse(style.backgroundColor), background);
            });
            const colour = parse(getComputedStyle(el).color);
            colour[3] *= opacity;
            const [low, high] = [luminance(over(colour, background)), luminance(background)].sort((a, b) => a - b);
            return { element: `${el.parentElement.className} > ${el.className}`, ratio: (high + 0.05) / (low + 0.05) };
        });
}"""


@pytest.mark.parametrize('theme', ['light', 'dark', 'red'])
def test_every_wish_is_readable(logged_in_page, theme):
    """Names, badges, visibility and buttons keep a contrast of 4.5, for a captured object too."""
    page = logged_in_page
    page.route('**/api/wishlist?*', lambda route: route.fulfill(json=WISHLIST))
    # No transition: the colours are read as soon as the theme changes
    page.add_style_tag(content='* { transition: none !important; animation: none !important; }')
    page.evaluate("theme => document.documentElement.setAttribute('data-theme', theme)", theme)
    page.evaluate("() => { switchMainTab('astrodex'); switchSubTab('astrodex', 'wishlist'); }")
    page.wait_for_selector('.wishlist-item-captured')

    contrasts = page.evaluate(CONTRASTS)
    assert contrasts
    assert [entry for entry in contrasts if entry['ratio'] < 4.5] == []
