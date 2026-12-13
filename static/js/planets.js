/**
 * Planets tab (Astrophotography -> Planets): the planets tonight and Jupiter's moons.
 *
 * Data: GET /api/planets/tonight (astroweather/planets_tonight.py). Times arrive in UTC and are
 * shown in the active location's timezone.
 */

const PLANET_MOON_IDS = ['io', 'europa', 'ganymede', 'callisto'];
const PLANET_MOON_INITIALS = { io: 'I', europa: 'E', ganymede: 'G', callisto: 'C' };
const PLANET_PHASED = ['mercury', 'venus', 'mars'];
const SVG_NS = 'http://www.w3.org/2000/svg';

/** "21:30" in the location's timezone, or N/A. */
function planetsTime(iso, timezone) {
    return iso ? formatTimeOnlyInTimezone(iso, timezone) : i18n.t('units.na');
}

/** One "label ... value" line of a planet card. */
function buildPlanetLine(label, value, iconClass) {
    const li = document.createElement('li');
    li.className = 'list-group-item d-flex justify-content-between align-items-center gap-2';
    const left = document.createElement('span');
    if (iconClass) left.appendChild(DOMUtils.createIcon(iconClass));
    left.appendChild(document.createTextNode(label));
    const right = document.createElement('span');
    right.className = 'fw-bold text-end';
    right.textContent = value;
    li.appendChild(left);
    li.appendChild(right);
    return li;
}

/** Rise / transit / set as three small columns. */
function buildPlanetRiseSet(planet, timezone) {
    const li = document.createElement('li');
    li.className = 'list-group-item';
    const row = document.createElement('div');
    row.className = 'd-flex justify-content-between text-center planet-rise-set';
    [
        ['rise', 'bi bi-arrow-up-right'],
        ['transit', 'bi bi-arrow-bar-up'],
        ['set', 'bi bi-arrow-down-right'],
    ].forEach(([key, icon]) => {
        const cell = document.createElement('div');
        const label = document.createElement('div');
        label.className = 'small text-muted';
        DOMUtils.append(label, DOMUtils.createIcon(`${icon} icon-inline`), i18n.t(`planets_tonight.${key}`));
        const value = document.createElement('div');
        value.className = 'fw-bold';
        value.textContent = planetsTime(planet[key], timezone);
        cell.appendChild(label);
        cell.appendChild(value);
        row.appendChild(cell);
    });
    li.appendChild(row);
    return li;
}

/** The card of one planet. */
function buildPlanetCard(planet, timezone) {
    const col = document.createElement('div');
    col.className = 'col mb-3';
    const card = document.createElement('div');
    card.className = `card h-100${planet.visible ? '' : ' planet-card--hidden'}`;

    const header = document.createElement('div');
    header.className = 'card-header d-flex justify-content-between align-items-center gap-2';
    const name = document.createElement('span');
    name.className = 'fw-bold';
    name.textContent = i18n.t(`planets.${planet.id}`);
    const badge = document.createElement('span');
    badge.className = `badge ${planet.visible ? 'bg-success' : 'bg-secondary'}`;
    badge.textContent = i18n.t(planet.visible ? 'planets_tonight.visible' : 'planets_tonight.not_visible');
    header.appendChild(name);
    header.appendChild(badge);

    const list = document.createElement('ul');
    list.className = 'list-group list-group-flush';

    if (planet.best_time) {
        const summary = document.createElement('li');
        summary.className = 'list-group-item';
        summary.textContent = planet.visible
            ? i18n.t('planets_tonight.best', {
                time: planetsTime(planet.best_time, timezone),
                altitude: Math.round(planet.max_altitude_deg),
            })
            : i18n.t('planets_tonight.below_useful', { altitude: Math.round(planet.max_altitude_deg) });
        list.appendChild(summary);
    }
    if (planet.visible) {
        const windowLine = buildPlanetLine(
            i18n.t('planets_tonight.window'),
            `${planetsTime(planet.visible_from, timezone)} - ${planetsTime(planet.visible_to, timezone)}`,
            'bi bi-clock icon-inline',
        );
        windowLine.lastElementChild.classList.add('text-nowrap');
        list.appendChild(windowLine);
    }
    list.appendChild(buildPlanetRiseSet(planet, timezone));
    list.appendChild(buildPlanetLine(
        i18n.t('planets_tonight.magnitude'),
        Number(planet.magnitude).toFixed(1),
        'bi bi-brightness-high icon-inline',
    ));
    list.appendChild(buildPlanetLine(
        i18n.t('planets_tonight.diameter'),
        i18n.t('planets_tonight.arcsec', { value: Number(planet.diameter_arcsec).toFixed(1) }),
        'bi bi-arrows-angle-expand icon-inline',
    ));
    if (PLANET_PHASED.includes(planet.id)) {
        list.appendChild(buildPlanetLine(
            i18n.t('planets_tonight.illuminated'),
            `${Math.round(planet.illuminated_percent)}${i18n.t('units.percent')}`,
            'bi bi-circle-half icon-inline',
        ));
    }
    list.appendChild(buildPlanetLine(
        i18n.t('planets_tonight.elongation'),
        i18n.t('planets_tonight.elongation_value', {
            value: Math.round(planet.elongation_deg),
            side: i18n.t(planet.elongation_side === 'morning' ? 'planets_tonight.morning' : 'planets_tonight.evening'),
        }),
        'bi bi-sun icon-inline',
    ));
    if (planet.id === 'saturn' && typeof planet.ring_tilt_deg === 'number') {
        list.appendChild(buildPlanetLine(
            i18n.t('planets_tonight.rings'),
            i18n.t('planets_tonight.rings_value', {
                value: Number(planet.ring_tilt_deg).toFixed(1),
                face: i18n.t(planet.ring_face === 'north' ? 'planets_tonight.face_north' : 'planets_tonight.face_south'),
            }),
            'bi bi-record-circle icon-inline',
        ));
    }

    card.appendChild(header);
    card.appendChild(list);
    col.appendChild(card);
    return col;
}

function svgElement(tag, attributes) {
    const element = document.createElementNS(SVG_NS, tag);
    Object.entries(attributes).forEach(([key, value]) => element.setAttribute(key, String(value)));
    return element;
}

/** Jupiter and its four moons on a line, north up and east on the left (as seen in the sky). */
function buildJupiterMoonsDiagram(moons, widthPx) {
    const reach = Math.max(8, ...moons.map(moon => Math.abs(moon.x) + 1.5));
    // The strip spans the container: sizes in screen pixels convert to drawing units at that scale.
    const unitsPerPx = (2 * reach) / Math.max(widthPx || 0, 280);
    const height = Math.max(110 * unitsPerPx, ...moons.map(moon => 2 * Math.abs(moon.y) + 3));
    const narrow = (widthPx || 0) < 576;
    const dot = (narrow ? 5 : 4) * unitsPerPx;
    const label = (narrow ? 14 : 12) * unitsPerPx;
    const svg = svgElement('svg', {
        viewBox: `${-reach} ${-height / 2} ${2 * reach} ${height}`,
        class: 'jupiter-moons-svg',
        role: 'img',
        'aria-label': i18n.t('planets_tonight.jupiter_moons'),
    });
    svg.appendChild(svgElement('ellipse', { cx: 0, cy: 0, rx: 1, ry: 0.935, class: 'jm-disc' }));
    // Left to right on screen; a label that would touch its left neighbour's goes under its moon instead.
    let previousAbove = null;
    [...moons].sort((a, b) => b.x - a.x).forEach(moon => {
        const x = -moon.x;
        const y = -moon.y;
        const hidden = !moon.in_front && Math.hypot(moon.x, moon.y) < 1;
        svg.appendChild(svgElement('circle', {
            cx: x, cy: y, r: dot, class: hidden ? 'jm-moon jm-moon--hidden' : 'jm-moon',
        }));
        const crowded = previousAbove !== null && x - previousAbove < label * 1.2;
        const text = svgElement('text', {
            x,
            y: crowded ? y + dot + label * 1.05 : y - dot - label * 0.4,
            'font-size': label,
            'text-anchor': 'middle',
            class: 'jm-label',
        });
        text.textContent = PLANET_MOON_INITIALS[moon.moon] || '';
        svg.appendChild(text);
        if (!crowded) previousAbove = x;
    });
    [['planets_tonight.east', -reach + label * 0.3, 'start'], ['planets_tonight.west', reach - label * 0.3, 'end']]
        .forEach(([key, x, anchor]) => {
            const text = svgElement('text', {
                x, y: height / 2 - label * 0.3, 'font-size': label, 'text-anchor': anchor, class: 'jm-axis',
            });
            text.textContent = i18n.t(key);
            svg.appendChild(text);
        });
    return svg;
}

/** The texts of one moon phenomenon, shared by the table and the phone list. */
function jupiterEventTexts(event, timezone) {
    return {
        moon: i18n.t(`planets_tonight.moon_${event.moon}`),
        type: i18n.t(`planets_tonight.type_${event.type}`),
        start: event.start ? planetsTime(event.start, timezone) : i18n.t('planets_tonight.already_started'),
        end: event.end ? planetsTime(event.end, timezone) : i18n.t('planets_tonight.after_dawn'),
        jupiter: event.visible
            ? i18n.t('planets_tonight.jupiter_altitudes', {
                start: Math.round(event.jupiter_altitude_start_deg),
                end: Math.round(event.jupiter_altitude_end_deg),
            })
            : i18n.t('planets_tonight.jupiter_low'),
    };
}

/** The night's moon phenomena as a table (tablet and wider). */
function buildJupiterEventsTable(events, timezone) {
    const wrapper = document.createElement('div');
    wrapper.className = 'table-responsive d-none d-sm-block';
    const table = document.createElement('table');
    table.className = 'table table-sm align-middle mb-2';
    const head = document.createElement('thead');
    const headRow = document.createElement('tr');
    ['col_moon', 'col_event', 'col_start', 'col_end', 'col_jupiter'].forEach(key => {
        const th = document.createElement('th');
        th.scope = 'col';
        th.textContent = i18n.t(`planets_tonight.${key}`);
        headRow.appendChild(th);
    });
    head.appendChild(headRow);
    const body = document.createElement('tbody');
    events.forEach(event => {
        const tr = document.createElement('tr');
        if (!event.visible) tr.className = 'text-muted';
        const texts = jupiterEventTexts(event, timezone);
        [texts.moon, texts.type, texts.start, texts.end, texts.jupiter].forEach(text => {
            const td = document.createElement('td');
            td.textContent = text;
            tr.appendChild(td);
        });
        body.appendChild(tr);
    });
    table.appendChild(head);
    table.appendChild(body);
    wrapper.appendChild(table);
    return wrapper;
}

/** The same phenomena as a stacked list, for a phone: one block per event, nothing to scroll sideways. */
function buildJupiterEventsList(events, timezone) {
    const list = document.createElement('ul');
    list.className = 'list-group list-group-flush d-sm-none mb-2 jupiter-events-list';
    events.forEach(event => {
        const texts = jupiterEventTexts(event, timezone);
        const li = document.createElement('li');
        li.className = `list-group-item px-0${event.visible ? '' : ' text-muted'}`;
        const title = document.createElement('div');
        title.className = 'fw-bold';
        title.textContent = `${texts.moon} - ${texts.type}`;
        const times = document.createElement('div');
        DOMUtils.append(times, DOMUtils.createIcon('bi bi-clock icon-inline'), `${texts.start} - ${texts.end}`);
        const altitude = document.createElement('div');
        altitude.className = 'small';
        altitude.textContent = event.visible
            ? i18n.t('planets_tonight.jupiter_altitude_line', {
                start: Math.round(event.jupiter_altitude_start_deg),
                end: Math.round(event.jupiter_altitude_end_deg),
            })
            : texts.jupiter;
        li.appendChild(title);
        li.appendChild(times);
        li.appendChild(altitude);
        list.appendChild(li);
    });
    return list;
}

/** The night's moon phenomena: a table on wider screens, a list on a phone. */
function buildJupiterEvents(events, timezone) {
    const fragment = document.createDocumentFragment();
    if (!events.length) {
        const empty = document.createElement('p');
        empty.className = 'text-muted mb-2';
        empty.textContent = i18n.t('planets_tonight.no_events');
        fragment.appendChild(empty);
        return fragment;
    }
    fragment.appendChild(buildJupiterEventsTable(events, timezone));
    fragment.appendChild(buildJupiterEventsList(events, timezone));
    return fragment;
}

let _jupiterDiagramObserver = null;

/**
 * Draw the moons strip in ``host`` and redraw it whenever the host changes width (window resize,
 * phone rotation, sub-tab shown after being hidden): dots and labels are sized in screen pixels.
 */
function watchJupiterMoonsDiagram(host, moons) {
    if (_jupiterDiagramObserver) _jupiterDiagramObserver.disconnect();
    let drawnWidth = -1;
    const draw = () => {
        const width = Math.round(host.clientWidth);
        if (width === 0 || width === drawnWidth) return;  // hidden, or nothing changed
        drawnWidth = width;
        DOMUtils.clear(host);
        host.appendChild(buildJupiterMoonsDiagram(moons, width));
    };
    draw();
    if (typeof ResizeObserver === 'function') {
        _jupiterDiagramObserver = new ResizeObserver(() => draw());
        _jupiterDiagramObserver.observe(host);
    }
}

function renderJupiterMoons(container, jupiter, timezone) {
    DOMUtils.clear(container);
    if (!jupiter) return;
    const intro = document.createElement('p');
    intro.className = 'text-muted small mb-1';
    intro.textContent = i18n.t('planets_tonight.moons_at', { time: planetsTime(jupiter.moons_time, timezone) });
    container.appendChild(intro);
    const diagramHost = document.createElement('div');
    container.appendChild(diagramHost);
    watchJupiterMoonsDiagram(diagramHost, jupiter.moons || []);

    const legend = document.createElement('p');
    legend.className = 'small mb-3';
    legend.textContent = PLANET_MOON_IDS
        .map(id => `${PLANET_MOON_INITIALS[id]} = ${i18n.t(`planets_tonight.moon_${id}`)}`)
        .join(' - ');
    container.appendChild(legend);

    const title = document.createElement('h3');
    title.className = 'h6';
    title.textContent = i18n.t('planets_tonight.events');
    container.appendChild(title);
    container.appendChild(buildJupiterEvents(jupiter.events || [], timezone));
    const note = document.createElement('p');
    note.className = 'text-muted small mb-0';
    note.textContent = i18n.t('planets_tonight.events_note');
    container.appendChild(note);
}

async function loadPlanetsTonight() {
    const container = document.getElementById('planets-tonight-display');
    const moonsContainer = document.getElementById('jupiter-moons-display');
    if (!container) return;
    const data = await fetchJSONWithUI('/api/planets/tonight', container, i18n.t('common.loading'));
    if (!data || data.error) return;
    const timezone = data.timezone;

    DOMUtils.clear(container);
    const night = document.createElement('p');
    night.className = 'mb-2';
    night.textContent = data.night
        ? i18n.t('planets_tonight.night', {
            start: planetsTime(data.night.start, timezone),
            end: planetsTime(data.night.end, timezone),
        })
        : i18n.t('planets_tonight.no_night');
    container.appendChild(night);

    const row = document.createElement('div');
    row.className = 'row row-cols-1 row-cols-md-2 row-cols-xl-4';
    (data.planets || []).forEach(planet => row.appendChild(buildPlanetCard(planet, timezone)));
    container.appendChild(row);

    const note = document.createElement('p');
    note.className = 'text-muted small mb-0';
    note.textContent = i18n.t('planets_tonight.data_note');
    container.appendChild(note);

    if (moonsContainer) renderJupiterMoons(moonsContainer, data.jupiter, timezone);
}
