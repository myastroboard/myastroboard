"""Browser end-to-end tests for the SkyTonight sky map.

The map is drawn by Plotly in the browser, out of reach of a Python test. What matters here is that
it stays readable with a real night, which has thousands of targets: a limited number of marks, and
the path of one target only.
"""

import pytest

pytestmark = pytest.mark.e2e

SAMPLES = 5
TIMES = [
    '2026-12-01T20:00:00',
    '2026-12-01T20:30:00',
    '2026-12-01T21:00:00',
    '2026-12-01T21:30:00',
    '2026-12-01T22:00:00',
]
TYPES = ['Galaxy', 'Emission Nebula', 'Open Cluster', 'Star']


def _target(rank, **values):
    return {
        'id': f'target-{rank}',
        'n': rank,
        'name': f'NGC {rank}',
        'type': TYPES[rank % len(TYPES)],
        'category': 'deep_sky',
        'score': round(0.99 - rank * 0.001, 4),
        'constellation': 'Cygnus' if rank % 2 else 'Lyra',
        'messier': rank == 3,
        'alt': [40 + rank % 40] * SAMPLES,
        'az': [(rank * 7 + step * 5) % 360 for step in range(SAMPLES)],
        **values,
    }


def _night(**values):
    moon = _target(201, id='body-moon', name='Moon', type='Moon', category='bodies', score=0.2, constellation='')
    return {
        'targets': [*[_target(rank) for rank in range(1, 201)], moon],
        'times_utc': TIMES,
        'timezone': 'UTC',
        'constraints': {'altitude_constraint_min': 30, 'horizon_profile': []},
        **values,
    }


@pytest.fixture
def open_map(logged_in_page):
    """Open the sky map on a given answer of the server."""

    def _open(night):
        page = logged_in_page
        page.route('**/api/skytonight/skymap*', lambda route: route.fulfill(json=night))
        page.click('.main-tab-btn[data-tab="skytonight"]')
        page.click('.sub-tab-btn[data-subtab="skytonight-plot"]')
        page.wait_for_selector('.sky-map-plotly .polar', timeout=30000)
        return page

    return _open


def _mark_ids(page):
    """Ids of the targets that have a mark on the map."""
    return page.evaluate(
        "() => document.querySelector('.sky-map-plotly').data.flatMap(trace => trace.customdata || [])"
    )


def _paths(page):
    """Number of targets whose path is drawn (a path is two lines: the glow and the line)."""
    return page.evaluate(
        "() => document.querySelector('.sky-map-plotly').data.filter(t => t.mode === 'lines' && !t.fill).length / 2"
    )


def test_map_shows_the_best_targets_and_one_path(open_map):
    """A night of 200 targets opens on the best 50, the Moon as a landmark, and a single path."""
    page = open_map(_night())
    marks = _mark_ids(page)
    assert len(marks) == 51
    assert 'body-moon' in marks, 'the Moon stays although its score is under the minimum'
    assert 'target-50' in marks and 'target-51' not in marks
    assert _paths(page) == 1
    assert page.locator('.sky-map-legend tbody tr').count() == 51


def test_limit_and_filters_change_the_marks(open_map):
    """'All' shows every target; a constellation or Messier narrows the map down."""
    page = open_map(_night())
    page.locator('.sky-map-limits button').last.click()
    assert len(_mark_ids(page)) == 201

    page.locator('.sky-map-constellations summary').click()
    page.locator('.sky-map-constellation-filter button').first.click()
    assert len(_mark_ids(page)) == 100
    page.locator('.sky-map-constellation-filter button').first.click()

    page.get_by_role('button', name='Messier').click()
    assert sorted(_mark_ids(page)) == ['target-3']


def test_selecting_a_row_draws_its_path(open_map):
    """A row of the table selects its target: the details follow, and there is still one path."""
    page = open_map(_night())
    page.locator('.sky-map-legend tbody tr[data-target-id="target-7"] .sky-map-name').click()
    assert page.locator('.sky-map-detail strong').inner_text() == 'NGC 7'
    assert _paths(page) == 1


def test_time_slider_moves_the_sky(open_map):
    """The marks follow the slider, from the first sample to the last one."""
    page = open_map(_night())
    azimuth = (
        "() => { const trace = document.querySelector('.sky-map-plotly').data"
        ".find(t => (t.customdata || []).includes('target-1'));"
        " return trace.theta[trace.customdata.indexOf('target-1')]; }"
    )
    slider = page.locator('.sky-map-time input')
    for position, expected in (('0', 7), (slider.get_attribute('max'), 27)):
        slider.fill(position)
        page.wait_for_function(f"expected => Math.abs(({azimuth})() - expected) < 0.01", arg=expected)


def test_position_near_the_zenith_does_not_swing(logged_in_page):
    """Azimuth jumps from east to west at the zenith; between the two the target is overhead."""
    position = logged_in_page.evaluate("() => _skyMapPosition({alt: [88, 88], az: [90, 270]}, 0.5)")
    assert position['alt'] == pytest.approx(90, abs=0.01)


def test_results_without_times_still_show_a_map(open_map):
    """Results calculated before the times were recorded give a map without the slider."""
    page = open_map(_night(times_utc=[]))
    assert page.locator('.sky-map-time').count() == 0
    assert len(_mark_ids(page)) == 51


def test_filters_that_match_nothing_say_so(open_map):
    """With every kind of object turned off, the map is empty and explains why."""
    page = open_map(_night())
    pressed = page.locator('.sky-map-chip[aria-pressed="true"]')
    while pressed.count():
        pressed.first.click()
    assert _mark_ids(page) == []
    assert page.locator('.sky-map-detail').inner_text().strip()
