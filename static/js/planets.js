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
    if (planet.planetary_score) {
        const score = planet.planetary_score;
        const scoreLine = buildPlanetLine(
            i18n.t('planets_tonight.score'),
            i18n.t('planets_tonight.score_value', {
                score: Number(score.score).toFixed(1),
                time: planetsTime(score.time, timezone),
            }),
            'bi bi-speedometer2 icon-inline',
        );
        if (score.cloudy) {
            const clouds = document.createElement('div');
            clouds.className = 'small fw-normal text-muted';
            DOMUtils.append(clouds, DOMUtils.createIcon('bi bi-clouds icon-inline'), i18n.t('planets_tonight.score_clouds'));
            scoreLine.lastElementChild.appendChild(clouds);
        }
        list.appendChild(scoreLine);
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

// How the moons strip is turned: as in the sky, mirrored by a star diagonal, or upside down
// (Newtonian or straight-through telescope): [sign of east-west, sign of north-south] on screen.
const JUPITER_ORIENTATIONS = { normal: [-1, -1], diagonal: [1, -1], newton: [1, 1] };
const JUPITER_ORIENTATION_KEY = 'myastroboard_jupiter_orientation';

let _jupiterOrientationChoice = null;

/** The chosen view, remembered in this browser; the sky view until one is picked. */
function jupiterOrientation() {
    if (_jupiterOrientationChoice === null) {
        let stored = null;
        try {
            stored = localStorage.getItem(JUPITER_ORIENTATION_KEY);
        } catch (_error) {
            stored = null;  // storage disabled: the sky view
        }
        _jupiterOrientationChoice = Object.hasOwn(JUPITER_ORIENTATIONS, stored) ? stored : 'normal';
    }
    return _jupiterOrientationChoice;
}

/**
 * Jupiter and its four moons on a line, Jupiter's equator level. ``orientation`` picks the view:
 * north up and east on the left as in the sky, mirrored, or turned upside down.
 */
function buildJupiterMoonsDiagram(moons, widthPx, orientation = 'normal') {
    const [signX, signY] = JUPITER_ORIENTATIONS[orientation] || JUPITER_ORIENTATIONS.normal;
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
    moons.map(moon => ({ moon, x: signX * moon.x, y: signY * moon.y })).sort((a, b) => a.x - b.x).forEach(({ moon, x, y }) => {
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
    const [leftKey, rightKey] = signX < 0 ? ['east', 'west'] : ['west', 'east'];
    [[`planets_tonight.${leftKey}`, -reach + label * 0.3, 'start'], [`planets_tonight.${rightKey}`, reach - label * 0.3, 'end']]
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
let _jupiterDiagramRedraw = null;

/**
 * Draw the moons strip in ``host`` and redraw it whenever the host changes width (window resize,
 * phone rotation, sub-tab shown after being hidden): dots and labels are sized in screen pixels.
 */
function watchJupiterMoonsDiagram(host, moons) {
    if (_jupiterDiagramObserver) _jupiterDiagramObserver.disconnect();
    let drawn = '';
    const draw = () => {
        const width = Math.round(host.clientWidth);
        const orientation = jupiterOrientation();
        const key = `${width}:${orientation}`;
        if (width === 0 || key === drawn) return;  // hidden, or nothing changed
        drawn = key;
        DOMUtils.clear(host);
        host.appendChild(buildJupiterMoonsDiagram(moons, width, orientation));
    };
    _jupiterDiagramRedraw = draw;
    draw();
    if (typeof ResizeObserver === 'function') {
        _jupiterDiagramObserver = new ResizeObserver(() => draw());
        _jupiterDiagramObserver.observe(host);
    }
}

/** Normal / Diagonal / Newton buttons and the line saying what the chosen view shows. */
function buildJupiterOrientationToggle() {
    const wrapper = document.createElement('div');
    wrapper.className = 'jupiter-orientation mb-1';
    const group = document.createElement('div');
    group.className = 'btn-group btn-group-sm';
    group.setAttribute('role', 'group');
    group.setAttribute('aria-label', i18n.t('planets_tonight.orientation'));
    const hint = document.createElement('span');
    hint.className = 'text-muted small';
    const update = () => {
        const current = jupiterOrientation();
        group.querySelectorAll('button').forEach(button => {
            const active = button.dataset.orientation === current;
            button.classList.toggle('active', active);
            button.setAttribute('aria-pressed', String(active));
        });
        hint.textContent = i18n.t(`planets_tonight.orientation_${current}_hint`);
    };
    Object.keys(JUPITER_ORIENTATIONS).forEach(orientation => {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'btn btn-outline-secondary';
        button.dataset.orientation = orientation;
        button.textContent = i18n.t(`planets_tonight.orientation_${orientation}`);
        button.addEventListener('click', () => {
            _jupiterOrientationChoice = orientation;
            try {
                localStorage.setItem(JUPITER_ORIENTATION_KEY, orientation);
            } catch (_error) {
                // storage disabled: the choice lasts until the next reload
            }
            update();
            if (_jupiterDiagramRedraw) _jupiterDiagramRedraw();
        });
        group.appendChild(button);
    });
    wrapper.appendChild(group);
    wrapper.appendChild(hint);
    update();
    return wrapper;
}

function renderJupiterMoons(container, jupiter, timezone) {
    DOMUtils.clear(container);
    if (!jupiter) return;
    const intro = document.createElement('p');
    intro.className = 'text-muted small mb-1';
    intro.textContent = i18n.t('planets_tonight.moons_at', { time: planetsTime(jupiter.moons_time, timezone) });
    container.appendChild(intro);
    container.appendChild(buildJupiterOrientationToggle());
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

    if (data.night) {
        const scored = (data.planets || []).some(planet => planet.planetary_score);
        const scoreNote = document.createElement('p');
        scoreNote.className = 'text-muted small mb-1';
        scoreNote.textContent = i18n.t(scored ? 'planets_tonight.score_note' : 'planets_tonight.score_missing');
        container.appendChild(scoreNote);
    }
    const note = document.createElement('p');
    note.className = 'text-muted small mb-0';
    note.textContent = i18n.t('planets_tonight.data_note');
    container.appendChild(note);

    if (moonsContainer) renderJupiterMoons(moonsContainer, data.jupiter, timezone);
    loadPlanetaryImaging();
}

// ---------------------------------------------------------------------------
// Planetary imaging calculator
// ---------------------------------------------------------------------------

const _planetaryImagingState = { combinationId: null, barlow: 1 };

function imagingSelect(id, labelKey, options, selected, onChange) {
    const wrapper = document.createElement('div');
    wrapper.className = 'col-12 col-sm-auto';
    const label = document.createElement('label');
    label.className = 'form-label small mb-1';
    label.htmlFor = id;
    label.textContent = i18n.t(labelKey);
    const select = document.createElement('select');
    select.className = 'form-select form-select-sm';
    select.id = id;
    options.forEach(({ value, text }) => {
        const option = document.createElement('option');
        option.value = String(value);
        option.textContent = text;
        option.selected = String(value) === String(selected);
        select.appendChild(option);
    });
    select.addEventListener('change', () => onChange(select.value));
    wrapper.appendChild(label);
    wrapper.appendChild(select);
    return wrapper;
}

function imagingRotationText(seconds) {
    if (seconds === null || seconds === undefined) return i18n.t('planetary_imaging.not_limiting');
    if (seconds < 120) return i18n.t('planetary_imaging.seconds', { value: seconds });
    return i18n.t('planetary_imaging.minutes', { minutes: Math.floor(seconds / 60), seconds: seconds % 60 });
}

/** Where the current focal ratio sits against full sampling at 550 nm and at 400 nm. */
function imagingSamplingVerdict(plan) {
    const [green, blue] = plan.sampling;
    if (plan.focal_ratio < green.focal_ratio * 0.95) return 'under';
    if (plan.focal_ratio > blue.focal_ratio * 1.05) return 'over';
    return 'ok';
}

function buildImagingSummary(plan) {
    const box = document.createElement('div');
    box.className = 'mb-2';
    const optics = document.createElement('p');
    optics.className = 'mb-1';
    optics.textContent = i18n.t('planetary_imaging.optics', {
        focal: plan.focal_length_mm.toFixed(0),
        ratio: plan.focal_ratio.toFixed(1),
        scale: plan.image_scale_arcsec_per_px.toFixed(3),
        resolution: plan.resolution_arcsec.toFixed(2),
    });
    const [green, blue] = plan.sampling;
    const sampling = document.createElement('p');
    sampling.className = 'mb-1';
    sampling.textContent = i18n.t('planetary_imaging.sampling', {
        f550: green.focal_ratio.toFixed(1),
        b550: green.barlow.toFixed(2),
        f400: blue.focal_ratio.toFixed(1),
        b400: blue.barlow.toFixed(2),
    });
    const verdict = imagingSamplingVerdict(plan);
    const verdictLine = document.createElement('p');
    verdictLine.className = verdict === 'ok' ? 'mb-0 text-success' : 'mb-0 text-warning-emphasis';
    verdictLine.textContent = i18n.t(`planetary_imaging.verdict_${verdict}`);
    DOMUtils.append(box, optics, sampling, verdictLine);
    return box;
}

function buildImagingTable(rows) {
    const wrapper = document.createElement('div');
    wrapper.className = 'table-responsive';
    const table = document.createElement('table');
    table.className = 'table table-sm align-middle mb-2 planetary-imaging-table';
    const head = document.createElement('thead');
    const headRow = document.createElement('tr');
    ['col_planet', 'col_disc', 'col_rotation', 'col_roi'].forEach(key => {
        const th = document.createElement('th');
        th.scope = 'col';
        th.textContent = i18n.t(`planetary_imaging.${key}`);
        headRow.appendChild(th);
    });
    head.appendChild(headRow);
    const body = document.createElement('tbody');
    rows.forEach(row => {
        const tr = document.createElement('tr');
        if (!row.visible) tr.className = 'text-muted';
        const name = document.createElement('td');
        name.textContent = i18n.t(`planets.${row.id}`);
        if (!row.visible) {
            const low = document.createElement('div');
            low.className = 'small';
            low.textContent = i18n.t('planets_tonight.not_visible');
            name.appendChild(low);
        }
        const disc = document.createElement('td');
        disc.textContent = i18n.t('planetary_imaging.px', { value: Math.round(row.disc_px) });
        const rotation = document.createElement('td');
        rotation.textContent = imagingRotationText(row.rotation_limit_s);
        const roi = document.createElement('td');
        roi.textContent = i18n.t('planetary_imaging.roi_value', { value: row.roi_px });
        DOMUtils.append(tr, name, disc, rotation, roi);
        body.appendChild(tr);
    });
    DOMUtils.append(table, head, body);
    wrapper.appendChild(table);
    return wrapper;
}

function buildImagingMoon(moon) {
    const box = document.createElement('div');
    box.className = 'mb-2';
    const title = document.createElement('h3');
    title.className = 'h6 mb-1';
    title.textContent = i18n.t('planetary_imaging.moon_title');
    const line = document.createElement('p');
    line.className = 'mb-1';
    line.textContent = i18n.t('planetary_imaging.moon_line', {
        diameter: moon.diameter_arcmin.toFixed(1),
        disc: moon.disc_px,
        fov_h: moon.fov_h_arcmin.toFixed(1),
        fov_v: moon.fov_v_arcmin.toFixed(1),
    });
    const mosaic = document.createElement('p');
    mosaic.className = 'mb-0';
    mosaic.textContent = moon.columns * moon.rows === 1
        ? i18n.t('planetary_imaging.moon_one_frame')
        : i18n.t('planetary_imaging.moon_mosaic', {
            columns: moon.columns, rows: moon.rows, panels: moon.columns * moon.rows,
        });
    DOMUtils.append(box, title, line, mosaic);
    return box;
}

function renderPlanetaryImaging(container, data) {
    DOMUtils.clear(container);
    if (!data.combinations || data.combinations.length === 0 || !data.plan) {
        const empty = document.createElement('p');
        empty.className = 'text-muted mb-0';
        empty.textContent = i18n.t('planetary_imaging.no_combination');
        container.appendChild(empty);
        return;
    }
    _planetaryImagingState.combinationId = data.combination_id;
    _planetaryImagingState.barlow = data.barlow;

    const controls = document.createElement('div');
    controls.className = 'row g-2 mb-2';
    controls.appendChild(imagingSelect(
        'planetary-imaging-combination',
        'planetary_imaging.combination',
        data.combinations.map(combo => ({ value: combo.id, text: combo.name })),
        data.combination_id,
        value => {
            _planetaryImagingState.combinationId = value;
            loadPlanetaryImaging();
        },
    ));
    controls.appendChild(imagingSelect(
        'planetary-imaging-barlow',
        'planetary_imaging.barlow',
        (data.barlow_choices || [1]).map(value => ({
            value,
            text: value === 1 ? i18n.t('planetary_imaging.barlow_none') : i18n.t('planetary_imaging.barlow_value', { value }),
        })),
        data.barlow,
        value => {
            _planetaryImagingState.barlow = Number(value);
            loadPlanetaryImaging();
        },
    ));
    container.appendChild(controls);
    container.appendChild(buildImagingSummary(data.plan));
    container.appendChild(buildImagingTable(data.plan.planets || []));
    if (data.plan.moon) container.appendChild(buildImagingMoon(data.plan.moon));
    const note = document.createElement('p');
    note.className = 'text-muted small mb-0';
    note.textContent = i18n.t('planetary_imaging.note');
    container.appendChild(note);
}

async function loadPlanetaryImaging() {
    const container = document.getElementById('planetary-imaging-display');
    if (!container) return;
    const params = new URLSearchParams({ barlow: String(_planetaryImagingState.barlow) });
    if (_planetaryImagingState.combinationId) params.set('combination_id', _planetaryImagingState.combinationId);
    let data = await fetchJSONWithUI(`/api/planets/imaging?${params}`, container, i18n.t('common.loading'));
    if (!data && _planetaryImagingState.combinationId) {
        // The remembered combination was removed or disabled meanwhile: fall back to the default.
        _planetaryImagingState.combinationId = null;
        data = await fetchJSONWithUI(`/api/planets/imaging?barlow=${_planetaryImagingState.barlow}`, container,
            i18n.t('common.loading'));
    }
    if (!data) return;
    renderPlanetaryImaging(container, data);
}
